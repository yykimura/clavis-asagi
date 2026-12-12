#!/usr/bin/env bash
# Turn on one analog channel of one ASAGI. The same detector keeps only this one on.
#
#   script/aout.sh BOARD CHANNEL
#   script/aout.sh off
#   script/aout.sh BOARD off
#
#   script/aout.sh E15TC-1-1 3
#   script/aout.sh off
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
printf '%s  %s\n' "$(date '+%Y/%m/%d %H:%M:%S')" "$0 $*" >>"${root}/script/set.log"
export PYTHONPATH="${root}/src${PYTHONPATH:+:${PYTHONPATH}}"
exec python -m clavis_asagi.cli aout "$@"
