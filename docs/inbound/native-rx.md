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
3. **Cause of the reset of 2026-12-21** (Samsung's kernel log of that boot, `dumpstate_lastkmsg_*_KP.log.gz`): a use-after-free in the
   **no-peer** path, not the NULL `osif_rsim_rx_decap` call suspected before. The filter was accepted at 64659.93; only the self peer
   was mapped; frames without a peer came at 64661.53 and 64662.15; panic at 64662.22 in
   `dp_rx_wbm_err_process` -> `dp_rx_null_q_desc_handle_li` -> `dp_rx_process_invalid_peer` -> `kfree_skb`.
   Its passthru branch hands the frame to wonder and returns without clearing `pdev->invalid_peer_head_msdu`; the caller clears it only
   if `mpdu_done`, and this build's wrapper passes the list on even when it is not. The next frame is chained to
   a buffer already given away. Step 0 did not protect this path (it only counted) and delivered even with `deliver=0`.
   `tools/inbound/nopeer-hosttest.py` runs the driver's own code under AddressSanitizer: the step 0 sources fail with
   heap-use-after-free, the step (b) ones pass.
   The NULL call is real in the code (LI path, frames **with** a peer) and step 0 closed it, but it caused no known crash.
4. RAW decap is set in the host only. Nothing sends `wmi_vdev_param_rx_decap_type` to the firmware; OPAirDrop
   sends it before creating the peer.
5. `dp_rx_deliver_raw_passthru()` (radiotap + `osif_rx` -> wonder) exists and is used by the null-queue path. On
   a radiotap error it returns without freeing the buffer; the new caller must free it.

6. **The iPhone's peer already exists** (phone, step 0: `peer map id=20/22 mac=<iPhone's AWDL address> vdev=1` in both sessions).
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
10. **With the filter on, frames without a peer do reach the host**, through the WBM error ring (null REO queue): at least two on
    2026-12-21. So "the firmware drops frames because there is no peer" (2026-11-24) is wrong as a general statement. Why most
    frames were missing then is open; points 8 and 9 are candidates. A foreign peer does not make the no-peer path
    unreachable: the peer can go while the filter is on, and another device can send to our address.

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
The step (b) build logs every station command wonder sends (`S23NRX: station action= mac= caps=`). The UPDATE defect (point 2) is
left as it is until that log shows an UPDATE on this phone.

**Step (b): filter with a peer.** `src/qcacld-patch/pas_ndi_nrx_b.py`.

Fixes, always active (memory safety):
* no-peer path: the pending list is detached first (`first_nbuf` reset too), then every buffer of it is handled, whether or not
  the MPDU is complete. `passthru_nrx_deliver` is obeyed. The vdev is referenced while in use (it was used after its lock was released).
* `dp_rx_deliver_to_stack_no_peer` (peer gone while the frame was queued) and the defragmenter (not written for RAW): frames of this
  vdev are freed, counter `drop`.
* delivery (`deliver=1`, step c) refuses frames the hardware did not leave RAW.

Switches, all 0 by default:
* `passthru_nrx_filter`: write N (1-300) = filter on for N seconds; 0 = off now; read = seconds left. Refused without a session, without
  a mapped foreign peer, or with the old `passthru_rx_filter` on. It goes off by itself on timeout, when the last foreign
  peer is unmapped, on a channel change, stop, rejection and unload. Everything is sent from process context
  (parameter write or **delayed work**; the receive softirq only queues that work). A failed "off" is retried 5 times.
* `passthru_nrx_decap`: RAW decap to the firmware at the next vdev create, before the self peer.
* `passthru_nrx_auth`: authorize the foreign peers, host and firmware, when the filter is switched on.

Read-only: `passthru_nrx_filter_state`; new counters `drop data retry dup` in `passthru_nrx_stats`. Each logged frame has `fmt=`, what the
hardware did: 0 RAW, 1 native Wi-Fi, 2 Ethernet II. After a panic the watcher copies `/data/log/dumpstate_lastkmsg_*_KP.log.gz` to
`/data/adb/s23_airdrop/crash` (pstore is empty on this phone).

Build check: build-id `77a54bc100328b0569c0e846c24577d664badb87`; 506 imports, 0 CRC mismatches (new: `mod_delayed_work_on`), same exports;
15 new functions against step 0; clang-16 strict function-pointer check clean on the 7 changed files. Host tests on the driver's
own sources: `nopeer-hosttest.py` 12/12, `nrxfilter-hosttest.py` 21/21. They cover the list handling and the filter's logic, not
real concurrency nor the firmware. Phone test: **pending**.

Test, `deliver=0` all the time. During a window the frames are thrown away, so the transfer pauses.
1. All switches 0: one receive and one send as today.
2. `passthru_nrx_decap=1`, one receive without the filter: as in 1.
3. `tools/inbound/nrx-test.sh window 5` during a receive. Then 15, then 45, each in a new receive and only after a clean one before.

**Five seconds without a reset prove little**: on 2026-12-21 the panic came 2.3 s after the filter, but only because two frames without a peer had come.
What counts is `nopeer` above 0 with the phone still up, and the total time with the filter on. No window of 60 s or more: Quick Share
cancels after 60 s without data.

| Result | Meaning | Next |
|---|---|---|
| reply 1, `main` or `nullq` grows, `fmt=0` | filter, peer and RAW decap work | longer windows, then step (c) |
| frames with `fmt=2` | RAW not applied by the firmware | move the parameter (after vdev start) |
| reply 1, only `nopeer` grows | the frames are not matched to the peer | look at `peer=` and the sender's address in the log |
| reply 1, all paths 0 | the firmware keeps the frames | same with `passthru_nrx_auth=1` |
| `last_off=rejected` | filter refused | stop |
| reset, Wi-Fi restart, kernel warning | | stop; crash folder, black box, wifi-kmsg.log |

Measuring ACKs: mon0 may not show ACKs our own chip sends, and with the filter on most frames to our address left mon0
(2026-11-24). So "ACKs > 0 in the capture" can't fail the test alone; `retry`/`data` of the window (86 % retries before) is the main evidence.

**Step (c): delivery.** `passthru_nrx_deliver=1`. mon0 stays for management frames and discovery. wonder drops duplicates
between the two paths (same sequence cache as the MAC-retry filter). Check A-MSDU and fragmented buffers. Pass: a
complete file with the right SHA-256, retry share far below 86 %, `speed.log` "received" well above 40 KB/s.

**Step (d): Block Ack.** Only after (c): answer the iPhone's ADDBA through `cdp_addba_requestprocess`,
`cdp_addba_responsesetup`, `cdp_addba_resp_tx_completion`.

Each build: `kocheck.py` (only the new parameters may differ), `kocompat.py`, `build/cc16wrap.sh` for any new callback.

**Open risks:** the firmware may not deliver frames from a NAN_DATA peer that is not associated; it may reject the filter
on this firmware version; AWDL peers beyond 7 are refused; frames could go to a REO ring owned by the IPA.
Step (b) with `deliver=0` answers the first two.
