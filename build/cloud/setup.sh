#!/bin/bash
# One-command build environment for the inbound driver on a fresh x86_64 Ubuntu 24.04 VM (Claude Code cloud
# session or similar). No Docker: everything runs natively. Idempotent: finished steps are skipped.
#
#   bash build/cloud/setup.sh          then   bash build/cloud/build.sh
#
# Needs: `gh` (or GH_TOKEN) with read access to the private inputs repo, and android.googlesource.com
# reachable (compiler). Creates /work, plus links /repo /main -> this checkout and /clang, /out.
#   /work/s23      S23+ kernel tree + dataipa     /work/s24   S24 wlan tree (qcacld-3.0 5.2.1.139P + wonder)
#   /work/phone    the phone's modules + shipped ko/          /work/out23v  prepared kernel build dir
#   /work/symvers/s911   CRCs for modpost, from the phone's modules
set -euo pipefail
HERE=$(cd "$(dirname "$0")/../.." && pwd)
SRCREPO=${SRCREPO:-ilbebino08/s23-airdrop-src}
CLANG_URL=${CLANG_URL:-https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86/+archive/android-13.0.0_r0.100/clang-r450784e.tar.gz}
export JOBS=${JOBS:-4}
step() { echo "== $*"; }

step "packages"
command -v pahole >/dev/null && command -v bison >/dev/null && command -v flex >/dev/null && [ -f /usr/include/libelf.h ] &&
  [ -f /usr/include/openssl/ssl.h ] && command -v clang-16 >/dev/null || {
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends make bc bison flex libssl-dev \
    libelf-dev python3 cpio kmod rsync xz-utils file perl gcc g++ libc6-dev dwarves clang-16 >/dev/null; }

mkdir -p /work/dl /work/clang /work/out
ln -sfn "$HERE" /repo; ln -sfn "$HERE" /main; ln -sfn /work/clang /clang; ln -sfn /work/out /out

step "inputs"
fetch() { # <asset> <dir>: download, check against SHA256SUMS, unpack, delete the tarball
  [ -f "$2/.done" ] && return 0
  local rel=repos/$SRCREPO/releases/tags/sources id
  for f in SHA256SUMS "$1"; do
    id=$(gh api "$rel" --jq ".assets[]|select(.name==\"$f\").id")
    gh api -H "Accept: application/octet-stream" "repos/$SRCREPO/releases/assets/$id" > /work/dl/$f
  done
  (cd /work/dl && grep " $1\$" SHA256SUMS | sha256sum -c -)
  mkdir -p "$2"; tar xzf "/work/dl/$1" -C "$2"; rm "/work/dl/$1"; touch "$2/.done"
}
fetch s23-kernel.tar.gz /work/s23
fetch s24-wlan.tar.gz /work/s24
fetch phone-modules.tar.gz /work/phone

step "compiler clang-r450784e"
if [ ! -x /work/clang/bin/clang ]; then
  curl -fsSL --retry 4 -o /work/dl/clang.tar.gz "$CLANG_URL"
  tar xzf /work/dl/clang.tar.gz -C /work/clang; rm /work/dl/clang.tar.gz
fi
# must be the compiler that built the phone's kernel (CFI type hashes are compiler-derived)
want=$(grep -o 'Android ([0-9]*, based on r[0-9a-z]*) clang version [0-9.]*' /work/phone/proc_version)
/work/clang/bin/clang --version | grep -qF "$want" || { echo "wrong compiler: want '$want'"; exit 1; }
echo "$want"

step "symbol CRCs from the phone's modules"
S=/work/symvers/s911
if [ ! -s $S/Module.symvers.base ]; then
  M=/work/phone/.symvers-in; T=/work/phone/.symvers-out
  rm -rf $M $T; mkdir -p $M/v $M/s $T $S
  find /work/phone/vendor_dlkm -name '*.ko' -exec ln -s {} $M/v/ \;
  find /work/phone/system_dlkm -name '*.ko' -exec ln -s {} $M/s/ \;
  # symvers-refresh.sh looks for regular *.ko through the two dirs; hand it real files
  find $M -name '*.ko' -type l | while read -r l; do t=$(readlink "$l"); rm "$l"; ln "$t" "$l"; done
  bash "$HERE/tools/inbound/symvers-refresh.sh" $M $T
  # imports attributed to vmlinux; exports minus those; the S918 base only for names in neither
  awk -F'\t' -v OFS='\t' '{$3="vmlinux"; print}' $T/extra.symvers > $S/extra.symvers
  cp $T/extra-exports.symvers $S/
  cat $S/extra.symvers $S/extra-exports.symvers | awk -F'\t' 'NR==FNR{w[$2]=1; next} !($2 in w)' - \
    "$HERE/build/Module.symvers.base" > $S/Module.symvers.base
  rm -rf $M $T
fi
wc -l $S/*

step "kernel build dir (modules_prepare)"
[ -f /work/out23v/.prepared ] || { bash "$HERE/build/prep-vendor-tree-s911.sh" && touch /work/out23v/.prepared; }
df -h /work | tail -1
echo "ready: bash build/cloud/build.sh"
