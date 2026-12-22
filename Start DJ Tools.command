#!/bin/bash
cd "$(dirname "$0")"
# get the newest version first (only a git copy on main; local edits and no internet leave it as it is)
if [ -z "$DJ_TOOLS_UPDATED" ] && [ -d .git ] && [ "$(git symbolic-ref --short -q HEAD)" = main ]; then
  GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=10 pull --ff-only -q origin main ||
    echo "Could not check for updates, starting the installed version."
  DJ_TOOLS_UPDATED=1 exec bash "./$(basename "$0")"   # start over: the pull may have changed this script
fi
PORT=8765
# stop an earlier DJ Tools server that is still listening on the default port
for pid in $(lsof -ti tcp:$PORT -sTCP:LISTEN 2>/dev/null); do
  if ps -p "$pid" -o command= | grep -q "webui.py"; then
    echo "Stopping the DJ Tools server already running on port $PORT (pid $pid)…"
    kill "$pid"; sleep 1
  else
    echo "Port $PORT is used by another program (pid $pid), not touching it."
  fi
done
# .venv/requirements.installed is a copy of requirements.txt as last installed: a change means new libraries
STAMP=.venv/requirements.installed
if [ ! -x .venv/bin/python ]; then
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Python 3 is required. Install it from https://www.python.org/downloads/ and double-click this file again."
    read -n 1 -s -r -p "Press any key to close."; exit 1
  fi
  echo "First start: installing the libraries (about a minute)…"
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt && cp requirements.txt "$STAMP" || {
    echo "Install failed (see above). Is the internet connection on?"; rm -rf .venv
    read -n 1 -s -r -p "Press any key to close."; exit 1; }
elif ! cmp -s requirements.txt "$STAMP"; then
  echo "Updating the libraries…"
  .venv/bin/pip install -q -r requirements.txt && cp requirements.txt "$STAMP" ||
    echo "Could not update the libraries (see above). Starting with the installed ones."
fi
exec .venv/bin/python webui.py
