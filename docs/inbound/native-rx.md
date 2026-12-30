# Native RX (802.11 ACKs) for AirDrop receive: Phase 1 result and Phase 2 design

Goal: frames an iPhone sends to our AWDL address are ACKed by the hardware **and** reach wonder/mosey0. Today
mon0 captures them without ACK, so the iPhone resends most frames (20-40 KB/s).

## Phase 1: the shipped driver, rebuilt unchanged

Built with `build/cloud/setup.sh` + `build/cloud/build.sh` (see `build/README.md`):

| | driver | wonder |
|---|---|---|
| vermagic, depends, `parm=`, imports + CRCs, exports + CRCs | same | same |
| CRC mismatches against the phone's modules | 0 of 505 | 0 of 85 |
| `.text` | byte-identical | byte-identical |
| rest | same strings in another order: the build folder name (`/work/bfix` / `/work/b24n`) is in them | every compared section identical |
| build-id shipped | `3a53b149bd3c5c76a0f661d183b1d439bb6dcb30` | `94b0769553faeb8d4cfa4ca120a4809cdac89898` |
| build-id rebuilt | `52e411bc2a93980796ebec2934696511602f4d6e` | the same |

Phone test of the rebuilt pair: **pending**.

## What the code says (read in the patched S24 tree; not tested on the phone)

1. **Samsung's peer path already works towards an NDI vdev.** wonder `sta_add` -> `set_station_info(NEW)` -> SME ->
   LIM -> `wma_add_sta`; the interface type is NDI (7), so it takes `wma_add_sta_ndi_mode()`, which creates a
   `WMI_PEER_TYPE_NAN_DATA` peer: the type OPAirDrop uses. Limit: 7 peers. Whether `sta_add` is called on this
   phone is unknown; wonder logs `[wonder][mac80211] wonder_sta_add().` to the kernel log.
2. **UPDATE breaks the clean-up.** `set_station_info(UPDATE)` reaches the same function, gets
   `E_EXISTS`, and `lim_passthru_add_sta_rsp()` then deletes the hash entry while the peer stays. A later DEL
   finds nothing ("not found") and the peer leaks into the vdev delete.
3. **Likely cause of the hard reset with the filter on (hypothesis).** The PAS vdev has RAW decap.
   `dp_rx_process_li()` -> `dp_rx_deliver_to_stack()` calls `vdev->osif_rsim_rx_decap()` for RAW vdevs, and that
   pointer is NULL here (`ucfg_dp_passthrough_register_txrx_ops()` sets only `rx.rx`). The first data frame matched to a
   peer would panic the kernel. The BE path has a passthru branch; the LI path (this chip) has none. It also fits
   the 2026-11-24 test: no peer, filter on, no crash, but frames lost in the firmware.
4. RAW decap is set in the host only. Nothing sends `wmi_vdev_param_rx_decap_type` to the firmware; OPAirDrop
   sends it before creating the peer.
5. `dp_rx_deliver_raw_passthru()` (radiotap + `osif_rx` -> wonder) exists and is used by the null-queue path. On
   a radiotap error it returns without freeing the buffer; the new caller must free it.

## Phase 2 design

All switches are module parameters, default **0**, changed at runtime. With all of them 0 the driver must behave
like the shipped one.

**Step 0: diagnostics and the safety fix**
* `passthru_nrx_stats` (read-only): peer add/map/delete, results, filter set/reply, frames in per path, delivered, dropped by
  reason. Log prefix `S23NRX:`.
* Black box that survives a hard reset: the watcher appends the counters to a file every second with `sync`
  during a session; each risky action is also logged *before* it is done.
* LI branch for passthru vdevs before `dp_rx_deliver_to_stack()`: one frame at a time. With
  `passthru_nrx_deliver=0` count and free; with 1 hand to `dp_rx_deliver_raw_passthru()`. The NULL call becomes
  unreachable for this vdev in either case. This is the one change that is not behind a switch: the alternative is the panic.

**Step (a): peer only.** `passthru_nrx_peer=1`. Set RAW decap in the firmware, then create the peer from
`sta_add`, or, if mac80211 never calls it, from the source address of a unicast data frame seen on mon0. Ignore UPDATE on
an NDI vdev (report success). Wait for the peer map. Filter off. Pass: add/map/delete counters equal over several
sessions, Wi-Fi stays up, AirDrop works as before.

**Step (b): filter with a peer.** `passthru_nrx_filter=1`: the driver itself arms the filter only after a peer
map, and clears it before the last peer is deleted, on a channel change and at stop. It replaces the old
`passthru_rx_filter`, which stays 0. First `deliver=0` for a few seconds (counts only; the transfer will stall), with a capture.
Pass: ACKs to the iPhone > 0, frames counted in the LI path, no reset.

**Step (c): delivery.** `passthru_nrx_deliver=1`. mon0 stays for management frames and discovery. wonder drops duplicates
between the two paths (same sequence cache as the MAC-retry filter). Check A-MSDU and fragmented buffers. Pass: a
complete file with the right SHA-256, retry share far below 86 %, `speed.log` "received" well above 40 KB/s.

**Step (d): Block Ack.** Only after (c): answer the iPhone's ADDBA through `cdp_addba_requestprocess`,
`cdp_addba_responsesetup`, `cdp_addba_resp_tx_completion`.

Each build: `kocheck.py` (only the new parameters may differ), `kocompat.py`, `build/cc16wrap.sh` for any new callback.

**Open risks:** the firmware may not deliver frames from a NAN_DATA peer that is not associated; it may reject the filter
on this firmware version; AWDL peers beyond 7 are refused; frames could go to a REO ring owned by the IPA.
Step (b) with `deliver=0` answers the first two.
