# Phone side: native RX step (b), one timed RX-filter window during an AirDrop receive (docs/inbound/native-rx.md).
#   sh nrx-test.sh status        parameters and counters, changes nothing
#   sh nrx-test.sh window N      wait (up to 5 min) for a receive that is moving, then filter on for N seconds
# Run as root, detached: su -c "nsenter -t 1 -m -- setsid sh nrx-test.sh window 5 </dev/null >/dev/null 2>&1 &"
# Writes only passthru_nrx_filter (the driver switches it off by itself) and its log, /data/adb/s23_airdrop/nrx-test.log.
export PATH=/system/bin:/system/xbin:/vendor/bin:$PATH
P=${S23_PARAMS:-/sys/module/qca6490/parameters}; S=${S23_STATE:-/data/adb/s23_airdrop}; L=$S/nrx-test.log
NS=${S23_NS:-/sys/class/net/mosey0/statistics}
up() { cut -d' ' -f1 /proc/uptime; }
say() { echo "$(up) $*" | tee -a $L; }
flush() { fsync $L 2>/dev/null || sync; }
die() { say "STOP: $*"; flush; exit 1; }
get() { echo " $1" | grep -o " $2=[^ ]*" | head -n 1 | cut -d= -f2; }    # value of key $2 in the line $1
[ -w $P/passthru_nrx_filter ] || die "the running driver has no passthru_nrx_filter: step (b) build not loaded"
case "$1" in
status)
  for f in passthru_nrx_decap passthru_nrx_auth passthru_nrx_deliver passthru_rx_filter passthru_nrx_filter passthru_nrx_filter_state passthru_rx_filter_state passthru_nrx_stats; do
    echo "$f: $(cat $P/$f)"
  done ;;
window)
  N=$2; case "$N" in ''|*[!0-9]*) die "usage: window <seconds 1-300>" ;; esac
  [ "$(cat $P/passthru_nrx_deliver)" = N ] || die "passthru_nrx_deliver is on; this test wants it off"
  [ "$(cat $P/passthru_rx_filter)" = N ] || die "the old passthru_rx_filter is on"
  say "== window $N s: waiting for a receive (decap=$(cat $P/passthru_nrx_decap) auth=$(cat $P/passthru_nrx_auth))"; flush
  # moving = 3 s in a row above 3 KB/s received, with the iPhone's peer there
  t=0; ok=0; last=
  while [ $ok -lt 3 ]; do
    t=$((t + 1)); [ $t -gt 300 ] && die "no receive seen in 5 minutes; the filter was never switched on"
    rx=$(cat $NS/rx_bytes 2>/dev/null); f=$(get "$(cat $P/passthru_nrx_filter_state)" foreign)
    if [ -n "$rx" ] && [ -n "$last" ] && [ $((rx - last)) -gt 3072 ] && [ "${f:-0}" -gt 0 ]; then ok=$((ok + 1)); else ok=0; fi
    last=$rx; sleep 1
  done
  a=$(cat $P/passthru_nrx_stats); b0=$(cat $NS/rx_bytes)
  say "before: $a"; say "before: $(cat $P/passthru_nrx_filter_state) mosey0_rx=$b0"; say "FILTER ON for $N s, now"; flush
  echo $N > $P/passthru_nrx_filter 2>/dev/null || die "the driver refused; reason in wifi-kmsg.log (S23NRX: filter on refused)"
  t=0
  while [ "$(cat $P/passthru_nrx_filter)" != 0 ]; do
    t=$((t + 1)); [ $t -gt $((N + 10)) ] && { echo 0 > $P/passthru_nrx_filter; die "the driver's timer did not switch the filter off; asked it to, now read the status"; }
    say "on: left=$(cat $P/passthru_nrx_filter) mosey0_rx=$(cat $NS/rx_bytes 2>/dev/null) $(cat $P/passthru_nrx_stats)"; flush; sleep 1
  done
  z=$(cat $P/passthru_nrx_stats); b1=$(cat $NS/rx_bytes 2>/dev/null)
  say "off: $(cat $P/passthru_nrx_filter_state) | $(cat $P/passthru_rx_filter_state)"
  r="in the window:"
  for k in main nullq raw reo stack nopeer drop dropped err data retry dup; do r="$r $k=$(($(get "$z" $k) - $(get "$a" $k)))"; done
  say "$r mosey0_rx=$((${b1:-$b0} - b0))"; flush
  t=0; while [ $t -lt 20 ]; do sleep 1; t=$((t + 1)); done
  b2=$(cat $NS/rx_bytes 2>/dev/null)
  if [ -n "$b1" ] && [ -n "$b2" ]; then say "20 s after: mosey0_rx=$((b2 - b1)) (above 0: the transfer went on)"; else say "20 s after: the session is over"; fi
  say "after: $(cat $P/passthru_nrx_stats)"; say "== end"; flush ;;
*) echo "usage: status | window <seconds>" ;;
esac
