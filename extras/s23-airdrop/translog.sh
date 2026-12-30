# S23 AirDrop: transfer recorder. Started by inbound-watch.sh when a Quick Share/AirDrop session opens
# (wondertap0 appears) and TRANSFER_LOG=1 in the config. Writes one file per session to
# /data/adb/s23_airdrop/translogs/ and stops by itself when the session ends. Reads only: it changes
# nothing on the phone. Bounded: 20 MB and 30 min per file, newest 10 files kept.
# CAPTURE_RADIO=1 (WebUI) also saves 20 s of mon0 (radiotap headers, first 256 bytes of each frame) to a .pcap
# next to the log, from the moment a transfer starts (20 KB/s or more on mosey0); at most 30 MB.
export PATH=/system/bin:/system/xbin:/vendor/bin:$PATH
S=/data/adb/s23_airdrop; DIR=$S/translogs; PIDF=$DIR/.running
P=/sys/module/qca6490/parameters; W=/sys/module/wonder/parameters; N=/sys/class/net/mosey0/statistics
MAXB=20971520; MAXS=1800; CAPS=20; CAPB=31457280
mkdir -p $DIR
F=$DIR/$(date '+%Y%m%d-%H%M%S').log; PC=${F%.log}.pcap
echo $$ > $PIDF
rd() { cat $1 2>/dev/null || echo -; }
# Mosey's radio channel, from mosey_daemon's own log line of this session (the last 2 minutes)
moseych() {
  logcat -d -T "$(date -d @$(( $(date +%s) - 120 )) '+%m-%d %H:%M:%S.000')" -s mosey_daemon 2>/dev/null |
    grep -o 'Switching channel to Ch[0-9]*' | tail -n 1 | grep -o '[0-9]*$'
}
# addresses and channels: which MAC the iPhone must send to, and where each radio is tuned
netinfo() {
  for i in wlan0 wonder0 wondertap0 mosey0 mon0; do
    [ -e /sys/class/net/$i ] && echo "  $i mac $(rd /sys/class/net/$i/address) type $(rd /sys/class/net/$i/type)"
  done
  # the driver's monitor_mode_channel file can't be read back; inbound-watch.sh records what it wrote
  echo "  mon0 frequency: $(rd $S/mon0.freq) MHz"
  echo "  Mosey channel: Ch$(moseych)"
  echo "  wifi: $(cmd wifi status 2>/dev/null | grep -oE 'Wifi is [a-z ]+' | head -n 1), $(cmd wifi status 2>/dev/null | grep -oE 'Frequency: [0-9]+MHz' | head -n 1)"
}
{
  echo "=== transfer log started $(date '+%d/%m/%Y %H:%M:%S'), uptime $(cut -d' ' -f1 /proc/uptime)"
  echo "--- config"; cat $S/config 2>/dev/null
  echo "--- driver: rate $(rd $P/passthru_rawtx_ucast_rate) amsdu_max $(rd $P/passthru_amsdu_max) rx_filter $(rd $P/passthru_rx_filter)"
  echo "--- addresses and channels"; netinfo
  echo "--- wifi"; cmd wifi status 2>/dev/null | head -n 4
  echo "--- memory: $(grep -E 'MemAvailable' /proc/meminfo)"
  echo "--- counters every second: time uptime | mosey0 rx_bytes tx_bytes | KB/s rx tx | rxbridge ok dup amsdu | tx merged"
} > $F

# Android log lines about Mosey/AWDL/Quick Share, and the kernel lines about the AirDrop path
logcat -v threadtime -T 1 2>/dev/null | grep --line-buffered -iE 'mosey|awdl|airdrop|nearby|quickshare|wonder' >> $F &
LP=$!
dmesg -W 2>/dev/null | grep --line-buffered -iE 'wonder|passthru|rxbridge|cnss:|fw crash|ssr|s23_airdrop' >> $F &
KP=$!

CP=; cap=0; ct=0   # radio capture: tcpdump pid, 0 = not yet / 1 = running / 2 = done, seconds so far
capstop() {
  [ -n "$CP" ] || return
  kill -INT $CP 2>/dev/null; sleep 1; kill $CP 2>/dev/null; CP=; cap=2
  echo "--- radio capture stopped ($1): $(basename $PC) $(( $(wc -c < $PC 2>/dev/null || echo 0) / 1024 )) KB" >> $F
  cat $PC.err >> $F 2>/dev/null; rm -f $PC.err
}
capstart() {
  echo "--- radio capture started $(date +%T) (20 s, mon0)"; netinfo
  # radiotap link type; without -y if this driver's monitor interface does not offer it
  tcpdump -p -i mon0 -y IEEE802_11_RADIO -s 256 -U -w $PC 2>$PC.err &
  CP=$!; sleep 1
  if ! kill -0 $CP 2>/dev/null; then
    tcpdump -p -i mon0 -s 256 -U -w $PC 2>>$PC.err & CP=$!
  fi
  cap=1; ct=0
}
stop() {
  capstop "$1"
  kill $LP $KP 2>/dev/null   # the rest of each pipe ends on its next write (broken pipe)
  {
    echo "--- addresses and channels at the end"; netinfo
    echo "--- speed.log at the end"; tail -n 5 $S/speed.log 2>/dev/null
    echo "=== stopped $(date '+%d/%m/%Y %H:%M:%S'): $1"
  } >> $F
  rm -f $PIDF
  ls -1t $DIR/*.log 2>/dev/null | tail -n +11 | while read f; do rm -f "$f" "${f%.log}.pcap"; done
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
  if [ $cap = 0 ] && [ "$krx" != - ] && [ $(( krx + ktx )) -ge 20 ] && [ -e /sys/class/net/mon0 ] &&
     grep -q '^CAPTURE_RADIO=1' $S/config 2>/dev/null; then capstart >> $F; fi
  if [ $cap = 1 ]; then
    ct=$((ct + 1))
    if ! kill -0 $CP 2>/dev/null; then capstop "tcpdump exited"
    elif [ $ct -ge $CAPS ]; then capstop "20 s"
    elif [ $(wc -c < $PC 2>/dev/null || echo 0) -ge $CAPB ]; then capstop "30 MB limit"; fi
  fi
  echo "[cnt] $(date +%T) $up | $rx $tx | $krx $ktx | $(rd $W/rxbridge_count) $(rd $W/rxbridge_dup_count) $(rd $W/rxbridge_amsdu_count) | $(rd $P/passthru_amsdu_aggregates)" >> $F
  if ip link show wondertap0 >/dev/null 2>&1; then gone=0; else gone=$((gone + 1)); fi
  [ $gone -ge 5 ] && stop "session ended"
  grep -q '^TRANSFER_LOG=1' $S/config 2>/dev/null || stop "turned off in the WebUI"
  [ $(( ${up%.*} - t0 )) -ge $MAXS ] && stop "30 min limit"
  [ $(wc -c < $F) -ge $MAXB ] && stop "20 MB limit"
done
