#!/usr/bin/env bash
# Register boards and send channel, group, and test-pulse settings.
#
#   script/set.sh register SELECTOR
#   script/set.sh replace SELECTOR
#   script/set.sh init SELECTOR CSA_R CSA_C PZC_R PZC_C SHP_R SHP_C THRESHOLD AOUT
#   script/set.sh set SELECTOR [CHANNEL] KEY=VALUE ...
#   script/set.sh pulse SELECTOR
# Analog output is script/aout.sh BOARD CHANNEL.
# Typed commands go to script/set.log. Remembered value changes go to log/<name>.log.
#
# SELECTOR is all, an IP octet, a detector (CDC), DETECTOR-LAYER (CDC-1), or a board id.
# CHANNEL 1..16 writes that channel. Omit it to write every channel.
# testpulse_period_ms, testpulse_count, and tp_gen are board settings.
#
#   script/set.sh set CDC-1 thr=-0.015
#   script/aout.sh E15TC-1-1 3
#   script/set.sh set CDC-1-0 testpulse_period_ms=100 testpulse_count=10
#   script/set.sh pulse 200
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
printf '%s  %s\n' "$(date '+%Y/%m/%d %H:%M:%S')" "$0 $*" >>"${root}/script/set.log"
export PYTHONPATH="${root}/src${PYTHONPATH:+:${PYTHONPATH}}"
exec python -m clavis_asagi.cli "$@"
