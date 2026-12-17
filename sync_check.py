#!/usr/bin/env python3
"""Compare three sources of truth for a music folder with one sorted merge.

  sync_check.py snapshot-disk  <folder>  [out.tsv]   walk the folder
  sync_check.py snapshot-db    <source>  [out.tsv]   export the audio-hash database rows for a source
  sync_check.py snapshot-music-xml <Library.xml> [out.tsv]   Music's exported library XML
  sync_check.py merge <folder> disk.tsv db.tsv [music.tsv]
  sync_check.py check <folder> <source> [music.tsv]  snapshot disk + db, then merge
  sync_check.py paths                                print the configured paths as JSON
  sync_check.py test-email                           send a test alert to the configured address
  sync_check.py library-check [--no-musicdb] [--export | --xml Library.xml] [--notify]
  sync_check.py manifest OUT.tsv   known-good file list of the media folder's Music folder (used by backup_music.sh)
        the whole check for the Music library: lite hash, Music's view (read from its database
        file directly by default, Music can be closed; --no-musicdb turns that off; --export drives File > Export Library; with both, the
        XML cross-checks the database), disk + db snapshots, merge, summary (+ notification), log in
        <data>/snapshots/library-check.log

Every snapshot is a TSV whose first column is the path (Unicode NFC), sorted by path
(UTF-8 byte order, which is also what music-dump produces). The merge walks the sorted
files together (heapq.merge), so each path is seen once with a presence mask:

  disk db music   class
   D    B   M     ok | changed (size/date differs from db -> needs hashing)
   D    B   -     orphan          (hashed, but no Music track points to it)
   D    -   M     unhashed        (track's file isn't in the database yet)
   D    -   -     orphan-unhashed
   -    B   M     missing         (Music and database both expect it; file is gone)
   -    B   -     stale-row       (database row for a file that is gone)
   -    -   M     missing         (Music points to a file that doesn't exist)
  A missing 'HLS media' item (an Apple Music download whose cache file is gone) is 'cache-gone'.
  Music paths outside <folder> are classed 'outside'; Music items with no file at all are
  'no-file'. Remote items: Apple Music catalog tracks stream and are only counted; any other remote
  item is reported: 'cloud-only' (your own upload or purchase whose local file is gone) or
  'apple-music-gone' (an Apple Music track no longer in the catalog, so it can't stream). Without music.tsv, the music
  column is ignored and only disk vs db is checked.

Writes "<date> Sync Check.tsv" (every non-ok path) to the reports folder and prints a summary.
Paths (library, data, reports) come from mlt_config.py.
"""
import os, sys, sqlite3, heapq, datetime, unicodedata, csv, subprocess, json
import mlt_config as C
from collections import Counter

EXTRA_KINDS = {'PDF document', 'iTunes LP', 'iTunes Extras'}   # non-audio library items
EXT = {'.m4a', '.mp3', '.m4p', '.m4v', '.mp4', '.wav', '.aif', '.aiff', '.aac', '.mov', '.caf', '.flac', '.m4b'}
DB = C.DB
HERE = os.path.dirname(os.path.abspath(__file__))
SNAPS = C.SNAPS
REPORTS = C.REPORTS
nfc = lambda s: unicodedata.normalize('NFC', s)
# APFS is case-insensitive and Music keeps whatever case a path had when the track was added,
# so paths are compared (and sorted) by a case-folded NFC key.
pkey = lambda s: nfc(s).casefold().encode('utf-8')
stamp = lambda: datetime.datetime.now().strftime('%Y%m%d-%H%M%S')

def write_sorted(rows, header, out):
    rows.sort(key=lambda r: pkey(r[0]))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w', encoding='utf-8') as f:
        f.write('\t'.join(header) + '\n')
        for r in rows: f.write('\t'.join(str(x) for x in r) + '\n')
    print(f'{len(rows)} rows -> {out}', file=sys.stderr)
    return out

def snapshot_disk(folder, out=None):
    folder = os.path.abspath(os.path.expanduser(folder))
    rows = []
    for dp, dns, fns in os.walk(folder):
        dns[:] = [d for d in dns if not d.startswith('.')]
        for f in fns:
            if f.startswith('.') or os.path.splitext(f)[1].lower() not in EXT: continue
            p = os.path.join(dp, f)
            try: st = os.stat(p)
            except OSError: continue
            rows.append((nfc(p), st.st_size, int(st.st_mtime)))
    return write_sorted(rows, ('path', 'size', 'mtime'), out or os.path.join(SNAPS, f'disk-{stamp()}.tsv'))

def snapshot_db(source, out=None):
    db = sqlite3.connect(DB)
    rows = [(nfc(p), s, int(m or 0), h or '', (e or '').replace('\t', ' '))
            for p, s, m, h, e in db.execute('select path, size, mtime, audio_md5, error from files where source=?', (source,))]
    return write_sorted(rows, ('path', 'size', 'mtime', 'audio_md5', 'error'), out or os.path.join(SNAPS, f'db-{source}-{stamp()}.tsv'))

def snapshot_music_xml(xml, out=None):
    """Music's File > Library > Export Library... XML -> the same TSV columns music-dump writes."""
    import plistlib, urllib.parse
    with open(os.path.expanduser(xml), 'rb') as f: pl = plistlib.load(f)
    clean = lambda v: ('' if v is None else str(v)).replace('\t', ' ').replace('\n', ' ').replace('\r', ' ')
    rows = []
    for t in pl.get('Tracks', {}).values():
        loc = t.get('Location', '')
        path = nfc(urllib.parse.unquote(urllib.parse.urlparse(loc).path)) if loc.startswith('file://') else ''
        ttype = t.get('Track Type', '')
        ltype = {'File': 'file', 'Remote': 'remote', 'URL': 'url'}.get(ttype, ttype.lower())
        mod = t.get('Date Modified'); mod = int(mod.timestamp()) if mod else ''
        rows.append((path, t.get('Size', ''), mod, t.get('Persistent ID', ''), ltype,
                     '1' if t.get('Apple Music') else '0', '1' if t.get('Protected') else '0',
                     '', clean(t.get('Kind')), clean(t.get('Artist')), clean(t.get('Album')), clean(t.get('Name'))))
    header = ('path', 'size', 'modified', 'pid', 'location_type', 'cloud', 'drm', 'media_kind', 'kind', 'artist', 'album', 'title')
    return write_sorted(rows, header, out or os.path.join(SNAPS, f'music-xml-{stamp()}.tsv'))

def snapshot_musicdb(out=None):
    """Music's library database read directly (musicdb.py): visible tracks only, same columns as the
    XML snapshot. Returns (tsv path, ghost count, database save time)."""
    import musicdb
    b, mtime = musicdb.decode()
    tracks, pls = musicdb.parse(b)
    allrows = list(musicdb.rows(tracks))
    rows = [r[:-1] for r in allrows if r[-1] == '1']
    ghosts = len(tracks) - len(rows)
    # Deleted ("ghost") records that still name a file: if that file is on disk, Music dropped it.
    GHOSTS.clear()
    for r in allrows:
        if r[-1] != '1' and r[0]: GHOSTS[pkey(r[0])] = dict(zip(musicdb.HEADER, r))
    path = write_sorted(rows, musicdb.HEADER[:-1], out or os.path.join(SNAPS, f'music-db-{stamp()}.tsv'))
    return path, ghosts, mtime

LAST_REPORT = []   # rows of the latest merge report: (class, path, present, pid, detail)
GHOSTS = {}   # path key -> deleted Music record, filled by snapshot_musicdb

def xml_pids(xml):
    import plistlib
    with open(os.path.expanduser(xml), 'rb') as f: pl = plistlib.load(f)
    return {t['Persistent ID']: t for t in pl.get('Tracks', {}).values()}

def read_tsv(path, tag):
    """Yield (key, tag, row) sorted by the case-folded path key; rows with no path come first.
    Snapshots are written in this order already; anything else (e.g. music-dump) is sorted here."""
    with open(path, encoding='utf-8', newline='') as f:
        r = csv.reader(f, delimiter='\t', quoting=csv.QUOTE_NONE)
        header = next(r)
        rows = [dict(zip(header, row)) for row in r if row]
    keyed = [(pkey(d['path']) if d['path'] else None, d) for d in rows]
    for k, d in keyed:
        if k is None: yield (None, tag, d)          # music items with no file
    for k, d in sorted(((k, d) for k, d in keyed if k is not None), key=lambda x: x[0]):
        yield (k, tag, d)

def merge(folder, disk_tsv, db_tsv, music_tsv=None):
    folder = os.path.abspath(os.path.expanduser(folder)); prefix = folder + '/'
    streams = [read_tsv(disk_tsv, 'disk'), read_tsv(db_tsv, 'db')]
    nofile = Counter(); nofile_rows = []
    def music_iter():
        for k, t, d in read_tsv(music_tsv, 'music'):
            if k is None:
                if d.get('location_type') == 'remote':
                    # Apple Music catalog items stream; anything else (your own uploads,
                    # purchases) should have a local file, so it counts as lost.
                    if d.get('cloud') == '1': kind = 'remote'
                    elif d.get('kind', '').startswith('Apple Music'): kind = 'apple-music-gone'   # pulled from the catalog
                    else: kind = 'cloud-only'
                else:
                    kind = 'no-file'
                nofile[kind] += 1
                if kind != 'remote': nofile_rows.append((kind, d))
                continue
            yield (k, t, d)
    if music_tsv: streams.append(music_iter())

    counts, report = Counter(), []
    cur_key, group = None, {}
    def flush(key, g):
        if key is None: return
        d, b, m = g.get('disk'), g.get('db'), g.get('music')
        path = (d or b or m)['path']
        if m and not pkey(path).startswith(pkey(prefix)):
            cls = 'outside' if d or os.path.exists(path) else 'missing'
            counts[cls] += 1; report.append((cls, path, 'music', m.get('pid', ''), describe(m))); return
        if music_tsv and m and not d and m.get('kind') in EXTRA_KINDS:
            # Booklets and LP/Extras bundles aren't audio, so the disk scan skips them; check the
            # path directly. A gone LP/Extras bundle is unplayable anyway and Music won't let you
            # delete its hidden entry, so it's 'extra-gone' (not a problem), not 'missing'.
            if os.path.exists(path): cls = 'ok'
            elif m.get('kind') == 'PDF document': cls = 'missing'
            else: cls = 'extra-gone'
        elif music_tsv:
            if d and b and m:   cls = 'ok' if same(d, b) else 'changed'
            elif d and pkey(path) in GHOSTS: cls = 'removed-by-music'   # file here, Music's record deleted
            elif d and b:       cls = 'orphan'
            elif d and m:       cls = 'unhashed'
            elif d:             cls = 'orphan-unhashed'
            elif b and m:       cls = 'missing'
            elif b:             cls = 'stale-row'
            elif m.get('kind') == 'HLS media' or path.rstrip('/').endswith('.movpkg'): cls = 'cache-gone'   # Apple Music download whose cache file is gone
            else:               cls = 'missing'
        else:
            if d and b:         cls = 'ok' if same(d, b) else 'changed'
            elif d:             cls = 'unhashed'
            else:               cls = 'stale-row'
        counts[cls] += 1
        if cls != 'ok':
            detail = ''
            if cls == 'changed': detail = f"size {b['size']}->{d['size']} mtime {b['mtime']}->{d['mtime']}"
            elif b and b.get('error'): detail = b['error']
            if cls == 'removed-by-music':
                g = GHOSTS[pkey(path)]; m = None
                report.append((cls, path, 'DB' if b else 'D', g.get('pid', ''), 'deleted record: ' + describe(g))); return
            report.append((cls, path, ''.join(x for x, v in (('D', d), ('B', b), ('M', m)) if v),
                           m.get('pid', '') if m else '', describe(m) if m else detail))
    for key, tag, row in heapq.merge(*streams, key=lambda x: x[0]):
        if key != cur_key:
            flush(cur_key, group); cur_key, group = key, {}
        group[tag] = row
    flush(cur_key, group)
    for kind, d in nofile_rows:
        counts[kind] += 1; report.append((kind, '', 'M', d.get('pid', ''), describe(d)))

    LAST_REPORT[:] = report
    out = os.path.join(REPORTS, f'{datetime.date.today().isoformat()} Sync Check.tsv')
    with open(out, 'w', encoding='utf-8') as f:
        f.write('class\tpath\tpresent\tpid\tdetail\n')
        for r in report: f.write('\t'.join(r) + '\n')
    inputs = f'disk={os.path.basename(disk_tsv)} db={os.path.basename(db_tsv)}' + \
             (f' music={os.path.basename(music_tsv)}' if music_tsv else ' (no music snapshot)')
    print(inputs)
    order = ['ok', 'removed-by-music', 'changed', 'unhashed', 'orphan', 'orphan-unhashed', 'missing', 'cloud-only', 'apple-music-gone', 'cache-gone', 'stale-row', 'outside', 'no-file', 'extra-gone']
    print('  ' + '  '.join(f'{k} {counts[k]}' for k in order if counts[k]))
    if nofile['remote']: print(f'  (plus {nofile["remote"]} Apple Music catalog items, which stream)')
    print(f'Report: {out}')
    return counts

LIBRARY = C.LIBRARY
EXPORT_XML = os.path.join(SNAPS, 'Library-export.xml')

def write_manifest(out, root=None):
    """Write the known-good file list for `root` (default: the Music folder inside the media folder) to `out`:
    one row per file, path relative to `root`, size, mtime, audio MD5 from the hash database."""
    root = root or os.path.join(LIBRARY, 'Music')
    nfc = lambda x: unicodedata.normalize('NFC', x)
    con = sqlite3.connect(DB)
    h = {nfc(p): m for p, m in con.execute("select path, audio_md5 from files where source='library'")}
    con.close()
    n = 0
    with open(out + '.tmp', 'w', encoding='utf-8') as f:
        f.write(f'# {root} at {datetime.datetime.now():%Y-%m-%d %H:%M:%S}\npath\tsize\tmtime\taudio_md5\n')
        for d, dirs, fs in os.walk(root):
            dirs[:] = sorted(x for x in dirs if not x.endswith('.movpkg'))   # Apple Music stream caches
            for x in sorted(fs):
                if x == '.DS_Store': continue
                q = os.path.join(d, x)
                try: st = os.stat(q)
                except OSError: continue
                f.write(f"{os.path.relpath(q, root)}\t{st.st_size}\t{int(st.st_mtime)}\t{h.get(nfc(q), '')}\n"); n += 1
    os.replace(out + '.tmp', out)
    return n

def email_alert(title, msg):
    """Send the alert from and to the configured Gmail address. The app password is in the login keychain:
         security add-generic-password -U -s music-library-tools -a YOU@gmail.com -T /usr/bin/security -w
    A failure is only logged, so it can't stop the check or the on-screen alert."""
    addr = C.ALERT_EMAIL
    if not addr: return
    try:
        r = subprocess.run(['/usr/bin/security', 'find-generic-password', '-s', 'music-library-tools', '-a', addr, '-w'],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0: print('email: not sent, no app password in the keychain', flush=True); return
        import smtplib, ssl, socket
        from email.message import EmailMessage
        m = EmailMessage(); m['From'] = m['To'] = addr; m['Subject'] = title
        m.set_content(f'{msg}\n\nSent by music-library-tools on {C.PRIMARY_MAC or socket.gethostname()}.')
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=30, context=ssl.create_default_context()) as g:
            g.login(addr, r.stdout.strip().replace(' ', '')); g.send_message(m)
        print('email: sent', flush=True)
    except Exception as e:
        print(f'email: not sent ({type(e).__name__})', flush=True)

def alert(title, msg, reveal=None):
    """A window that stays up until it is dismissed, so Focus can't hide it. Doesn't wait for the click."""
    q = lambda x: json.dumps(x, ensure_ascii=False)
    script = f'display alert {q(title)} message {q(msg)} as critical'
    if reveal:
        script = (f'set r to {script} buttons {{"Show Details", "OK"}} default button "OK"\n'
                  f'if button returned of r is "Show Details" then do shell script "/usr/bin/open -t " & quoted form of {q(reveal)}')
    subprocess.Popen(['/usr/bin/osascript', '-e', script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    email_alert(title, msg + (f'\n\nDetails: {reveal}' if reveal else ''))

# The nightly run compares the library with the previous nightly run. This catches what the three-way
# merge can't: a file deleted along with its track disappears from disk, database and Music alike.
STATE = os.path.join(SNAPS, 'last-state.json')
BREAKAGES = os.path.join(C.DATA, 'breakages')     # <date-time>/before.tsv, after.tsv, losses.tsv per loss; never cleaned up
ALERT_CLASSES = ('missing', 'removed-by-music', 'cloud-only')

def make_state(db_tsv, music_tsv, report):
    rd = lambda p: csv.DictReader(open(p, encoding='utf-8', newline=''), delimiter='\t', quoting=csv.QUOTE_NONE)
    return {'when': f'{datetime.datetime.now():%Y-%m-%d %H:%M}',
            'files': {r['path']: r['audio_md5'] for r in rd(db_tsv)},
            # Your own tracks only; Apple Music items (cloud = 1) come and go.
            'tracks': {r['pid']: [r['path'], describe(r)] for r in rd(music_tsv) if r['cloud'] == '0'},
            'problems': [[r[0], r[1], r[3], r[4]] for r in report if r[0] in ALERT_CLASSES]}

def find_losses(old, new):
    """[(what, path, detail)] for everything in `old` that is gone or newly broken in `new`."""
    key = lambda p: pkey(p).decode('utf-8')
    losses = []
    files = {key(p) for p in new['files']}; hashes = {h for h in new['files'].values() if h}
    for p, h in old['files'].items():
        if key(p) not in files:
            # Same audio elsewhere in the library: moved, renamed, or one copy of a duplicate.
            if h and h in hashes: continue
            losses.append(('file gone', p, ''))
    track_paths = {key(p) for p, _ in new['tracks'].values() if p}
    for pid, (p, d) in old['tracks'].items():
        # A re-added track has a new ID but the same file.
        if pid not in new['tracks'] and not (p and key(p) in track_paths): losses.append(('track gone from Music', p, d))
    known = {(c, pid or key(p)) for c, p, pid, _ in old['problems']}
    for c, p, pid, d in new['problems']:
        if (c, pid or key(p)) not in known: losses.append(('new problem: ' + c, p, d))
    return losses

def write_state_manifest(state, out):
    """One row per file or track: path, audio MD5, Music's persistent ID, description."""
    key = lambda p: pkey(p).decode('utf-8')
    by_path = {key(p): (pid, d) for pid, (p, d) in state['tracks'].items() if p}
    rows = [(p, h, *by_path.pop(key(p), ('', ''))) for p, h in state['files'].items()]
    rows += [(p, '', pid, d) for pid, (p, d) in state['tracks'].items() if not p or key(p) in by_path]
    with open(out, 'w', encoding='utf-8') as f:
        f.write(f"# library at {state['when']}\npath\taudio_md5\tpid\ttrack\n")
        for r in sorted(rows, key=lambda r: pkey(r[0])): f.write('\t'.join(r) + '\n')

def report_losses(new):
    """Compare with the previous nightly run, log and show any losses, then make this run the baseline."""
    try:
        with open(STATE, encoding='utf-8') as f: old = json.load(f)
    except FileNotFoundError: old = None
    losses = find_losses(old, new) if old else []
    if losses:
        folder = os.path.join(BREAKAGES, f'{datetime.datetime.now():%Y-%m-%d-%H%M%S}'); os.makedirs(folder)
        write_state_manifest(old, os.path.join(folder, 'before.tsv'))
        write_state_manifest(new, os.path.join(folder, 'after.tsv'))
        details = os.path.join(folder, 'losses.tsv')
        with open(details, 'w', encoding='utf-8') as f:
            f.write(f"# between {old['when']} and {new['when']}\nwhat\tpath\tdetail\n" + ''.join('\t'.join(l) + '\n' for l in losses))
        items = list(dict.fromkeys(os.path.basename(p) or d for _, p, d in losses))
        more = f'\n…and {len(items) - 8} more' if len(items) > 8 else ''
        kinds = ', '.join(f'{k}: {n}' for k, n in Counter(l[0] for l in losses).items())
        alert(f'Music library: {len(items)} item(s) disappeared', f"Since {old['when']}. {kinds}\n\n" + '\n'.join(items[:8]) + more, details)
    with open(STATE + '.tmp', 'w', encoding='utf-8') as f: json.dump(new, f, ensure_ascii=False)
    os.replace(STATE + '.tmp', STATE)
    return losses

def library_check(xml=None, export=False, do_notify=False, use_musicdb=False):
    """One command: hash new/changed files, get Music's view, snapshot disk + db, merge.
    Music's view comes from its database file (use_musicdb; Music can be closed) and/or the XML
    export (--export drives Music's menu; --xml uses a file). With both, the database drives the
    merge and the XML is used as a cross-check of which tracks are in the library."""
    log = []
    def say(m): print(m, flush=True); log.append(m)
    t0 = datetime.datetime.now()
    r = subprocess.run([os.path.join(HERE, 'audio_hash.py'), 'lite', 'library', LIBRARY], capture_output=True, text=True)
    say('lite: ' + (r.stdout.strip().splitlines() or ['(no output)'])[-1])
    notes = []
    if export:
        r = subprocess.run(['osascript', '-l', 'JavaScript', os.path.join(HERE, 'export_library.js'), EXPORT_XML],
                           capture_output=True, text=True)
        if r.stdout.strip().startswith('FALLBACK'): say(r.stdout.strip())
        if r.returncode != 0:
            msg = 'Music export failed: ' + (r.stderr.strip() or r.stdout.strip())[:200]
            say(msg)
            if not use_musicdb:
                if do_notify: alert('Music library check FAILED', msg)
                sys.exit(1)
            notes.append('XML export failed')
        else:
            xml = EXPORT_XML
    xml_age = None
    if xml:
        xml_age = (t0.timestamp() - os.path.getmtime(os.path.expanduser(xml))) / 60
        say(f'Music XML: {xml} ({xml_age:.0f} min old)')
    if use_musicdb:
        try:
            mtsv, ghosts, saved = snapshot_musicdb()
        except Exception as e:
            msg = f'Reading Library.musicdb failed ({e}); the format may have changed'
            say(msg); notes.append('musicdb unreadable')
            if do_notify: alert('Music library check could not read Music', msg[:300] + '\n\nThis does not mean that tracks are missing. Nothing was compared.')
            mtsv = None
        if mtsv:
            say(f'Music database: saved {datetime.datetime.fromtimestamp(saved):%Y-%m-%d %H:%M}, {ghosts} ghost records')
            dbtsv = snapshot_db('library')
            counts = merge(LIBRARY, snapshot_disk(LIBRARY), dbtsv, mtsv)
            if xml and xml_age is not None and xml_age <= 60:
                # Cross-check: same tracks in the library according to both sources?
                import csv
                dbp = {r['pid'] for r in csv.DictReader(open(mtsv, encoding='utf-8'), delimiter='\t', quoting=csv.QUOTE_NONE)
                       if r['kind'] not in ('PDF document', 'iTunes LP')}
                xp = {p for p, t in xml_pids(xml).items() if t.get('Kind') not in ('PDF document', 'iTunes LP')}
                only_db, only_xml = dbp - xp, xp - dbp
                say(f'cross-check vs XML: {len(only_db)} only in database, {len(only_xml)} only in XML')
                if only_db or only_xml: notes.append(f'database/XML disagree on {len(only_db) + len(only_xml)} tracks')
        elif xml:
            counts = merge(LIBRARY, snapshot_disk(LIBRARY), snapshot_db('library'), snapshot_music_xml(xml))
        else:
            sys.exit(1)
    else:
        if not xml: sys.exit('library-check needs --musicdb, --xml PATH or --export')
        counts = merge(LIBRARY, snapshot_disk(LIBRARY), snapshot_db('library'), snapshot_music_xml(xml))
        if xml_age > 60: notes.append(f'Music export failed; used the library XML from {xml_age/60:.0f} h ago')
    if do_notify and use_musicdb and mtsv:
        losses = report_losses(make_state(dbtsv, mtsv, LAST_REPORT))
        say(f'Compared with the previous night: {len(losses)} loss(es)')
    problems = {k: v for k, v in counts.items() if k not in ('ok', 'cache-gone', 'no-file', 'extra-gone')}
    summary = ', '.join(f'{k} {v}' for k, v in sorted(problems.items())) or 'all in sync'
    if notes: summary = '; '.join(notes) + '. ' + summary
    say(f'Result: {summary} (ok {counts["ok"]}, Apple Music cache gone {counts["cache-gone"]})')
    removed = cleanup()
    if removed: say(f'cleanup: removed {removed} snapshot/report files older than {KEEP_DAYS} days')
    with open(os.path.join(SNAPS, 'library-check.log'), 'a') as f:
        f.write(f'--- {t0:%Y-%m-%d %H:%M:%S}\n' + '\n'.join(log) + '\n')
    return problems

KEEP_DAYS = 14
def cleanup(days=KEEP_DAYS):
    """Delete snapshot TSVs and dated Sync Check reports older than `days` days."""
    import glob, time
    cutoff = time.time() - days * 86400
    pats = [os.path.join(SNAPS, x) for x in ('disk-*.tsv', 'db-*.tsv', 'music-xml-*.tsv', 'music-db-*.tsv', 'music-*.tsv')] + \
           [os.path.join(REPORTS, '????-??-?? Sync Check.tsv')]
    n = 0
    for pat in pats:
        for f in glob.glob(pat):
            try:
                if os.path.getmtime(f) < cutoff: os.remove(f); n += 1
            except OSError: pass
    return n

def same(d, b):
    return d['size'] == b['size'] and abs(int(d['mtime']) - int(b['mtime'])) <= 1

def describe(m):
    return ' — '.join(x for x in (m.get('artist', ''), m.get('album', ''), m.get('title', '')) if x) + \
           (f" [{m['kind']}]" if m.get('kind') else '')

if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] == 'snapshot-disk': snapshot_disk(a[1], a[2] if len(a) > 2 else None)
    elif len(a) >= 2 and a[0] == 'manifest': print(write_manifest(a[1]), 'files ->', a[1])
    elif len(a) >= 2 and a[0] == 'snapshot-music-xml': snapshot_music_xml(a[1], a[2] if len(a) > 2 else None)
    elif len(a) >= 2 and a[0] == 'snapshot-db': snapshot_db(a[1], a[2] if len(a) > 2 else None)
    elif len(a) in (4, 5) and a[0] == 'merge': merge(a[1], a[2], a[3], a[4] if len(a) > 4 else None)
    elif a and a[0] == 'paths':
        print(json.dumps({'repo': C.REPO, 'library': C.LIBRARY, 'data': C.DATA, 'reports': C.REPORTS, 'snaps': C.SNAPS, 'db': C.DB}))
    elif a and a[0] == 'test-email': email_alert('Music library: test email', 'This is a test. Nothing is wrong.')
    elif a and a[0] == 'library-check':
        xml = a[a.index('--xml') + 1] if '--xml' in a else None
        try: library_check(xml, export='--export' in a, do_notify='--notify' in a, use_musicdb='--no-musicdb' not in a)
        except Exception as e:
            if '--notify' in a: alert('Music library check FAILED', f'{type(e).__name__}: {e}'[:300])
            raise
    elif len(a) in (3, 4) and a[0] == 'check':
        merge(a[1], snapshot_disk(a[1]), snapshot_db(a[2]), a[3] if len(a) > 3 else None)
    else: sys.exit(__doc__)
