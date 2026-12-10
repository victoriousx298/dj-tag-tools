# DJ Tag Tools

Tidy up new tracks before they go into Rekordbox. Everything runs **on your own Mac**; nothing is uploaded anywhere except small look-ups to the free [MusicBrainz](https://musicbrainz.org) database (for years and genres).

- **Import**: pick a folder of new WAV / MP3 files. WAVs become 320 kbps MP3s, the Artist tag is tidied ("A/B" becomes "A, B"), files are renamed `ARTIST - TITLE.mp3`. The table shows each track's length (amber if under 1 minute or over 10 minutes), measures the audio quality automatically and has a built-in player. Years are filled on the BPM & Genres tab. You see a preview table first; nothing changes until you press *Apply*.
- **BPM & Genres**: pick a playlist from the **Music app / iTunes** (or the entire library, optionally only tracks added in the last 24 hours / 7 days / 30 days), a Rekordbox playlist, or upload a playlist TXT and copy Rekordbox's BPM, the year and MusicBrainz genres into the MP3 tags, with an optional artist/title cleanup.
- On **BPM & Genres** with a Music-app source you can also rate tracks with stars (written to Music straight away) and add a track to one of your Music playlists (**＋ Playlist**). The picker shows your playlist folders as a tree, lets you tick several playlists at once, and marks the ones the track is already in; the table shows those playlists as chips. Only normal playlists inside the folders *Club and *mobile DJ & Charts are offered (no smart playlists); change the `FOLDERS` list in `web/index.html` to use other folders. Reading the folder structure takes about 20 seconds the first time, then it is cached until you restart the tool.
- **Warnings**: if you have unsaved edits and click another tab, you can apply them, go back or drop them.
- **Genres**: read the comma-separated Genre field of your Music (iTunes) library on demand, see every single genre with its track count, and rename, merge or remove them. Changes are written to the Music library only after a preview and a confirmation; the old values are saved in `backups/` and **Undo last write** restores them.
- Every changed MP3 is **backed up first** (folder `backups/`, deleted automatically after 30 days). Your Rekordbox database is only ever read, never written.

## Install (first time, about 2 minutes)

1. You need **macOS** and **Python 3** (open *Terminal* and type `python3 --version`; if macOS offers to install developer tools, accept, then try again). Optional: [ffmpeg](https://ffmpeg.org) (`brew install ffmpeg`) for WAV to MP3 conversion and the audio-quality column.
2. Unzip the folder anywhere (e.g. your Documents).
3. Double-click **`Start DJ Tools.command`**.
   - macOS may say it can't verify the file: right-click it, choose *Open*, then *Open* again (only needed once).
   - The first start downloads the libraries it needs (about a minute). Later starts are instant.
4. Your browser opens the **Setup** page. Choose
   - your **music folder** (where new tracks land),
   - your **Rekordbox `master.db`** (usually found automatically; leave empty if you don't use Rekordbox),
   - optionally your **e-mail**, which MusicBrainz asks API users to include.

   Press *Save and start*. You can change these any time with the *Setup* link at the top right.

Close the Terminal window (or press Ctrl+C in it) to stop the tool. Start it again with the same double-click.

## Using it

1. **Import** (home page): the folder you chose is pre-filled. Click *Scan (preview only)*, check the table (you can edit any cell, and click a row for details and playback), press *Apply*.
2. **BPM & Genres**: choose a playlist, tick what you want (BPM, year, genre, cleanup), *Run (preview only)*, then *Write changes*.
3. Something wrong afterwards? Your original files are in `backups/`.


Windows/Linux: the tool is built and tested on macOS. The core should work elsewhere, but the "Browse…" buttons and the launcher script are Mac-only (type paths instead; start with `python3 webui.py`). Rekordbox's Windows file paths are untested.

## More

Technical details, command-line usage, matching rules, genre confidence and safety guarantees: [docs/DETAILS.md](docs/DETAILS.md). Run the tests with `.venv/bin/python -m unittest discover -s tests`.

## License

MIT, see [LICENSE](LICENSE).
