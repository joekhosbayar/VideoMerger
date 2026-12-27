#!/bin/bash
# Double-click in Finder to launch the VideoMerger UI.
cd "$(dirname "$0")" || exit 1
if [ -x "env/bin/python" ]; then PY="env/bin/python"; else PY="python3"; fi
exec "$PY" app.py "$@"
