# music-library-tools

Tools for keeping a large, long-lived Apple Music library (macOS Music.app with locally stored
files) honest: finding files Music has lost track of, files on disk that no track points to,
duplicate audio, and recovering lost tracks from old backups.

The core idea is **three sources of truth kept in sync**:

1. **the disk**: the media files in the library folder
2. **a database**: an SQLite catalog of every file's path, size, mtime and an *audio-only* MD5
   (ffmpeg hashes the audio packets, so retagging or new artwork doesn't change it)
3. **Music.app**: every track's file location, read directly from Music's database file (`musicdb.py`); an XML you export yourself can be used as a cross-check

Each is snapshotted to a TSV sorted by path, and one merge pass classifies every path.

## Requirements

- macOS with Music.app, Python 3, and `ffmpeg` (`brew install ffmpeg`)
- Xcode command-line tools, only for `music_dump.swift`

## Configuration

Paths come from `mlt_config.py`: environment variables, or `~/.config/music-library-tools/config.json`:

```json
{
  "library": "~/Music/iTunes/iTunes Media",
  "data": "~/Music/Recovered",
  "reports": "~/Library/Mobile Documents/com~apple~CloudDocs/Recovered Music",
  "primary_mac": "My Mac"
}
```

`library` is Music's media folder. `data` holds the database and snapshots. `reports` receives
the dated reports. Run `./sync_check.py paths` to see what's in effect.

## Tests

```bash
python3 -m unittest discover tests
```

The `audio_hash` tests make short audio files, so they need `ffmpeg` and `ffprobe`.

## Everyday tools

| Script | What it does |
|---|---|
| `audio_hash.py lite <source> <folder>` | Quick update: hash new or changed files, drop vanished ones |
| `audio_hash.py audit <source> <folder> [--dry-run] [--verify N\|all]` | Full disk-vs-database audit: retries failures, detects moves by hash, optional re-verification |
| `audio_hash.py sql "<query>"` | Ad-hoc SQL against the catalog (`files` table, `dupes` view) |
| `sync_check.py library-check --export [--notify]` | The whole check: lite hash, export Music's XML, snapshot disk + db, 3-way merge, summary and notification |
| `sync_check.py library-check --xml Library.xml` | The same check with an XML you exported yourself |
| `sync_check.py not-in-icloud [HOST]` | Lists your files that iCloud doesn't carry to your other Macs (own music videos, ineligible or unmatched files) in `<reports>/Not in iCloud.txt`, relative to the media folder, and prints the `rsync` command that copies them from this one; run it on the other Mac in the top folder of its media library. `HOST` is this Mac's name as the other Mac reaches it, such as its Tailscale name |
| `dup_report.py` | Report of identical audio within the library; known, intended sets can be listed by MD5 in `~/.config/music-library-tools/dup-ignore.txt` |
| `prune_empty_dirs.py [ROOT] [--dry-run]` | Remove folders that are empty or contain only `.DS_Store` |
| `export_library.js` | Drives File > Library > Export Library… through Accessibility actions (no keystrokes) |
| `musicdb.py tracks\|summary\|playlists` | Reads Music's `Library.musicdb` directly (reverse-engineered; Music can be closed). Tracks not in the master library playlist are reported as ghost records |
| `musicdb.py missing` | Lists the tracks whose file isn't on this Mac: what Music marks missing, found without playing anything. Leaves out Apple Music, cleared Apple Music caches and iTunes LP bundles. Needs only `musicdb.py`, so it runs on any of your Macs |
| `musicdb.py voice-memos [out.tsv]` | Lists the voice memos in this Mac's library (genre Voice Memo, in a `Voice Memos` folder, or titled Memo, Memo 2…), and memo files in the media folder's `Voice Memos` folders that the library doesn't list, with lengths, iCloud status and whether the file is there. Needs only `musicdb.py` |
| `musicdb.py watch [PID ...]` | Tracks whether given persistent IDs stay in the library; logs to `<data>/snapshots/watch.log` and notifies on change (run hourly by a launchd agent) |
| `music_dump.swift` | Dumps the library through Apple's iTunesLibrary framework. Fast, but it reads a shared media library (TV and Books too) that can be stale, so the check uses the XML instead |

A full rebuild of the database is: move it to the Trash, then run `lite` again.

### Merge classes

| disk | db | Music | class |
|---|---|---|---|
| ✓ | ✓ | ✓ | `ok`, or `changed` if size/mtime differ from the db |
| ✓ | ✓ | | `orphan`: hashed, but no track points to it |
| ✓ | | ✓ | `unhashed` |
| ✓ | | | `orphan-unhashed` |
| | ✓ | ✓ | `missing` |
| | ✓ | | `stale-row` |
| | | ✓ | `missing`, or `cache-gone` for an Apple Music download whose cache file was deleted |

Some things are never reported, because they affect nothing and nothing can be done about them:
an Apple Music download whose cache file was cleared (`cache-gone`), an iTunes LP or Extras bundle
that is gone (`extra-gone`), and internet radio stations, which never have a file.

A file that more than one Music track points to is also reported, once per track, as
`shared-file`: at most one of those tracks plays its own audio.

A track that would be `ok` but whose length in Music differs from its file's length by more than
2 seconds is `wrong-length`. Music's length is read from its database; the file's is measured
with `ffprobe` when the file is hashed, and stored in the hash database. Either the file isn't the
track's audio, or Music has the wrong length for it.

An Apple Music track (iCloud status "subscription" or "no longer available") with the same artist
and title as one of your tracks with a file, ignoring case, punctuation and accents, and a length
within 3 seconds of it, is `apple-music-duplicate`: the same recording, so the Apple Music copy can
go. Titles that differ, such as "(Live)" or "(Single Version)", and lengths further apart are
usually a different take, edit or master, and aren't reported.

Paths are compared case-insensitively after Unicode NFC normalization. APFS is case-insensitive,
and Music keeps whatever case a path had when the track was added.

## Nightly check

`check_app/build_check_app.sh` builds `~/Applications/Music Library Check.app` and a launchd
agent that opens it at 3:00 AM. The app opens Music in the background if needed (then waits 15
minutes so it can sync and save its database), runs `library-check --notify`, which compares the library with the previous night. Whenever anything of yours is
wrong (a track `missing`, `cloud-only`, `removed-by-music`, sharing its file with another track (`shared-file`) or a different length
from its file (`wrong-length`), or an Apple Music copy of a recording you own (`apple-music-duplicate`), or a file gone along with its track), or Music is signed in to a different Apple Account than the night before, or the check fails,
a window stays on screen until you dismiss it (a notification could be silenced by Focus). It lists every
current problem, every night until it is fixed; what is new since the previous night comes first, marked NEW.
The window names the first 8 and counts the rest; the email names every one. Its Show Details opens the day's Sync Check report. When everything is in sync it is silent. Apple Music
items (Music's iCloud status "subscription" or "no longer available") are never counted as yours.
A track whose iCloud status is purchased, matched or uploaded always is, whatever its kind, unless
it is a booklet or iTunes LP. To get alerts by email too, set
`alert_email` to your Gmail address in config.json and store an app password (see `email_alert` in `sync_check.py`).
An account change is reported once, the first night it is seen, ahead of everything else; the account is the App Store/Music
one, read from Music's database, not the Mac's iCloud account. A track that Music starts hiding (it stays in the library
but Music no longer shows it) is reported once too, as `hidden by Music`. Music gives tracks new IDs when its database is restored or it
signs out and in; a problem, hidden track or track with no file that only has a new ID (same artist, album, title and kind) is not new. Each loss gets a folder in
`<data>/breakages/` with the manifest before, the manifest after, and the list of losses. Output is appended to
`<data>/snapshots/library-check.log`. Snapshot TSVs older than 14 days are deleted.

It needs no Accessibility or Automation permission, only access to Music's library folder, which
macOS asks for on the first manual run (`open -a "Music Library Check"`). The app runs the Python
scripts from this repository, so only changes to `check_app_main.js` need a rebuild, and a
rebuild means granting that access again. (`export_library.js` and `--export` remain for manual
use; the nightly run no longer exports.)

### A smart playlist for `cloud-only` tracks

To see in Music the tracks the check reports as `cloud-only` (yours, but only in iCloud), make a
smart playlist (File > New > Smart Playlist) that matches **all** of these rules, with Live
updating on:

| Field | Operator | Value |
|---|---|---|
| Location | is not | This Computer |
| Cloud Status | is not | Apple Music |
| Cloud Status | is not | No Longer Available |
| Kind | contains | audio file |

The last rule keeps out purchased booklets and iTunes LPs, entries with no kind, and internet radio
streams. The field and value names are as they appear in Music's own text, but the editor's menus
may word them slightly differently. To check the playlist, compare its count with the check's
`cloud-only` count.

## Copying files iCloud doesn't carry to your other Macs

iCloud doesn't carry some of your files to your other Macs: music videos you added yourself, and
files it wouldn't upload or never matched. Music on those Macs marks them missing. To copy them
from big-syd:

1. On big-syd, refresh the list in iCloud Drive:

   ```bash
   ./sync_check.py not-in-icloud big-syd
   ```

2. On the other Mac, in the top folder of its media library (the one that holds `Music`), copy them
   over Tailscale:

   ```bash
   /usr/bin/rsync --progress -av --files-from="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Recovered Music/Not in iCloud.txt" "big-syd:Music/iTunes/iTunes\ Media/" ./
   ```

   The backslash in `iTunes\ Media` is needed: rsync's remote side splits the path on spaces. Add
   `-n` after `-av` to see what would be copied without copying anything.

3. On the other Mac, list anything Music still has no file for:

   ```bash
   ./musicdb.py missing
   ```

## Backups

A backup script (kept outside this repo, e.g. `~/bin/backup_music.sh`) runs the library check, and only if everything is in sync copies the media
folder's `Music` folder to `/Volumes/Backup/Music/` with `/usr/bin/rsync -a`, using `sync_check.py manifest` for the list (no `--delete`, so the drive
accumulates everything ever written) and writes a timestamped known-good list next to it:
`/Volumes/Backup/Music manifests/Music-YYYY-MM-DD-HHMM.tsv` (path relative to `Music/`, size, mtime, audio MD5).
To restore the library as of a given backup, copy only the files listed in that backup's manifest.

## recovery/

One-off scripts from recovering a library that had lost files over many years and Mac migrations:
searching Time Machine and rsync backups (`recover_from_backup.py`), matching tracks to files
(`find_missing_tracks.py`), re-adding tracks to Music while restoring play counts, ratings and
playlists (`readd_tracks.js`), and the first orphan report (`orphan_report.py`, superseded by
`sync_check.py`). They work, but they're less general than the tools above.
