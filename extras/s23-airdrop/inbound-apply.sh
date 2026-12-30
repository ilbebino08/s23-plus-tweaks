# S23 AirDrop (inbound): boot-time driver swap, then the watcher.
# Runs detached in init's mount namespace.
unset ASH_STANDALONE
export PATH=/system/bin:/system/xbin:/vendor/bin:$PATH
MODDIR=${0%/*}; S=/data/adb/s23_airdrop; L=$S/inbound.log; CFG=$S/config
STOCK=/vendor_dlkm/lib/modules/qca_cld3_qca6490.ko
log() { echo "$(cut -d' ' -f1 /proc/uptime) $*" >> $L; echo "inbound: $*" > /dev/kmsg; }
fail() { log "ABORT: $*"; sed -i 's/^INBOUND=.*/INBOUND=0/' $CFG; rm -f $S/inbound.attempt; exit 1; }

wifi_off() {
  cmd wifi set-wifi-enabled disabled
  n=20; while [ $n -gt 0 ] && ! cmd wifi status | grep -q "Wifi is disabled"; do n=$((n-1)); sleep 1; done
  stop wpa_supplicant; stop vendor.wifi_hal_legacy; stop vendor.wifi_hal_ext
  n=20; while [ $n -gt 0 ] && [ "$(getprop init.svc.vendor.wifi_hal_legacy)" != stopped ]; do n=$((n-1)); sleep 1; done
  sleep 2
}
wifi_on() {
  start vendor.wifi_hal_ext; start vendor.wifi_hal_legacy; start wpa_supplicant
  sleep 3
  n=10; while [ $n -gt 0 ] && ! cmd wifi status 2>/dev/null | grep -q "Wifi is enabled"; do
    cmd wifi set-wifi-enabled enabled; n=$((n-1)); sleep 2
  done
  n=60; while [ $n -gt 0 ] && [ ! -e /sys/class/net/wlan0 ]; do n=$((n-1)); sleep 1; done
  sleep 4
}

n=300; while [ "$(getprop sys.boot_completed)" != 1 ] && [ $n -gt 0 ]; do n=$((n-1)); sleep 1; done
sleep 60
n=60; while [ "$(getprop init.svc.vendor.wifi_hal_legacy)" != running ] && [ $n -gt 0 ]; do n=$((n-1)); sleep 1; done
case "$(uname -r)" in 5.15.197-android13-8-34343818-abS911U1UEU8GZIF|5.15.197-android13-8-34343818-abS916BXXUAGZIF) ;; *) fail "kernel changed: $(uname -r)" ;; esac
(cd $MODDIR && sha256sum -c payload.sha256 >/dev/null 2>&1) || fail "payload hash mismatch"
[ -f "$STOCK" ] || fail "stock driver missing"

if grep -q '^qca6490 ' /proc/modules && [ -f /sys/module/qca6490/parameters/passthru_rx_filter ]; then
  log "patched driver already loaded"
else
  log "swapping driver"
  wifi_off
  if ! rmmod qca6490; then wifi_on; fail "cannot unload stock qca6490"; fi
  if ! insmod $MODDIR/ko/qca6490-inbound.ko passthru_rx_filter=0 passthru_amsdu_max=1; then
    log "insmod patched FAILED: $(dmesg | tail -2 | tr '\n' ' ')"
    insmod $STOCK; wifi_on; fail "restored stock driver"
  fi
  wifi_on
  n=60; while [ $n -gt 0 ] && ! cmd wifi status 2>/dev/null | grep -q "Wifi is connected"; do n=$((n-1)); sleep 1; done
  [ $n -gt 0 ] && log "Wi-Fi connected" || log "Wi-Fi not connected after 60 s (continuing)"
fi
# wonder needs a 128 KB contiguous block (order 5, wonder_features_init). Right after boot memory can be too
# fragmented for it (-12, seen 2026-12-30): compact first; if it still fails, drop the clean caches and try again.
load_wonder() {
  [ -d /sys/module/wonder ] && return 0
  echo 1 > /proc/sys/vm/compact_memory 2>/dev/null
  insmod $MODDIR/ko/wonder.ko 2>/dev/null && return 0
  log "insmod wonder failed ($(dmesg | grep -iE 'wonder|page allocation' | tail -n 1)); freeing memory and trying again"
  sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null; echo 1 > /proc/sys/vm/compact_memory 2>/dev/null; sleep 2
  insmod $MODDIR/ko/wonder.ko
}
load_wonder || fail "insmod wonder failed twice"
rm -f $S/inbound.attempt; touch $S/inbound.ok
log "ok: patched driver and wonder loaded"
# Send speed chosen in the WebUI (TX_RATE, AMSDU_MAX in config). Runtime driver parameters only, reset at
# reboot and re-applied here; only whitelisted values reach /sys.
TX_RATE=; AMSDU_MAX=; . $CFG 2>/dev/null
P=/sys/module/qca6490/parameters
case "$TX_RATE" in 24|27|788|808) echo $TX_RATE > $P/passthru_rawtx_ucast_rate && log "send rate code $TX_RATE" ;; esac
case "$AMSDU_MAX" in 1|2|4|8|16) echo $AMSDU_MAX > $P/passthru_amsdu_max && log "amsdu_max $AMSDU_MAX" ;; esac
# Samsung ships proactive compaction off (0); the patched driver needs 64 KB contiguous blocks for new
# interfaces (hotspot, Wi-Fi on, mon0), so let the kernel keep some free. Runtime only; reset at reboot.
[ -w /proc/sys/vm/compaction_proactiveness ] && echo 20 > /proc/sys/vm/compaction_proactiveness
exec sh $MODDIR/inbound-watch.sh
