#!/bin/bash
# Prepares a Claude Code cloud session (claude.ai/code) for DJ Tag Tools.
# Started by the SessionStart hook in .claude/settings.json; local sessions skip it. Safe to run again.
set -euo pipefail
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0
cd "$CLAUDE_PROJECT_DIR"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt || .venv/bin/pip install -q mutagen certifi send2trash
fi
echo "cloud setup done"
