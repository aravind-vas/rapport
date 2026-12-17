#!/bin/zsh
# Start Rapport with its library in "AI projects/Rapport Library". Stop it with Ctrl-C.
# While it runs, finished transcripts are copied to "Voice Notes" on the T7 Shield SSD every minute,
# and once more when it stops (see export_to_ssd.py; what it did is in export.log).
cd "$(dirname "$0")" || exit 1

# One copy at a time: two would import the same files twice. The lock goes away with this process.
if zmodload zsh/system 2>/dev/null; then
  : >> .start.lock
  if ! zsystem flock -t 0 .start.lock 2>/dev/null; then
    echo "Rapport is already open (or starting) in another window: http://127.0.0.1:8765"
    exit 0
  fi
fi

export PATH="/opt/homebrew/bin:$HOME/.local/bin:$PATH"
export RAPPORT_LIBRARY="$(cd .. && pwd)/Rapport Library"
# No usage pings from the speaker library or the UI build tool.
export PYANNOTE_METRICS_ENABLED=0 NEXT_TELEMETRY_DISABLED=1

export_notes() { [ -x .venv/bin/python ] && .venv/bin/python export_to_ssd.py; }

( trap - INT TERM HUP EXIT; while sleep 60; do export_notes; done ) &
exporter=$!
finished=0

finish() {
  trap '' INT TERM HUP
  (( finished++ )) && return   # zsh also runs the EXIT trap after a signal; do this only once
  # Ctrl-C already reached Rapport. Give it 3 seconds, then ask again, then insist.
  for sig in INT TERM; do
    for i in {1..15}; do kill -0 $app 2>/dev/null || break 2; sleep 0.2; done
    kill -$sig $app 2>/dev/null
  done
  pkill -P $exporter 2>/dev/null   # its sleep, or an export in progress (safe: files are swapped in whole)
  kill $exporter 2>/dev/null
  export_notes
  echo "Rapport stopped."
  exit 0
}

# In the background plus "wait", so closing the Terminal window stops it as reliably as Ctrl-C.
./run.sh "$@" &
app=$!
trap finish INT TERM HUP EXIT
wait $app
