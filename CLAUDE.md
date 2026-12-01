# DJ Tag Tools

See README.md for how the project works.

## Cloud sessions (claude.ai/code)

- `.claude/hooks/cloud-setup.sh` runs at session start in the cloud only (SessionStart hook in `.claude/settings.json`, `CLAUDE_CODE_REMOTE=true`) and creates `.venv` from `requirements.txt` (falls back to the core packages if the rekordbox libraries fail to build).
- This is a Mac tool that works on Victor's music files and rekordbox library. In the cloud: change code and run the tests (`.venv/bin/python -m unittest discover -s tests`) on the files in `samples/`; never expect a real library there.
- Nothing deploys. Push finished commits to `main` yourself; if the push is refused, push your own branch and tell the user.
