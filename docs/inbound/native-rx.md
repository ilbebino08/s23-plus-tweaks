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

Phone test (2026-12-30): **passed**. `running: qca6490 52e411bc...`, sending 2272 KB at 298 KB/s. Receive as before: 86 %
retries, 0 ACK, 0 Block Ack, iPhone at VHT MCS0; the transfer stalled at 62 % and Quick Share cancelled it after 60 s.

## What the code says (read in the patched S24 tree; not tested on the phone)

1. **Samsung's peer path already works towards an NDI vdev.** wonder `sta_add` -> `set_station_info(NEW)` -> SME ->
   LIM -> `wma_add_sta`; the interface type is NDI (7), so it takes `wma_add_sta_ndi_mode()`, which creates a
   `WMI_PEER_TYPE_NAN_DATA` peer: the type OPAirDrop uses. Limit: 7 peers. On this phone the
   request comes from the vendor command, not from `sta_add` (point 6).
2. **UPDATE breaks the clean-up.** `set_station_info(UPDATE)` reaches the same function, gets
   `E_EXISTS`, and `lim_passthru_add_sta_rsp()` then deletes the hash entry while the peer stays. A later DEL
   finds nothing ("not found") and the peer leaks into the vdev delete. It happens only when NEW came without HT/VHT/HE
   capabilities (otherwise UPDATE is skipped); on this phone unknown, `station_query` shows the capability mask.
3. **Likely cause of the hard reset with the filter on (hypothesis).** The PAS vdev has RAW decap.
   `dp_rx_process_li()` -> `dp_rx_deliver_to_stack()` calls `vdev->osif_rsim_rx_decap()` for RAW vdevs, and that
   pointer is NULL here (`ucfg_dp_passthrough_register_txrx_ops()` sets only `rx.rx`). The first data frame matched to a
   peer would panic the kernel. The BE path has a passthru branch; the LI path (this chip) has none. It also fits
   the 2026-11-24 test: no peer, filter on, no crash, but frames lost in the firmware.
4. RAW decap is set in the host only. Nothing sends `wmi_vdev_param_rx_decap_type` to the firmware; OPAirDrop
   sends it before creating the peer.
5. `dp_rx_deliver_raw_passthru()` (radiotap + `osif_rx` -> wonder) exists and is used by the null-queue path. On
   a radiotap error it returns without freeing the buffer; the new caller must free it.

6. **The iPhone's peer already exists** (phone, step 0: `peer map id=20/22 mac=f6:f1:3b:5a:22:8c vdev=1` in both sessions).
   On an NDI-type vdev the driver has one path that creates a peer for a foreign address:
   `wlan_hdd_wondertap_set_station_info(NEW)` -> LIM -> `wma_add_sta_ndi_mode()`, so its type is `WMI_PEER_TYPE_NAN_DATA`
   (object-manager type `WLAN_PEER_NDP`). The other `wma_create_peer()` callers serve the self peer, STA, AP and TDLS. wonder calls
   that op from mac80211 (`wonder_sta_add`, logged, never seen) and from the vendor command `SET_STATION_INFO` (0xA), which
   logs only with `pr_debug`. By elimination the vendor command creates it, sent by the only user of that command family, Mosey.
   Not yet confirmed on the phone. Check, during a
   session: wonder's debugfs `station_query` answers only for addresses that came through `set_station_info`. The earlier conclusion "mac80211 does not ask for a peer,
   so there is none" was wrong. No second creation from mon0 is needed.
7. `dp_rx_err_handle_passthru_msdu_buf()` (REO error ring) delivers frames of a passthru peer too, so it needs the same
   switch.

8. **The firmware is never told that this vdev is RAW.** The global default sent at init is Ethernet
   (`tgt_cfg->rx_decap_mode = 0x2`, `wma_main.c`) and nothing sends `WMI_VDEV_PARAM_RX_DECAP_TYPE` for the wondertap vdev; only the host's own
   `vdev->rx_decap_type` is RAW. Frames through the peer would probably arrive as Ethernet, without the 802.11/AWDL
   header wonder needs.
9. The peer stays in state CONN: neither the host nor the firmware authorizes it (`WMI_PEER_AUTHORIZE`). OPAirDrop records both
   after the peer map. The firmware may drop data from an unauthorized peer.
10. The 2026-11-24 conclusion "the firmware drops frames because there is no peer" is open again: the peer may have existed
    then too. Points 8 and 9 are the other candidates.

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

Implemented in `src/qcacld-patch/pas_ndi_nrx.py` (driver), `inbound-watch.sh` (`nrx-blackbox.log`, `fsync` every second
during a session) and `inbound-apply.sh` (compaction and a second try before `insmod wonder.ko`). Counters in
`passthru_nrx_stats`: `map`/`unmap` peer events of the wondertap vdev (its own address counts as one), frames per path (`main`,
`nullq`, `raw`, `reo`, `stack`, `nopeer`), `sg`, `dropped`, `delivered`, `err`, and the last frame's first 24 bytes. The
peer create and filter counters come with steps (a) and (b); the filter already has `passthru_rx_filter_state`.

Build check against the shipped driver: 8 functions changed (all in the DP receive and peer-map code), 5 new, same imports, exports and
CRCs, two new parameters; clang-16 strict function-pointer check clean on the 4 changed files. Build-id
`33ad351b4fc05d7410b5ce624ee8b65320c6a30d`. 

The stall at 62 % (Phase 1 driver): it began at uptime ~1950 and the iPhone's peer was mapped again at 1971 and 2014, so the AWDL peer was
probably lost and found again; a stuck send queue is less likely. The black box now records both (`map`/`unmap`, raw TX counters).

Phone test (2026-12-30): **passed**. No reset, two complete sessions in the black box, `map=4 unmap=4`, all receive paths 0, raw TX
`failed=0 dropped=0`. Receive 1.85 MB in about 213 s (86 % retries, 0 ACK, 0 Block Ack), send 2748 KB at 300 KB/s.

**Step (a): peer only.** Done by Mosey and Samsung's code (point 6), and shown by step 0: created and removed in both sessions.
What is left goes into the step (b) build: log every station command (action, address, capability mask) and peer type;
report success for UPDATE on an NDI vdev (point 2).

**Step (b): filter with a peer (proposal, not written yet).** Three switches, all default 0:
* `passthru_nrx_decap=1`: at the next session start, send `WMI_VDEV_PARAM_RX_DECAP_TYPE` = RAW for the wondertap vdev after
  the vdev create and before any peer is created.
* `passthru_nrx_filter=N` (seconds, at most 10): arm the RX MAC filter now, for N seconds. A timer **in the driver** clears it, so it ends
  even if the shell that started it dies. Refused without a mapped foreign peer. Also cleared before the last
  peer is deleted, on a channel change and at stop. The old `passthru_rx_filter` stays 0.
* `passthru_nrx_auth=1`: authorize the peer in the firmware after the map. Not used in the first run.

New counters: retry bit and duplicate sequence numbers among received RAW frames, filter arm/reply/clear, station commands. Each action is
logged before it is done. After a reset the watcher also saves `/sys/fs/pstore` (console of the dead boot).

Test, one boot, `passthru_nrx_deliver=0`:
1. a receive with `decap=1` and no filter: must work as today;
2. a second receive; when it is moving, `echo 5 > passthru_nrx_filter`. The ACKed frames are thrown away, so the transfer pauses for
   the 5 s and TCP must recover.

| Result | Meaning | Next |
|---|---|---|
| `last_reply=1`, `main` grows, `last=` starts with `88` | filter, peer and RAW decap work | step (c) |
| `main` grows, `last=` starts with an address | decap not applied | move the parameter |
| `last_reply=1`, all paths 0 | firmware keeps the frames | same test with `auth=1` |
| `last_reply=0` | filter rejected | stop and look for the reason |
| reset | hypothesis 3 was wrong or incomplete | black box + pstore |

Measuring ACKs: mon0 may not show ACKs our own chip sends, and with the filter on most frames to our address left mon0
(2026-11-24). So "ACKs > 0 in the capture" can't fail the test alone; the retry share the driver counts during the window (86 % before) is the main
evidence, a capture from another device the best one.

**Step (c): delivery.** `passthru_nrx_deliver=1`. mon0 stays for management frames and discovery. wonder drops duplicates
between the two paths (same sequence cache as the MAC-retry filter). Check A-MSDU and fragmented buffers. Pass: a
complete file with the right SHA-256, retry share far below 86 %, `speed.log` "received" well above 40 KB/s.

**Step (d): Block Ack.** Only after (c): answer the iPhone's ADDBA through `cdp_addba_requestprocess`,
`cdp_addba_responsesetup`, `cdp_addba_resp_tx_completion`.

Each build: `kocheck.py` (only the new parameters may differ), `kocompat.py`, `build/cc16wrap.sh` for any new callback.

**Open risks:** the firmware may not deliver frames from a NAN_DATA peer that is not associated; it may reject the filter
on this firmware version; AWDL peers beyond 7 are refused; frames could go to a REO ring owned by the IPA.
Step (b) with `deliver=0` answers the first two.
