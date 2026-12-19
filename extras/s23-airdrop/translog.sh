# S23 AirDrop: transfer recorder. Started by inbound-watch.sh when a Quick Share/AirDrop session opens
# (wondertap0 appears) and TRANSFER_LOG=1 in the config. Writes one file per session to
# /data/adb/s23_airdrop/translogs/ and stops by itself when the session ends. Reads only: it changes
# nothing on the phone. Bounded: 20 MB and 30 min per file, newest 10 files kept.
export PATH=/system/bin:/system/xbin:/vendor/bin:$PATH
S=/data/adb/s23_airdrop; DIR=$S/translogs; PIDF=$DIR/.running
P=/sys/module/qca6490/parameters; W=/sys/module/wonder/parameters; N=/sys/class/net/mosey0/statistics
MAXB=20971520; MAXS=1800
mkdir -p $DIR
F=$DIR/$(date '+%Y%m%d-%H%M%S').log
echo $$ > $PIDF
rd() { cat $1 2>/dev/null || echo -; }
{
  echo "=== transfer log started $(date '+%d/%m/%Y %H:%M:%S'), uptime $(cut -d' ' -f1 /proc/uptime)"
  echo "--- config"; cat $S/config 2>/dev/null
  echo "--- driver: rate $(rd $P/passthru_rawtx_ucast_rate) amsdu_max $(rd $P/passthru_amsdu_max) rx_filter $(rd $P/passthru_rx_filter)"
  echo "--- mon0 channel: $(rd /sys/class/net/mon0/monitor_mode_channel)"
  echo "--- wifi"; cmd wifi status 2>/dev/null | head -n 4
  echo "--- memory: $(grep -E 'MemAvailable' /proc/meminfo)"
  echo "--- counters every second: time uptime | mosey0 rx_bytes tx_bytes | KB/s rx tx | rxbridge ok dup amsdu | tx merged"
} > $F

# Android log lines about Mosey/AWDL/Quick Share, and the kernel lines about the AirDrop path
logcat -v threadtime -T 1 2>/dev/null | grep --line-buffered -iE 'mosey|awdl|airdrop|nearby|quickshare|wonder' >> $F &
LP=$!
dmesg -W 2>/dev/null | grep --line-buffered -iE 'wonder|passthru|rxbridge|cnss:|fw crash|ssr|s23_airdrop' >> $F &
KP=$!

stop() {
  kill $LP $KP 2>/dev/null   # the rest of each pipe ends on its next write (broken pipe)
  {
    echo "--- speed.log at the end"; tail -n 5 $S/speed.log 2>/dev/null
    echo "=== stopped $(date '+%d/%m/%Y %H:%M:%S'): $1"
  } >> $F
  rm -f $PIDF
  ls -1t $DIR/*.log 2>/dev/null | tail -n +11 | while read f; do rm -f "$f"; done
  exit 0
}
trap 'stop "killed"' TERM INT

t0=$(cut -d. -f1 /proc/uptime); gone=0; prx=; ptx=
while true; do
  sleep 1
  up=$(cut -d' ' -f1 /proc/uptime)
  rx=$(rd $N/rx_bytes); tx=$(rd $N/tx_bytes); krx=-; ktx=-
  [ -n "$prx" ] && [ "$rx" != - ] && [ "$prx" != - ] && { krx=$(( (rx - prx) / 1024 )); ktx=$(( (tx - ptx) / 1024 )); }
  prx=$rx; ptx=$tx
  echo "[cnt] $(date +%T) $up | $rx $tx | $krx $ktx | $(rd $W/rxbridge_count) $(rd $W/rxbridge_dup_count) $(rd $W/rxbridge_amsdu_count) | $(rd $P/passthru_amsdu_aggregates)" >> $F
  if ip link show wondertap0 >/dev/null 2>&1; then gone=0; else gone=$((gone + 1)); fi
  [ $gone -ge 5 ] && stop "session ended"
  grep -q '^TRANSFER_LOG=1' $S/config 2>/dev/null || stop "turned off in the WebUI"
  [ $(( ${up%.*} - t0 )) -ge $MAXS ] && stop "30 min limit"
  [ $(wc -c < $F) -ge $MAXB ] && stop "20 MB limit"
done
