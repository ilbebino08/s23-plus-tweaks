# Phone side: put a test build of the inbound driver into the installed s23_airdrop module, or take it out.
#   sh driver-swap.sh install <dir>   <dir> holds SHA256SUMS, qca6490-inbound.ko and/or wonder.ko, and optionally
#                                     the module's scripts in scripts/ (with BASE: the hashes they replace)
#   sh driver-swap.sh status          which build is in place, and whether this boot loaded it
#   sh driver-swap.sh undo            put the module's own files back
# Run as root. Writes only inside /data/adb/modules/s23_airdrop (ko/*.ko, *.sh, payload.sha256) and a backup folder in
# /data/adb/s23_airdrop. No partition is written, nothing is loaded or unloaded: the new files are used at
# the next FULL reboot + DFRoot (the running driver can't be unloaded).
export PATH=/system/bin:/system/xbin:/vendor/bin:$PATH
S=${S23_STATE:-/data/adb/s23_airdrop}; M=${S23_MODULE:-/data/adb/modules/s23_airdrop}; B=$S/driver-backup
die() { echo "STOP: $*"; exit 1; }
sum() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }
[ -d "$M/ko" ] && [ -f "$M/payload.sha256" ] || die "module s23_airdrop not found in $M"
case "$1" in
install)
  D=$2; [ -f "$D/SHA256SUMS" ] || die "usage: install <dir with SHA256SUMS and the .ko files>"
  (cd "$D" && sha256sum -c SHA256SUMS) || die "damaged download; nothing changed"
  [ -e "$M/disable" ] && die "the module is disabled in KernelSU"
  if [ ! -f $B/payload.sha256 ]; then   # first install only: keep the module's own files
    (cd "$M" && sha256sum -c payload.sha256 >/dev/null 2>&1) || die "the installed module is already modified; reinstall it first"
    rm -rf $B.tmp; mkdir -p $B.tmp &&
      cp "$M/ko/qca6490-inbound.ko" "$M/ko/wonder.ko" "$M/payload.sha256" $B.tmp/ && sync && mv $B.tmp $B || die "backup failed; nothing changed"
  fi
  # scripts: replace only versions this build was made from, so an edit made on the phone isn't lost
  for p in "$D"/scripts/*.sh; do
    [ -f "$p" ] || continue; f=${p##*/}; h=$(sum "$M/$f")
    [ "$h" = "$(sum "$p")" ] || grep -q "^$h  $f\$" "$D/scripts/BASE" || [ "$FORCE" = 1 ] ||
      die "$f on the phone is not the version this build expects; nothing changed. FORCE=1 replaces it anyway (undo brings it back)"
  done
  for p in "$D"/scripts/*.sh; do
    [ -f "$p" ] || continue; f=${p##*/}
    [ -f $B/scripts/$f ] || { mkdir -p $B/scripts && cp "$M/$f" $B/scripts/$f.tmp && mv $B/scripts/$f.tmp $B/scripts/$f; } || die "backup of $f failed; nothing changed"
  done
  n=0
  for f in qca6490-inbound.ko wonder.ko; do
    grep -q " $f\$" "$D/SHA256SUMS" || continue
    cp "$D/$f" "$M/ko/$f.new" && chmod 644 "$M/ko/$f.new" && mv -f "$M/ko/$f.new" "$M/ko/$f" || die "copy of $f failed; run undo"
    sed -i "s|^[0-9a-f]*  ko/$f\$|$(sum "$M/ko/$f")  ko/$f|" "$M/payload.sha256"; n=$((n + 1))
  done
  for p in "$D"/scripts/*.sh; do
    [ -f "$p" ] || continue; f=${p##*/}
    cp "$p" "$M/$f.new" && chmod 755 "$M/$f.new" && mv -f "$M/$f.new" "$M/$f" || die "copy of $f failed; run undo"; n=$((n + 1))
  done
  [ $n -gt 0 ] || die "nothing to install listed in SHA256SUMS"
  sync
  (cd "$M" && sha256sum -c payload.sha256) || die "check failed; run undo"
  echo "OK: $n file(s) in place. Now a FULL reboot, then DFRoot."
  ;;
undo)
  [ -f $B/payload.sha256 ] || die "no backup: nothing to undo"
  for f in qca6490-inbound.ko wonder.ko; do
    cp $B/$f "$M/ko/$f.new" && chmod 644 "$M/ko/$f.new" && mv -f "$M/ko/$f.new" "$M/ko/$f" || die "restore of $f failed"
  done
  for p in $B/scripts/*.sh; do
    [ -f $p ] || continue; f=${p##*/}
    cp $p "$M/$f.new" && chmod 755 "$M/$f.new" && mv -f "$M/$f.new" "$M/$f" || die "restore of $f failed"
  done
  cp $B/payload.sha256 "$M/payload.sha256"; sync
  (cd "$M" && sha256sum -c payload.sha256) || die "check failed; reinstall the module zip"
  rm -rf $B; echo "OK: original files back. Now a FULL reboot, then DFRoot."
  ;;
status)
  echo "kernel:  $(uname -r)"
  [ -f $B/payload.sha256 ] && echo "build:   TEST build installed" || echo "build:   the module's own files"
  for f in qca6490-inbound.ko wonder.ko; do echo "  $(sum "$M/ko/$f" | cut -c1-12)  $f"; done
  (cd "$M" && sha256sum -c payload.sha256 >/dev/null 2>&1) && echo "hashes:  ok" || echo "hashes:  MISMATCH"
  # the build-id of what the kernel is running now, to compare with BUILD-IDS of the test build
  for k in qca6490 wonder; do
    id=$(od -An -v -tx1 /sys/module/$k/notes/.note.gnu.build-id 2>/dev/null | tr -d ' \n' | tail -c 40)
    echo "running: $k ${id:-not loaded}"
  done
  [ -f /sys/module/qca6490/parameters/passthru_rx_filter ] && echo "driver:  patched, passthru_rx_filter=$(cat /sys/module/qca6490/parameters/passthru_rx_filter)" ||
    echo "driver:  stock or not loaded"
  [ -f /sys/module/qca6490/parameters/passthru_nrx_stats ] &&
    echo "native rx: deliver=$(cat /sys/module/qca6490/parameters/passthru_nrx_deliver) $(cat /sys/module/qca6490/parameters/passthru_nrx_stats)"
  [ -f $S/nrx-blackbox.log ] && { echo "black box:"; tail -n 4 $S/nrx-blackbox.log; }
  grep '^INBOUND=' $S/config 2>/dev/null
  echo "wifi:    $(cmd wifi status 2>/dev/null | head -n 1)"
  echo "last log lines:"; tail -n 6 $S/inbound.log 2>/dev/null
  echo "last transfers:"; tail -n 3 $S/speed.log 2>/dev/null
  ;;
*) die "usage: install <dir> | status | undo" ;;
esac
