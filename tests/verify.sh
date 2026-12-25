#!/bin/bash
# Run this entry point from a trusted checkout, passing --root for another tree.
set -euo pipefail
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
unset WK_PYTHON3 WK_PYTHON3_CACHE SC_CONF_FILE WK_CONF_FILE
. "$ROOT/bin/wk-common.sh"
exec "$(wk_python3)" -I -B "$ROOT/bin/sc_verify.py" "$@"
