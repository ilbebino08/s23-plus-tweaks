#!/bin/bash
# Build qca6490-inbound.ko + wonder.ko in the environment made by build/cloud/setup.sh and compare them with
# the shipped pair (tools/inbound/kocheck.py). Output in /work/out. Logs: /work/out/{driver,wonder}.log
#   B=<tree>   source tree to (re)use; default /work/b24n, seeded from the S24 source when absent.
#              Patches are idempotent but not reversible: use a fresh B after changing one.
#   JOBS=4     lower it if memory runs out        WONDER=0  driver only
set -uo pipefail
HERE=$(cd "$(dirname "$0")/../.." && pwd); cd "$HERE"
export JOBS=${JOBS:-4}
df -h /work | tail -1
LOG=driver.log KO=/out/qca6490-inbound.ko bash build/build-qca6490-s24-nobe.sh || exit 1
if [ "${WONDER:-1}" = 1 ]; then
  LOG=wonder.log KO=/out/wonder.ko QSYM=/out/qca6490-inbound.Module.symvers \
    bash build/build-wonder-s24.sh || exit 1
fi
rc=0
python3 -I tools/kocompat.py /work/phone/vendor_dlkm /out/qca6490-inbound.ko || rc=1
python3 -I tools/inbound/kocheck.py /work/phone/shipped-ko/qca6490-inbound.ko /out/qca6490-inbound.ko || rc=1
[ "${WONDER:-1}" = 1 ] && { python3 -I tools/inbound/kocheck.py /work/phone/shipped-ko/wonder.ko /out/wonder.ko || rc=1; }
sha256sum /out/*.ko
exit $rc
