# S23 AirDrop (inbound): watcher loop (1 s). Brings mon0 up while a Mosey session (wondertap0) exists.
# Never unloads any module.
unset ASH_STANDALONE
export PATH=/system/bin:/system/xbin:/vendor/bin:$PATH
MODDIR=${0%/*}; S=/data/adb/s23_airdrop; L=$S/inbound.log; T=$MODDIR/nl80211tool
log() { echo "$(cut -d' ' -f1 /proc/uptime) $*" >> $L; }
[ "$(cat $L 2>/dev/null | wc -c)" -gt 262144 ] && mv -f $L $L.1
MON_FREQ=5745; [ -f $S/config ] && . $S/config
SVC=com.google.android.mosey/.ExternalSharingService
PERMS="BLUETOOTH_SCAN BLUETOOTH_ADVERTISE NEARBY_WIFI_DEVICES ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION ACCESS_BACKGROUND_LOCATION ACCESS_MEDIA_LOCATION ACCESS_LOCAL_NETWORK READ_MEDIA_VISUAL_USER_SELECTED"
i=0; last=; heal=0; lastc=0; lastd=-600; dint=600; frag=0
# Per-transfer speed for the WebUI: Mosey's data goes over mosey0, so its byte counters are sampled every
# tick (Android's sh has 32-bit arithmetic: keep every product below 2^31). A transfer is a run of samples above 20 KB/s, ended by 3 s below it or by mosey0 going away; one
# line per transfer of 100 KB or more goes to speed.log (last 30 kept).
# transfer logs (translog.sh) last one boot: the folder is emptied at the first watcher start after a
# reboot (boot_id changes at every boot, so restarting the watcher alone keeps them)
TD=$S/translogs; bid=$(cat /proc/sys/kernel/random/boot_id)
[ "$(cat $TD/.boot 2>/dev/null)" = "$bid" ] || { rm -rf $TD; mkdir -p $TD; echo "$bid" > $TD/.boot; log "transfer logs of the last boot deleted"; }
SPL=$S/speed.log; SPD=/sys/module/qca6490/parameters; NS=/sys/class/net/mosey0/statistics
sp_t=; sp_b=0; sp_tb=0; sp_cs=0; sp_pk=0; sp_idle=0
sp_flush() {
  if [ $sp_b -ge 102400 ] && [ $sp_cs -gt 0 ]; then
    dir=sent; [ $sp_tb -lt $((sp_b / 2)) ] && dir=received
    echo "$(date '+%d/%m %H:%M:%S') $dir $((sp_b / 1024)) KB in $((sp_cs / 100)).$((sp_cs % 100 / 10)) s: avg $((sp_b / 1024 * 100 / sp_cs)) KB/s, peak $((sp_pk / 1024)) KB/s (rate $(cat $SPD/passthru_rawtx_ucast_rate 2>/dev/null), frames $(cat $SPD/passthru_amsdu_max 2>/dev/null))" >> $SPL
    tail -n 30 $SPL > $SPL.t && mv -f $SPL.t $SPL
  fi
  sp_b=0; sp_tb=0; sp_cs=0; sp_pk=0; sp_idle=0
}
# free blocks of 64 KB or larger (buddy order >= 4) that the driver can use: CMA is reserved for camera/display
# buffers and holds most large free blocks on this phone, so /proc/buddyinfo (which includes it) overstates
bigfree() { awk '/zone +Normal, type +(Unmovable|Movable|Reclaimable) / {n++; for (k=11; k<=NF; k++) s+=$k} END {if (n) print s+0}' /proc/pagetypeinfo 2>/dev/null; }
state() { [ "$last" = "$1" ] || { last=$1; log "$1"; }; }
# mon0 must listen where Mosey transmits and tells the iPhone it is (wonder0's channel). Mosey picks it from
# the country and Play services config, so read it from mosey_daemon's own line of this session
# ("Switching channel to ChN", last 2 minutes of log) instead of a fixed MON_FREQ; MON_FREQ is the fallback.
monfreq() {
  c=$(logcat -d -T "$(date -d @$(( $(date +%s) - 120 )) '+%m-%d %H:%M:%S.000')" -s mosey_daemon 2>/dev/null |
    grep -o 'Switching channel to Ch[0-9]*' | tail -n 1 | grep -o '[0-9]*$')
  case "$c" in
    [1-9]|1[0-3]) echo $((2407 + c * 5)) ;;                       # 2.4 GHz
    3[2-9]|[4-9][0-9]|1[0-7][0-9]) echo $((5000 + c * 5)) ;;      # 5 GHz (32-179)
    *) echo $MON_FREQ ;;
  esac
}
# Black box of the native-RX tests: during a session the driver's counters go to nrx-blackbox.log every tick and
# are forced to flash, together with the kernel-line recorder, so they survive a hard reset (at most ~1 s is lost).
BB=$S/nrx-blackbox.log; WP=/sys/module/wonder/parameters; bb=0
bbflush() { fsync "$@" 2>/dev/null || sync; }
bbline() {
  c=; for f in queued sent completed failed dropped retried; do c="$c $f=$(cat $SPD/passthru_rawtx_$f 2>/dev/null)"; done
  echo "$(cut -d' ' -f1 /proc/uptime) deliver=$(cat $SPD/passthru_nrx_deliver) $(cat $SPD/passthru_nrx_stats) | nrx: $(cat $SPD/passthru_nrx_filter_state 2>/dev/null) left=$(cat $SPD/passthru_nrx_filter 2>/dev/null) | filter: $(cat $SPD/passthru_rx_filter_state) | mosey0 rx=$(cat $NS/rx_bytes 2>/dev/null) tx=$(cat $NS/tx_bytes 2>/dev/null) | rawtx:$c | bridge n=$(cat $WP/rxbridge_count 2>/dev/null) dup=$(cat $WP/rxbridge_dup_count 2>/dev/null)" >> $BB
}
blackbox() {   # $1 = 1 while a session exists
  [ -r $SPD/passthru_nrx_stats ] || return
  if [ $1 = 1 ]; then
    if [ $bb = 0 ]; then
      bb=1
      [ "$(cat $BB 2>/dev/null | wc -c)" -gt 1048576 ] && mv -f $BB $BB.1
      echo "== session start $(date '+%d/%m %H:%M:%S') boot $bid" >> $BB
    fi
    bbline; bbflush $BB $S/wifi-kmsg.log
  elif [ $bb = 1 ]; then
    bb=0; bbline; echo "== session end $(date '+%d/%m %H:%M:%S')" >> $BB; bbflush $BB
  fi
}
# a session that never ended belongs to a boot that died during it
l=$(grep '^== ' $BB 2>/dev/null | tail -n 1)
case "$l" in "== session start"*) case "$l" in *"$bid") ;; *) echo "== RESET during the session above (new boot $bid)" >> $BB; log "black box: the last boot died during a session, see nrx-blackbox.log" ;; esac ;; esac
# After a kernel panic Samsung writes the dead boot's kernel log here (pstore is empty on this phone), sometimes
# minutes after boot: look once a minute during the first 20, keep the 3 newest.
CR=$S/crash
crashlogs() {
  for f in $(ls -t /data/log/dumpstate_lastkmsg_*_KP.log.gz 2>/dev/null | head -n 3); do
    [ -f $CR/${f##*/} ] && continue
    mkdir -p $CR && cp $f $CR/.t && mv -f $CR/.t $CR/${f##*/} && log "kernel panic log saved: $CR/${f##*/}"
  done
  ls -t $CR/*_KP.log.gz 2>/dev/null | tail -n +4 | while read -r f; do rm -f "$f"; done
}
mon_f=; mon_age=0
while true; do
  [ $i -le 1200 ] && [ $((i % 60)) = 0 ] && crashlogs
  # Play Store silently updates Mosey into /data/app; that build (seen: 1.0.980159239) stalls every AWDL
  # upload. The module's copy in /system_ext is the known-good one, so drop the update as soon as it lands.
  if ls -d /data/app/*/com.google.android.mosey-* >/dev/null 2>&1; then
    cmd package uninstall-system-updates com.google.android.mosey >/dev/null 2>&1
    for p in $PERMS; do pm grant --user 0 com.google.android.mosey android.permission.$p 2>/dev/null; done
    log "Mosey Play Store update removed, permissions re-granted"
  fi
  has_wt=0; ip link show wondertap0 >/dev/null 2>&1 && has_wt=1
  has_mon=0; ip link show mon0 >/dev/null 2>&1 && has_mon=1
  blackbox $has_wt
  # transfer recorder (TRANSFER_LOG=1, toggled in the WebUI): one file per session in $S/translogs,
  # translog.sh stops by itself when the session ends or the option is turned off
  if [ $has_wt = 1 ] && grep -q '^TRANSFER_LOG=1' $S/config 2>/dev/null; then
    tp=$(cat $S/translogs/.running 2>/dev/null)
    if [ -z "$tp" ] || ! kill -0 "$tp" 2>/dev/null; then
      setsid sh $MODDIR/translog.sh </dev/null >/dev/null 2>&1 &
      log "transfer log: recording this session"
    fi
  fi
  read up _ < /proc/uptime; now=${up%.*}${up#*.}   # centiseconds
  if [ -r $NS/tx_bytes ]; then
    tx=$(cat $NS/tx_bytes); rx=$(cat $NS/rx_bytes)
    if [ -n "$sp_t" ]; then
      dt=$((now - sp_t)); dtx=$((tx - sp_tx)); d=$((dtx + rx - sp_rx)); bps=0
      [ $dt -gt 0 ] && bps=$((d / dt * 100))
      if [ $bps -ge 20480 ]; then
        sp_b=$((sp_b + d)); sp_tb=$((sp_tb + dtx)); sp_cs=$((sp_cs + dt)); sp_idle=0
        [ $bps -gt $sp_pk ] && sp_pk=$bps
      else
        sp_idle=$((sp_idle + dt)); [ $sp_idle -ge 300 ] && [ $sp_b -gt 0 ] && sp_flush
      fi
    fi
    sp_t=$now; sp_tx=$tx; sp_rx=$rx
  elif [ -n "$sp_t" ]; then
    sp_flush; sp_t=
  fi
  # mon0 for every Mosey session (send to iPhones needs it too); the driver keeps the STA up
  # (qca6490 param mon_keep_sta=1), so the router link survives.
  [ $has_wt = 0 ] && { heal=0; mon_age=0; }   # retries are per session
  # Mosey may log its channel just after wondertap0 appears: re-read it 3 s and 10 s after mon0 came up and,
  # if it differs, drop mon0 and rebuild it right away on Mosey's channel (the tested path, no live retune)
  if [ $has_wt = 1 ] && [ $has_mon = 1 ] && [ -n "$mon_f" ]; then
    mon_age=$((mon_age + 1))
    if [ $mon_age = 3 ] || [ $mon_age = 10 ]; then
      nf=$(monfreq)
      if [ "$nf" != "$mon_f" ]; then
        log "Mosey is on $nf, mon0 on $mon_f: rebuilding mon0"
        ip link set mon0 down; $T del mon0; has_mon=0; mon_age=0
      fi
    fi
  fi
  if [ $has_wt = 1 ] && [ $has_mon = 0 ]; then
    phy=$(cat /sys/class/net/wlan0/phy80211/index 2>/dev/null)
    if [ -z "$phy" ]; then state "wondertap0 up but wlan0 phy missing"
    elif ! $T addmon "$phy" mon0 otherbss; then state "addmon failed"
    else
      ip link set mon0 up
      if [ ! -e /sys/class/net/mon0/monitor_mode_channel ]; then
        # the driver failed to allocate mon0's vdev (fragmented memory: "DP VDEV memory allocation failed");
        # the netdev exists but receives nothing. Compact memory and let the next tick rebuild it.
        if [ $heal -lt 3 ]; then
          heal=$((heal+1))
          ip link set mon0 down; $T del mon0
          echo 1 > /proc/sys/vm/compact_memory 2>/dev/null
          log "mon0 came up dead (driver allocation failed); compacted memory, retry $heal/3"
        else state "mon0 dead after 3 retries: memory too fragmented, reboot"; fi   # left in place: no retry loop
      else
        heal=0; mon_f=$(monfreq); mon_age=0
        echo "$mon_f 0" > /sys/class/net/mon0/monitor_mode_channel && echo "$mon_f" > $S/mon0.freq || log "set channel $mon_f failed"
        echo mon0 > /sys/module/wonder/parameters/rxbridge || log "bridge attach failed"
        state "session: mon0 up on $mon_f ($([ "$mon_f" = "$MON_FREQ" ] && echo "MON_FREQ or Mosey's channel" || echo "Mosey's channel")), bridged"
      fi
    fi
  elif [ $has_wt = 0 ] && [ $has_mon = 1 ]; then
    ip link set mon0 down; $T del mon0; heal=0; rm -f $S/mon0.freq
    state "session ended: mon0 removed"
  fi
  i=$((i+1))
  if [ $((i % 20)) = 0 ]; then
    # The patched driver needs a 64 KB contiguous block (buddy order 4) for every new interface (hotspot,
    # Wi-Fi on, mon0). After hours of uptime none is left and those fail ("page allocation failure:
    # order:4" in dp_vdev_attach_wifi3). Compact while fewer than 8 are free: at most every 5 min,
    # or every minute while none is left (a full pass costs ~0.1-1 s CPU). The kernel's own proactive compaction (set in
    # inbound-apply.sh) does most of the work.
    big=$(bigfree)
    now=$(cut -d. -f1 /proc/uptime)
    [ "${big:-0}" -ge 8 ] && { frag=0; dint=600; }   # recovered on its own
    if [ "${big:-8}" -lt 8 ] && [ $((now - lastc)) -ge $([ "$big" = 0 ] && echo 60 || echo 300) ]; then
      lastc=$now
      echo 1 > /proc/sys/vm/compact_memory 2>/dev/null
      big2=$(bigfree)
      # Compaction can't make free blocks when almost nothing is free (seen 2026-11-28: 230 MB free, swap full,
      # 0 -> 0 all day). Dropping the clean caches (3: also dentries/inodes, which sit in unmovable blocks)
      # gave 0 -> 1764 and the hotspot started. Re-reading files costs: every 10 min at most, doubling up to
      # 1 h while a drop doesn't help; never during a session (sync could stall the receive and mon0).
      if [ "${big2:-0}" -lt 8 ] && [ $has_mon = 0 ] && [ $((now - lastd)) -ge $dint ]; then
        lastd=$now; sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null
        echo 1 > /proc/sys/vm/compact_memory 2>/dev/null; big2=$(bigfree)
        log "dropped file cache: free 64 KB blocks $big -> $big2"
        [ "${big2:-0}" -lt 8 ] && { dint=$((dint * 2)); [ $dint -gt 3600 ] && dint=3600; }
      fi
      # log only on the change to "still fragmented", not on every pass
      if [ "${big2:-0}" -lt 8 ]; then
        [ $frag = 0 ] && log "memory still fragmented after compaction ($big -> $big2 free 64 KB blocks); hotspot/Wi-Fi start may fail"
        frag=1
      else frag=0; fi
    fi
    if [ ! -d /system_ext/priv-app/MoseyApp ]; then
      state "Mosey app not mounted (outbound disabled?)"
    elif ! dumpsys activity services com.google.android.mosey 2>/dev/null | grep -q 'startRequested=true'; then
      # only uid 1000 may start it (needs ACCESS_NEARBY_SHARE_API, no background limits)
      r=$(su 1000 -c "am start-service --user 0 -n $SVC" 2>&1 | grep -E 'Error' | head -n 1)
      state "mosey keep-alive: ${r:-started}"
    fi
  fi
  sleep 1
done
