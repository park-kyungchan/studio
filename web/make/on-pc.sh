#!/bin/bash
# on-pc.sh test [files]                        : the checks without a browser (node --test web/test), on the check PC
# on-pc.sh <script.mjs> <dir for its pictures> : a browser script against the page and the invented (or, web/walk/real.mjs, the real) service, on the check PC, never on the server.
# It takes a place on the PC by itself (one start, one browser). The script stands in web/walk/, finds the page through walk/browser-help.mjs and writes to out/.
set -uo pipefail
START=${PC_START:-/root/workspace/work/ws-opus56-brain/pc-places/start}
if [[ -z "${PC_PLACE:-}" ]]; then
  if [[ "$1" == test ]]; then exec env PC_PLACE=1 "$START" --wait 1200 any bash "$(realpath "$0")" "$@"; fi
  exec env PC_PLACE=1 "$START" --wait 1200 any bash "$(realpath "$0")" "$(realpath "$1")" "$(realpath -m "$2")"
fi
KIT=${KIT:-/root/workspace/work/edu-lesson-marble/interview/kit}; H=${KIT_PC:-apcheck@ap-checks}; D=work/look-kit; run=studio-$$-$RANDOM; REPO=$(cd "$(dirname "$0")/../.." && pwd)
trap 'tailscale ssh "$H" "rm -rf $D/$run"' EXIT
tar czf - --exclude=__pycache__ -C "$KIT" browser.mjs gentle.sh fonts/proof -C "$REPO" web studio db tests/pg.py tests/pg17.tar.xz tests/load_academy.py | tailscale ssh "$H" "mkdir -p $D/$run/out && tar xzf - -C $D/$run" || exit 3
if [[ "$1" == test ]]; then shift; files=${*:-web/test/*.test.mjs}; tailscale ssh "$H" "cd $D/$run && PYTHONDONTWRITEBYTECODE=1 timeout ${LIMIT:-600} ../bin/node --test $files"; exit $?; fi
mkdir -p "$2"
tailscale ssh "$H" "cd $D/$run && ARGS='${ARGS:-}' LANES='${LANES:-}' PYTHONDONTWRITEBYTECODE=1 KIT_MODULES=\$HOME/$D/node_modules/ KIT_BROWSERS=\$HOME/$D/pw LD_LIBRARY_PATH=\$HOME/$D/lib timeout ${LIMIT:-900} bash ./gentle.sh ../bin/node web/walk/$(basename "$1")"; code=$?
tailscale ssh "$H" "cd $D/$run && tar cf - -C out ." | tar xf - --no-same-owner -C "$2"
exit $code
