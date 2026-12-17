# DJ Tag Tools

Tidy up new tracks before they go into Rekordbox. Everything runs **on your own Mac**; nothing is uploaded anywhere except small look-ups to the free [MusicBrainz](https://musicbrainz.org) database (for years and genres).

- **Import**: pick a folder of new WAV / MP3 files. WAVs become 320 kbps MP3s, the Artist tag is tidied ("A/B" becomes "A, B"), files are renamed `ARTIST - TITLE.mp3`. The table shows each track's length (amber if under 1 minute or over 10 minutes), measures the audio quality automatically and has a built-in player. Years are filled on the Track Editor tab. You see a preview table first; nothing changes until you press *Apply*.
- **Track Editor**: pick a playlist from the **Music app / iTunes** (or the entire library; the playlist list shows each playlist's track count, saved in `.music_counts.json` so it appears at once next time and is refreshed in the background), a Rekordbox playlist, or upload a playlist TXT and copy Rekordbox's BPM, the year and MusicBrainz genres into the MP3 tags, with an optional artist/title cleanup.
- **Saved copies** (hidden `.music_*.json` files next to the tool, safe to delete): playlist names and counts, the folder tree, the genre index behind the suggestions, and which playlists each track is in. They only make things appear at once: each is read from Music again in the background, the page shows "Updating…" next to the table until it has swapped in the fresh version, and opening the **＋ Playlist** picker waits for the fresh folder tree and re-reads that track's playlists. The tracks themselves (order, ratings, genres, BPM) are never saved: they are read from Music every time you load a playlist.
- With a Music-app source only the **100 most recently added** tracks of the playlist are read and analysed; a button under the table loads 100 more (the rows you already edited stay untouched). Above the table, the order menu sorts by date added (default, newest first), track name, artist name or BPM; **Filter** limits to tracks added in the last 24 hours / 7 / 30 / 90 days and holds *Hide complete tracks*; the **quick tabs** (All, To do, Missing BPM, No genre, No playlist, No rating, each with its count) show only those tracks (these filters apply to the tracks loaded so far). After *Preview* the source and options shrink to one line; *Change* opens them again. Every column uses the same colours: grey = as it is now (a small ✓ means MusicBrainz or Rekordbox agrees), green ↓ = will be written on Write (old value struck through below, × keeps the old value), green ✓ = already saved in Music (ratings, playlists), blue dashed ? = suggestion (click to take it), amber/red ⚠ = check this track. Click a BPM or year to edit it in place (Enter or clicking elsewhere saves, Esc cancels). The dark bar at the bottom counts the changes; *Write* first shows the list of files and what changes in each. Ratings and playlist changes (written to Music at once) show a message with **Undo**. Press **?** for the keyboard shortcuts (⌘S reviews and writes). Your options, order and backup choice are remembered.
- On **Track Editor** with a Music-app source you can also rate tracks with stars (written to Music straight away) and add a track to one of your Music playlists (**＋ Playlist**). The picker shows your playlist folders as a tree, lets you tick several playlists at once (untick one to take the track out again), and marks the ones the track is already in; the table shows those playlists as chips, each with an × to remove the track from that playlist. Only normal playlists inside the folders *Club and *mobile DJ & Charts are offered (no smart playlists); change the `FOLDERS` list in `web/index.html` to use other folders. In the Genres column (when *Genres from MusicBrainz* is ticked) the **Wikipedia** button looks the song up on Wikipedia (only artist and title are sent, one lookup per click) and adds the genres from its infobox as suggestions (blue dashed ?). If the song has no page or no genre there, the artist's genres are offered instead (in italics, lower confidence). Click the ones you want, as with any genre card. The table can hide **complete tracks** (rating of at least 1 star, a BPM, at least 1 genre and at least 1 playlist) with a checkbox above it (the list is filtered when you tick the box, so a track you complete stays visible until you untick and tick again). When you change a track's genres in the Genres column, its suggested playlists are recalculated. Without the year lookup the Year column still shows the year in each file's tag. Under each row, dashed **suggested playlists** (click to add) are based on the track's genre tags: first the playlists that already hold the biggest share of your tracks with that genre (learned from your library, a few seconds the first time), then playlists or sub-folders whose name contains the genre. Suggestions only come from the same playlists the picker offers. The player sits in the dark bar at the bottom, next to *Write*. « » jump 16 beats at the track's BPM (4 with Shift; 30 / 5 s when there is no BPM). **Tap** (or T) measures the tempo as you tap along and, if it differs, offers *Use* to write it. **Auto** plays the next track when one ends (A). **Drops** (D) starts each track at its first loud part after the intro, plays 30 s and moves on. Keys 1–5 rate the playing track (0 clears), L opens its playlist picker, Shift+0–9 jumps to 0–90 %. Tracks you've listened to get a dot, and the volume is remembered. The player shows a **waveform** (click or drag to jump) once the track's peaks are ready, and the plain progress bar until then; the first 5 tracks are prepared in the background when a list is loaded, then the next 3 as you step down the list (a jump prepares only that track and the next one); and kept in memory only (nothing is written to disk, so closing the tool discards them). Reading the folder structure takes about 20 seconds the first time, then it is cached until you restart the tool.
- **Warnings**: if you have unsaved edits and click another tab, you can apply them, go back or drop them.
- **Genres Cleanup**: read the comma-separated Genre field of your Music (iTunes) library on demand, see every single genre with its track count, and rename, merge or remove them. Changes are written to the Music library only after a preview and a confirmation; the old values are saved in `backups/` and **Undo last write** restores them.
- On **Track Editor** a backup is only made when you tick **add backup** next to *Write changes* (off by default); the copies go to `backups/` and are deleted automatically after 30 days. The Import tab always backs up the MP3s it edits. Your Rekordbox database is only ever read, never written.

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
2. **Track Editor**: choose a playlist, switch on what you want (BPM, year, genres, cleanup), *Preview*, then *Write*.
3. Something wrong afterwards? If you ticked **add backup**, your original files are in `backups/`.


Windows/Linux: the tool is built and tested on macOS. The core should work elsewhere, but the "Browse…" buttons and the launcher script are Mac-only (type paths instead; start with `python3 webui.py`). Rekordbox's Windows file paths are untested.

## More

Technical details, command-line usage, matching rules, genre confidence and safety guarantees: [docs/DETAILS.md](docs/DETAILS.md). Run the tests with `.venv/bin/python -m unittest discover -s tests`.

## License

MIT, see [LICENSE](LICENSE).
