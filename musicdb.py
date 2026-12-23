#!/usr/bin/env python3
"""Read Music.app's library database (Library.musicdb) directly — no Music.app, no scripting.

  musicdb.py tracks [out.tsv]       one row per track (same columns as music-dump, plus 'visible')
  musicdb.py summary                counts: tracks, visible, ghosts, playlists
  musicdb.py playlists              playlist names and sizes
  musicdb.py voice-memos [out.tsv]  the voice memos in this Mac's library, and memo files in its
                                    media folder's 'Voice Memos' folders that the library doesn't list,
                                    with their lengths
  musicdb.py missing                tracks whose file isn't on this Mac (what Music marks missing,
                                    found without playing anything); Apple Music, cleared Apple
                                    Music caches and iTunes LP bundles are left out
  musicdb.py watch [PID ...]         record whether these tracks are in the library (adds PIDs to the
                                    watch list); with no PIDs, check the list. Logs to
                                    <data>/snapshots/watch.log and notifies when one turns into a ghost.

The format is undocumented and reverse-engineered, so a macOS update may break it; when it does,
this fails loudly (which is itself a warning that Music changed under you).

File layout (as of Music 1.7, macOS 27):
  'hfma' header: magic, header length (u32 @4), file length (u32 @8), version string (@16),
  max encrypted length (u32 @0x54). The payload after the header is AES-128-ECB encrypted up to
  that length (rounded down to 16 bytes), and the whole payload is zlib-compressed.
Decoded content is a tree of tagged records: 4-byte tag, u32 header length, u32 total length.
  'hfma' (inside the first 'hsma'): the Apple Account Music is signed in to (its numeric ID, u64 LE @92).
  'itma' track: persistent ID (u64 LE @16), iCloud status (u8 @58, the same numbering as Music's
      'cloud status': 0 unknown, 1 purchased, 2 matched, 3 uploaded, 4 ineligible, 5 removed,
      6 error, 7 duplicate, 8 subscription, 9 no longer available), hidden flag (u8 @34: 1 for a
      track that is in the library but that Music doesn't show), followed by 'boma' fields
  'boma' field: u32 total length @8, u32 subtype @12; strings have byte length @24 and data @36
      0x02 title  0x03 album  0x04 artist  0x05 genre  0x06 kind  0x0b location (UTF-8 URL)
      0x0c album artist  (other strings are UTF-16LE)
      0x01 (384 bytes): the track's length in ms (u32 @176), the same as Music's 'duration'.
      Matched and purchased tracks have a second 0x01 whose length is the catalog version's.
  'lpma' playlist: 'boma' 0xc8 name (UTF-16LE), 'boma' 0xda items, each an 'IPfa' with the
      track's persistent ID at +16. The first playlist ('####!####') is the master library.
      Music 1.7.3 (macOS 27.3) stores the master playlist's items as 'boma' 0xce / 'ipfa' instead,
      with the persistent ID at +20.
Tracks that are not in the master playlist are 'ghosts': records Music keeps (for example,
deleted tracks it hasn't finished syncing with iCloud) but never shows.
"""
import os, sys, struct, subprocess, zlib, shutil, tempfile, urllib.parse, unicodedata, datetime

KEY = b'BHUILuilfghuila3'   # same scheme as the old iTunes .itl files
STRINGS = {0x02: 'title', 0x03: 'album', 0x04: 'artist', 0x05: 'genre', 0x06: 'kind', 0x0c: 'album_artist'}
OPENSSL = next((p for p in ('/opt/homebrew/bin/openssl', '/usr/local/bin/openssl', '/usr/bin/openssl') if os.path.exists(p)), 'openssl')

def default_path():
    for p in ('~/Music/Music/Music Library.musiclibrary', '~/Music/iTunes/iTunes Library.musiclibrary'):
        p = os.path.expanduser(p)
        if os.path.exists(os.path.join(p, 'Library.musicdb')): return os.path.join(p, 'Library.musicdb')
    sys.exit('Library.musicdb not found')

def decode(path=None):
    """Return (decoded bytes, file mtime). Copies the file first so a concurrent save can't tear it."""
    path = path or default_path()
    with tempfile.TemporaryDirectory() as td:
        for attempt in range(3):
            tmp = os.path.join(td, 'Library.musicdb'); shutil.copy2(path, tmp)
            d = open(tmp, 'rb').read()
            if d[:4] != b'hfma': raise ValueError('not a musicdb file (no hfma header)')
            hl, flen = struct.unpack_from('<II', d, 4)
            if flen == len(d): break
        else:
            raise ValueError('file length in header does not match file size (being written?)')
    crypt = struct.unpack_from('<I', d, 0x54)[0]
    pay = d[hl:]
    n = min(len(pay), crypt); n -= n % 16
    r = subprocess.run([OPENSSL, 'enc', '-d', '-aes-128-ecb', '-K', KEY.hex(), '-nopad'],
                       input=pay[:n], capture_output=True)
    if r.returncode != 0: raise RuntimeError('openssl failed: ' + r.stderr.decode()[:200])
    return zlib.decompress(r.stdout + pay[n:]), os.path.getmtime(path)

def account(b):
    """The numeric ID of the Apple Account Music is signed in to, as a string ('0' if there is none), or
    None if the header isn't laid out as expected. This is the App Store/Music account, not iCloud's."""
    if b[:4] != b'hsma' or len(b) < 8: return None
    i = struct.unpack_from('<I', b, 4)[0]
    if b[i:i+4] != b'hfma' or len(b) < i + 100: return None
    return str(struct.unpack_from('<Q', b, i + 92)[0])

def _fields(b, start, end):
    j = start
    while j < end and b[j:j+4] == b'boma':
        t, st = struct.unpack_from('<II', b, j + 8)
        if t < 20: break
        yield j, t, st
        j += t

def parse(b):
    """Return (tracks: {pid: dict}, playlists: [(name, [pids])])."""
    tracks = {}
    i = b.find(b'ltma')
    if i < 0: raise ValueError("no 'ltma' track list")
    while True:
        i = b.find(b'itma', i)
        if i < 0: break
        hl, tl = struct.unpack_from('<II', b, i + 4)
        if tl < hl or i + tl > len(b): i += 4; continue
        pid = '%016X' % struct.unpack_from('<Q', b, i + 16)[0]
        t = {'pid': pid, 'cloud_status': b[i + 58], 'hidden': b[i + 34] == 1}
        for j, ln_, st in _fields(b, i + hl, i + tl):
            if st == 0x0b:
                ln = struct.unpack_from('<I', b, j + 24)[0]; t['url'] = b[j+36:j+36+ln].decode('utf-8', 'replace')
            elif st in STRINGS:
                ln = struct.unpack_from('<I', b, j + 24)[0]; t[STRINGS[st]] = b[j+36:j+36+ln].decode('utf-16-le', 'replace')
            elif st == 0x01 and ln_ >= 180 and 'duration_ms' not in t:
                t['duration_ms'] = struct.unpack_from('<I', b, j + 176)[0]
        tracks[pid] = t
        i += tl
    pls = []
    i = 0
    while True:
        i = b.find(b'lpma', i)
        if i < 0: break
        hl, tl = struct.unpack_from('<II', b, i + 4)
        if tl < hl or i + tl > len(b): i += 4; continue
        name, items = None, []
        for j, ln_, st in _fields(b, i + hl, i + tl):
            if st == 0xc8:
                ln = struct.unpack_from('<I', b, j + 24)[0]; name = b[j+36:j+36+ln].decode('utf-16-le', 'replace')
            elif st == 0xda and b[j+20:j+24] == b'IPfa':
                items.append('%016X' % struct.unpack_from('<Q', b, j + 36)[0])
            elif st == 0xce and b[j+20:j+24] == b'ipfa':   # master playlist since Music 1.7.3
                items.append('%016X' % struct.unpack_from('<Q', b, j + 40)[0])
        pls.append((name, items))
        i += tl
    if not tracks or not pls: raise ValueError('no tracks or playlists found — format changed?')
    master = set(pls[0][1])
    if not master & tracks.keys():
        raise ValueError(f'{len(tracks)} track records but none in the master playlist — format changed?')
    for pid, t in tracks.items():
        t['visible'] = pid in master
        u = t.get('url', '')
        t['path'] = unicodedata.normalize('NFC', urllib.parse.unquote(urllib.parse.urlparse(u).path)) if u.startswith('file://') else ''
    return tracks, pls

import re
LOCAL_KIND = re.compile(r'^(AAC audio|MPEG audio|MPEG-4 audio|Purchased AAC|Matched AAC|Protected AAC|Apple Lossless|WAV|AIFF)')
# iCloud statuses of Apple Music items. A pulled one can carry a plain 'AAC audio file' kind,
# so the status, not the kind, says it was never your file.
SUBSCRIPTION, NO_LONGER_AVAILABLE = 8, 9
APPLE_MUSIC_STATUS = (SUBSCRIPTION, NO_LONGER_AVAILABLE)
# Purchased, matched or uploaded: yours, whatever the kind says. Purchased extras (booklets,
# iTunes LPs, which have no kind) aren't music, so they don't count.
OWN_STATUS = (1, 2, 3)
NOT_MUSIC = ('', 'PDF document', 'iTunes LP')

def is_yours(kind, status):
    if status in APPLE_MUSIC_STATUS: return False
    return bool(LOCAL_KIND.match(kind)) or (status in OWN_STATUS and kind not in NOT_MUSIC)

BUNDLE_KINDS = ('iTunes LP', 'iTunes Extras')
def clean(v): return (v or '').replace('\t', ' ').replace('\n', ' ').replace('\r', ' ')

UNTITLED_MEMO = re.compile(r'Memo( \d+)?$')

def voice_memos(tracks):
    """Voice memos in the library, sorted by path then title: genre Voice Memo, a file in a
    'Voice Memos' folder, or a title like 'Memo' or 'Memo 2' (Music's name for an untitled one)."""
    return sorted((t for t in tracks.values() if t['visible'] and (
                       t.get('genre') == 'Voice Memo' or '/Voice Memos/' in t['path']
                       or UNTITLED_MEMO.fullmatch(t.get('title', '')))),
                  key=lambda t: (t['path'], t.get('title', '')))

def file_length(path):
    """Seconds, from macOS's afinfo, or None."""
    r = subprocess.run(['/usr/bin/afinfo', path], capture_output=True, text=True)
    m = re.search(r'estimated duration: ([\d.]+) sec', r.stdout)
    return float(m.group(1)) if m else None

def write_voice_memos(tracks, out):
    memos = voice_memos(tracks)
    inlib = {t['path'] for t in tracks.values() if t['path']}
    paths = [t['path'] for t in tracks.values() if t['visible'] and t['path']]
    root = os.path.commonpath(paths) if paths else ''
    if root.count('/') < 3: root = os.path.expanduser('~/Music')
    extra = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.endswith(('.movpkg', '.itlp'))]
        if os.path.basename(d) == 'Voice Memos':
            for f in files:
                p = unicodedata.normalize('NFC', os.path.join(d, f))
                if not f.startswith('.') and p not in inlib: extra.append(p)
    out.write('where\tpid\ticloud_status\ttitle\tlength\tfile\tsize\tpath\n')
    for t in memos:
        there = bool(t['path']) and os.path.exists(t['path'])
        length = t['duration_ms'] / 1000 if t.get('duration_ms') else (file_length(t['path']) if there else None)
        out.write('\t'.join(['library', t['pid'], str(t.get('cloud_status', '')), clean(t.get('title')),
                              f'{length:.3f}' if length else '', 'yes' if there else ('missing' if t['path'] else 'none'),
                              str(os.path.getsize(t['path'])) if there else '', t['path']]) + '\n')
    for p in sorted(extra):
        length = file_length(p)
        out.write('\t'.join(['disk only', '', '', os.path.splitext(os.path.basename(p))[0],
                              f'{length:.3f}' if length else '', 'yes', str(os.path.getsize(p)), p]) + '\n')
    return len(memos), len(extra)

def missing_files(tracks, exists=os.path.exists):
    """Tracks in the library with a file location and no file there, sorted by path."""
    return sorted((t for t in tracks.values()
                   if t['visible'] and t['path'] and t.get('cloud_status') not in APPLE_MUSIC_STATUS
                   and t.get('kind') not in BUNDLE_KINDS and t.get('kind') != 'HLS media'
                   and not t['path'].rstrip('/').endswith('.movpkg') and not exists(t['path'])),
                  key=lambda t: t['path'])

HEADER = ('path', 'size', 'modified', 'pid', 'location_type', 'cloud', 'drm', 'media_kind', 'kind',
          'artist', 'album', 'title', 'cloud_status', 'duration', 'hidden', 'visible')

def rows(tracks):
    for t in tracks.values():
        kind = t.get('kind', '')
        if t['path']: ltype = 'file'
        elif t.get('url', '').startswith('http'): ltype = 'url'
        else: ltype = 'remote'
        # No local file: Apple Music items (incl. 'HLS media' downloads, music videos, booklets and
        # blank-kind catalog entries) stream; your own track (see is_yours) is lost.
        cloud = '0' if is_yours(kind, t.get('cloud_status')) else '1'
        yield (t['path'], '', '', t['pid'], ltype, cloud, '1' if kind.startswith('Protected') else '0', '',
               clean(kind), clean(t.get('artist')), clean(t.get('album')), clean(t.get('title')),
               str(t['cloud_status']) if t.get('cloud_status') is not None else '',
               f"{t['duration_ms'] / 1000:.3f}" if t.get('duration_ms') else '',
               '1' if t.get('hidden') else '0',
               '1' if t['visible'] else '0')

def watch(new_pids):
    import json
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mlt_config as C
    state_f = os.path.join(C.SNAPS, 'watch.json'); log_f = os.path.join(C.SNAPS, 'watch.log')
    try: state = json.load(open(state_f))
    except (OSError, ValueError): state = {}
    path = default_path()
    b, mtime = decode(path); tracks, _ = parse(b)
    for p in new_pids: state.setdefault(p.upper(), None)
    # Evidence: keep a copy of each distinct saved database (newest 96) for before/after comparison.
    arch = os.path.join(C.SNAPS, 'musicdb-archive'); os.makedirs(arch, exist_ok=True)
    stamp = datetime.datetime.fromtimestamp(mtime).strftime('%Y%m%d-%H%M%S')
    dst = os.path.join(arch, f'Library-{stamp}.musicdb')
    if not os.path.exists(dst): shutil.copy2(path, dst)
    for old in sorted(f for f in os.listdir(arch) if f.endswith('.musicdb'))[:-96]:
        os.remove(os.path.join(arch, old))
    last_run = state.pop('_last_run', None)
    saved = datetime.datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M')
    lines, changed = [], []
    for p, prev in list(state.items()):
        t = tracks.get(p)
        now = 'missing' if not t else ('visible' if t['visible'] else 'ghost')
        desc = f"{t.get('artist','')} — {t.get('title','')}" if t else p
        lines.append(f'{p} {now:8} {desc}')
        if prev is not None and prev != now: changed.append(f'{desc}: {prev} -> {now}')
        state[p] = now
    now_s = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if changed and last_run:
        # Evidence: what Music's cloud-library processes logged since the previous check.
        logf = os.path.join(C.SNAPS, f'watch-change-{datetime.datetime.now():%Y%m%d-%H%M%S}.log')
        with open(logf, 'w') as lf:
            subprocess.run(['/usr/bin/log', 'show', '--start', last_run, '--style', 'compact', '--predicate',
                            'process == "itunescloudd" OR process == "AMPLibraryAgent" OR process == "Music" '
                            'OR process == "amsaccountsd" OR subsystem CONTAINS "itunescloud"'],
                           stdout=lf, stderr=subprocess.STDOUT)
        changed.append(f'(logs saved to {os.path.basename(logf)})')
    state['_last_run'] = now_s
    json.dump(state, open(state_f, 'w'), indent=1)
    # Log a count per state, and list only the tracks that are not in the library (the list can be long).
    from collections import Counter
    counts = Counter(v for k, v in state.items() if not k.startswith('_'))
    summary = f"{sum(counts.values())} watched: " + ', '.join(f'{n} {k}' for k, n in sorted(counts.items()))
    shown = [l for l in lines if ' visible ' not in l]
    with open(log_f, 'a') as f:
        f.write(f'--- {datetime.datetime.now():%Y-%m-%d %H:%M} (database saved {saved}) {summary}\n' +
                ''.join(l + '\n' for l in shown))
        for c in changed: f.write('CHANGED ' + c + '\n')
    print(summary); print('\n'.join(shown)); [print('CHANGED', c) for c in changed]
    if changed:
        msg = '; '.join(changed)[:200]
        subprocess.run(['osascript', '-e', f'display notification {json.dumps(msg, ensure_ascii=False)} with title "Music: watched tracks changed"'])

if __name__ == '__main__':
    a = sys.argv[1:]
    if a and a[0] == 'watch': watch(a[1:]); sys.exit(0)
    if not a or a[0] not in ('tracks', 'summary', 'playlists', 'missing', 'voice-memos'): sys.exit(__doc__)
    b, mtime = decode()
    tracks, pls = parse(b)
    if a[0] == 'summary':
        vis = sum(t['visible'] for t in tracks.values())
        print(f"Library.musicdb saved {datetime.datetime.fromtimestamp(mtime):%Y-%m-%d %H:%M}: "
              f"{len(tracks)} track records, {vis} in the library, {len(tracks) - vis} ghosts, {len(pls)} playlists")
    elif a[0] == 'voice-memos':
        out = open(a[1], 'w', encoding='utf-8') if len(a) > 1 else sys.stdout
        n, extra = write_voice_memos(tracks, out)
        print(f'{n} voice memos in the library, {extra} more memo files on disk' + (f' -> {a[1]}' if len(a) > 1 else ''), file=sys.stderr)
    elif a[0] == 'missing':
        gone = missing_files(tracks)
        for t in gone:
            print(f"{t.get('artist', '')} — {t.get('title', '')} [{t.get('album', '')}]\n    {t['path']}")
        print(f'{len(gone)} track(s) whose file is missing')
    elif a[0] == 'playlists':
        for name, items in pls: print(f'{len(items):6}  {name}')
    else:
        out = open(a[1], 'w', encoding='utf-8') if len(a) > 1 else sys.stdout
        out.write('\t'.join(HEADER) + '\n')
        for r in rows(tracks): out.write('\t'.join(r) + '\n')
