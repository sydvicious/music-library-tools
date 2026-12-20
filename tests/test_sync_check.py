"""Tests for sync_check.py. Run from the repository:  python3 -m unittest discover tests"""
import contextlib, csv, io, os, sqlite3, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sync_check as S


def problem(cls, n):
    """A row of a state's 'problems' list: [class, path, pid, detail]."""
    return [cls, f'/x/{cls}-{n}.m4a' if cls != 'cloud-only' else '', f'{cls}-{n}', f'Artist {n} — Album — {cls} {n} [AAC audio file]']


def new_problem(p):
    """The loss find_losses reports for a problem that wasn't there the night before."""
    return ('new problem: ' + p[0], p[1], p[3])


STANDING = [problem('missing', i) for i in range(9)] + [problem('cloud-only', i) for i in range(21)]


class NightlyAlert(unittest.TestCase):
    """Every nightly alert lists every current problem; what is new since the night before comes first, marked."""

    def test_nothing_wrong_means_no_alert(self):
        self.assertIsNone(S.nightly_alert([], []))

    def test_old_problems_alone_are_reported(self):
        title, msg = S.nightly_alert(STANDING, [])
        self.assertIn('30 track(s)', title)
        self.assertIn('missing 9', msg)
        self.assertIn('cloud-only 21', msg)
        self.assertNotIn('NEW', msg)

    def test_names_the_first_eight_and_counts_the_rest(self):
        _, msg = S.nightly_alert(STANDING, [])
        for p in STANDING[:8]:
            self.assertIn(p[3], msg)
        self.assertNotIn(STANDING[8][3], msg)
        self.assertIn('…and 22 more', msg)

    def test_with_no_limit_every_problem_is_listed(self):
        # The email has the room, so it gets all of them.
        _, msg = S.nightly_alert(STANDING, [], limit=None)
        for p in STANDING:
            self.assertIn(p[3], msg)
        self.assertNotIn('more', msg)

    def test_with_no_limit_new_ones_still_come_first(self):
        fresh = problem('missing', 99)
        _, msg = S.nightly_alert(STANDING + [fresh], [new_problem(fresh)], limit=None)
        lines = msg.split('\n\n', 1)[1].splitlines()
        self.assertEqual(lines[0], 'NEW ' + fresh[3])
        self.assertEqual(len(lines), 31)

    def test_a_short_list_is_shown_whole(self):
        problems = [problem('removed-by-music', i) for i in range(3)]
        title, msg = S.nightly_alert(problems, [])
        self.assertIn('3 track(s)', title)
        for p in problems:
            self.assertIn(p[3], msg)
        self.assertNotIn('more', msg)

    def test_a_new_problem_comes_first_marked_and_the_old_ones_are_still_counted(self):
        fresh = problem('missing', 99)
        title, msg = S.nightly_alert(STANDING + [fresh], [new_problem(fresh)])
        self.assertIn('1 new', title)
        self.assertIn('31', title)
        lines = msg.split('\n\n', 1)[1].splitlines()
        self.assertEqual(lines[0], 'NEW ' + fresh[3])
        self.assertEqual(sum(l.startswith('NEW ') for l in lines), 1)
        self.assertIn('missing 10', msg)
        self.assertIn('cloud-only 21', msg)
        self.assertIn('…and 23 more', msg)

    def test_a_file_gone_with_its_track_is_new_and_counted_with_the_rest(self):
        # Gone from disk, database and Music alike: not in the problems list, only in the losses.
        gone = ('file gone', '/x/Music/Artist/Album/01 Song.m4a', '')
        title, msg = S.nightly_alert(STANDING, [gone])
        self.assertIn('1 new', title)
        self.assertIn('31', title)
        self.assertIn('NEW file gone: 01 Song.m4a', msg)
        self.assertIn('file gone 1', msg)


class MergeCase(unittest.TestCase):
    """Runs merge() on small disk, database and Music snapshots written to a temporary folder."""

    LIB = '/lib'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reports, S.REPORTS = S.REPORTS, self.tmp.name   # merge writes its report there

    def tearDown(self):
        S.REPORTS = self.reports
        self.tmp.cleanup()

    def tsv(self, name, header, rows):
        p = os.path.join(self.tmp.name, name)
        with open(p, 'w', encoding='utf-8') as f:
            f.write('\t'.join(header) + '\n')
            for r in rows: f.write('\t'.join(r) + '\n')
        return p

    def run_merge(self, tracks, cls='shared-file', file_lengths=None, apple_music=()):
        """tracks: [(pid, path, title)] or [(pid, path, title, music length)], by Nena; every path is
        on disk and hashed, with its length from file_lengths ({path: seconds}, blank if absent).
        apple_music: [(pid, artist, title, length)] or [(pid, artist, title, length, iCloud status)],
        tracks with no file that aren't yours, by default Apple Music (status 8).
        Returns (counts, report rows of class cls)."""
        tracks = [t + ('',) * (4 - len(t)) for t in tracks]
        file_lengths = file_lengths or {}
        paths = sorted({t[1] for t in tracks})
        disk = self.tsv('disk.tsv', ('path', 'size', 'mtime'), [(p, '10', '100') for p in paths])
        db = self.tsv('db.tsv', ('path', 'size', 'mtime', 'audio_md5', 'error', 'duration'),
                      [(p, '10', '100', 'abc', '', file_lengths.get(p, '')) for p in paths])
        apple_music = [a + ('8',) * (5 - len(a)) for a in apple_music]
        music = self.tsv('music.tsv', ('path', 'size', 'modified', 'pid', 'location_type', 'cloud', 'drm', 'media_kind', 'kind', 'artist', 'album', 'title', 'cloud_status', 'duration'),
                         [(p, '', '', pid, 'file', '0', '0', '', 'AAC audio file', 'Nena', '99 Luftballons', t, '3', ln) for pid, p, t, ln in tracks] +
                         [('', '', '', pid, 'remote', '1', '0', '', 'Apple Music AAC audio file', ar, 'Greatest Hits', t, st, ln) for pid, ar, t, ln, st in apple_music])
        with contextlib.redirect_stdout(io.StringIO()):
            counts = S.merge(self.LIB, disk, db, music)
        return counts, [r for r in S.LAST_REPORT if r[0] == cls]


class SharedFile(MergeCase):
    """Two Music tracks pointing at one file: at most one of them can be playing its own audio."""

    def test_every_track_sharing_a_file_is_reported(self):
        f = '/lib/Nena/01 99 Red Balloons.m4a'
        counts, rows = self.run_merge([('A1', f, '99 Red Balloons'), ('B2', f, '99 Red Balloons (English)')])
        self.assertEqual(sorted(r[3] for r in rows), ['A1', 'B2'])
        self.assertTrue(all(r[1] == f for r in rows))
        self.assertEqual(counts['shared-file'], 2)

    def test_the_file_itself_is_still_checked(self):
        f = '/lib/Nena/01 99 Red Balloons.m4a'
        counts, _ = self.run_merge([('A1', f, 'x'), ('B2', f, 'y')])
        self.assertEqual(counts['ok'], 1)

    def test_one_track_per_file_is_not_shared(self):
        counts, rows = self.run_merge([('A1', '/lib/a.m4a', 'a'), ('B2', '/lib/b.m4a', 'b')])
        self.assertEqual(rows, [])
        self.assertEqual(counts['ok'], 2)

    def test_paths_differing_only_in_case_are_one_file(self):
        # APFS is case-insensitive, so these are the same file.
        counts, rows = self.run_merge([('A1', '/lib/Nena/song.m4a', 'a'), ('B2', '/lib/nena/Song.m4a', 'b')])
        self.assertEqual(len(rows), 2)

    def test_shared_files_are_raised_in_the_nightly_alert(self):
        self.assertIn('shared-file', S.ALERT_CLASSES)


class WrongLength(MergeCase):
    """A track whose length in Music differs from its file's: the file is not the track's audio
    (or not all of it). Lengths within 2 seconds are the same: Music and ffprobe measure a file
    a few tens of milliseconds apart."""

    F = '/lib/Unknown Artist/Unknown Album/upload.m4a'

    def check(self, music, file):
        return self.run_merge([('A1', self.F, 'Unknown upload', music)], 'wrong-length', {self.F: file})

    def test_a_file_shorter_than_the_track_is_reported(self):
        counts, rows = self.check('258.800', '220.960')
        self.assertEqual([(r[1], r[3]) for r in rows], [(self.F, 'A1')])
        self.assertEqual(counts['wrong-length'], 1)
        self.assertEqual(counts['ok'], 0)

    def test_a_file_longer_than_the_track_is_reported(self):
        counts, _ = self.check('194.000', '230.667')
        self.assertEqual(counts['wrong-length'], 1)

    def test_the_report_gives_both_lengths(self):
        _, rows = self.check('258.800', '220.960')
        self.assertIn('Music 4:19', rows[0][4])
        self.assertIn('file 3:41', rows[0][4])

    def test_a_small_difference_is_ok(self):
        counts, rows = self.check('281.387', '281.449')
        self.assertEqual((rows, counts['ok']), ([], 1))

    def test_two_seconds_apart_is_ok(self):
        counts, _ = self.check('200.000', '202.000')
        self.assertEqual(counts['ok'], 1)

    def test_just_over_two_seconds_is_reported(self):
        counts, _ = self.check('200.000', '202.100')
        self.assertEqual(counts['wrong-length'], 1)

    def test_an_unknown_file_length_is_not_judged(self):
        counts, _ = self.check('258.800', '')
        self.assertEqual(counts['ok'], 1)

    def test_an_unknown_track_length_is_not_judged(self):
        counts, _ = self.check('', '220.960')
        self.assertEqual(counts['ok'], 1)

    def test_snapshots_without_lengths_still_merge(self):
        # Snapshots written before lengths were recorded have no 'duration' column.
        disk = self.tsv('disk.tsv', ('path', 'size', 'mtime'), [(self.F, '10', '100')])
        db = self.tsv('db.tsv', ('path', 'size', 'mtime', 'audio_md5', 'error'), [(self.F, '10', '100', 'abc', '')])
        music = self.tsv('music.tsv', ('path', 'pid', 'location_type', 'cloud', 'kind', 'title'), [(self.F, 'A1', 'file', '0', 'AAC audio file', 'x')])
        with contextlib.redirect_stdout(io.StringIO()):
            counts = S.merge(self.LIB, disk, db, music)
        self.assertEqual(counts['ok'], 1)

    def test_wrong_lengths_are_raised_in_the_nightly_alert(self):
        self.assertIn('wrong-length', S.ALERT_CLASSES)


class AppleMusicDuplicate(MergeCase):
    """An Apple Music track that is the same recording as one of yours: same artist and title
    (ignoring case, punctuation and accents) and lengths within 3 seconds."""

    F = '/lib/Nena/99 Luftballons/01 99 Luftballons.m4a'

    def check(self, *apple_music, own=(('A1', F, '99 Luftballons', '231.000'),)):
        return self.run_merge(list(own), 'apple-music-duplicate', apple_music=apple_music)

    def test_the_same_recording_is_reported(self):
        counts, rows = self.check(('AM1', 'Nena', '99 Luftballons', '232.500'))
        self.assertEqual([r[3] for r in rows], ['AM1'])
        self.assertEqual(counts['apple-music-duplicate'], 1)

    def test_the_report_names_your_copy(self):
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons', '231.000'))
        self.assertIn('99 Luftballons', rows[0][4])
        self.assertIn('Greatest Hits', rows[0][4])
        self.assertIn(self.F, rows[0][4])

    def test_case_punctuation_and_accents_are_ignored(self):
        _, rows = self.check(('AM1', 'NENA', '99 luftballons!', '231.000'),
                             own=(('A1', self.F, '99 Luftballöns', '231.000'),))
        self.assertEqual(len(rows), 1)

    def test_lengths_three_seconds_apart_still_match(self):
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons', '234.000'))
        self.assertEqual(len(rows), 1)

    def test_lengths_further_apart_are_a_different_recording(self):
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons', '234.500'))
        self.assertEqual(rows, [])

    def test_a_different_title_is_a_different_recording(self):
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons (Live)', '231.000'))
        self.assertEqual(rows, [])

    def test_a_different_artist_is_not_a_duplicate(self):
        _, rows = self.check(('AM1', 'Goldfinger', '99 Luftballons', '231.000'))
        self.assertEqual(rows, [])

    def test_no_longer_available_is_apple_music_too(self):
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons', '231.000', '9'))
        self.assertEqual(len(rows), 1)

    def test_something_else_that_isnt_yours_is_not_apple_music(self):
        # e.g. your own music video (iCloud status ineligible), or a track Music lists with no kind.
        _, rows = self.check(('V1', 'Nena', '99 Luftballons', '231.000', '4'), ('V2', 'Nena', '99 Luftballons', '231.000', '2'))
        self.assertEqual(rows, [])

    def test_an_unknown_length_is_not_judged(self):
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons', ''))
        self.assertEqual(rows, [])

    def test_apple_music_alone_is_not_a_duplicate(self):
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons', '231.000'), own=())
        self.assertEqual(rows, [])

    def test_each_apple_music_copy_is_reported_once(self):
        own = (('A1', self.F, '99 Luftballons', '231.000'), ('A2', '/lib/Nena/Best Of/03 99 Luftballons.m4a', '99 Luftballons', '231.500'))
        _, rows = self.check(('AM1', 'Nena', '99 Luftballons', '231.000'), ('AM2', 'Nena', '99 Luftballons', '231.200'), own=own)
        self.assertEqual(sorted(r[3] for r in rows), ['AM1', 'AM2'])

    def test_your_own_files_are_still_ok(self):
        counts, _ = self.check(('AM1', 'Nena', '99 Luftballons', '231.000'))
        self.assertEqual(counts['ok'], 1)

    def test_duplicates_are_raised_in_the_nightly_alert(self):
        self.assertIn('apple-music-duplicate', S.ALERT_CLASSES)


class NotReported(MergeCase):
    """Things that affect nothing and that nothing can be done about: an Apple Music download whose
    cache was cleared, a gone iTunes LP bundle, an internet radio station. They appear nowhere:
    not in the report, the printed summary or the Result line."""

    HEADER = ('path', 'size', 'modified', 'pid', 'location_type', 'cloud', 'drm', 'media_kind', 'kind', 'artist', 'album', 'title', 'cloud_status', 'duration')

    def merge_music(self, rows):
        disk = self.tsv('disk.tsv', ('path', 'size', 'mtime'), [('/lib/a.m4a', '10', '100')])
        db = self.tsv('db.tsv', ('path', 'size', 'mtime', 'audio_md5', 'error', 'duration'), [('/lib/a.m4a', '10', '100', 'abc', '', '')])
        music = self.tsv('music.tsv', self.HEADER, [('/lib/a.m4a', '', '', 'A1', 'file', '0', '0', '', 'AAC audio file', 'Nena', 'x', 'a', '3', '')] + rows)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            counts = S.merge(self.LIB, disk, db, music)
        return counts, S.LAST_REPORT, out.getvalue()

    CACHE = ('/lib/Apple Music/x/1 Song.movpkg', '', '', 'C1', 'file', '1', '0', '', 'HLS media', 'X', 'Y', 'Song', '8', '')
    LP = ('/lib/Gabriel, Peter/LP/LP.itlp/', '', '', 'L1', 'file', '1', '0', '', 'iTunes LP', 'Peter Gabriel', 'Scratch', 'LP', '1', '')
    RADIO = ('', '', '', 'R1', 'url', '1', '0', '', 'Internet audio stream', '', '', 'KCSM Jazz 91', '0', '')

    def test_a_cleared_apple_music_cache_is_not_reported(self):
        _, report, printed = self.merge_music([self.CACHE])
        self.assertEqual([r for r in report if r[3] == 'C1'], [])
        self.assertNotIn('cache', printed)

    def test_a_gone_itunes_lp_bundle_is_not_reported(self):
        _, report, printed = self.merge_music([self.LP])
        self.assertEqual([r for r in report if r[3] == 'L1'], [])
        self.assertNotIn('extra', printed)

    def test_an_internet_radio_station_is_not_reported(self):
        _, report, printed = self.merge_music([self.RADIO])
        self.assertEqual([r for r in report if r[3] == 'R1'], [])
        self.assertNotIn('no-file', printed)

    def test_another_item_with_no_file_still_is(self):
        other = ('', '', '', 'N1', 'url', '1', '0', '', 'AAC audio file', 'X', 'Y', 'Song', '0', '')
        _, report, _ = self.merge_music([other])
        self.assertEqual([r[0] for r in report if r[3] == 'N1'], ['no-file'])

    def test_your_files_are_still_counted(self):
        counts, _, printed = self.merge_music([self.CACHE, self.LP, self.RADIO])
        self.assertEqual(counts['ok'], 1)
        self.assertIn('ok 1', printed)


class ResultLine(unittest.TestCase):

    def test_all_in_sync_gives_only_the_ok_count(self):
        self.assertEqual(S.result_line({'ok': 37644, 'cache-gone': 241, 'extra-gone': 1}, []), 'Result: all in sync (ok 37644)')

    def test_problems_are_listed(self):
        self.assertEqual(S.result_line({'ok': 10, 'missing': 2, 'cloud-only': 1}, []), 'Result: cloud-only 1, missing 2 (ok 10)')

    def test_notes_come_first(self):
        self.assertEqual(S.result_line({'ok': 10}, ['Music export failed']), 'Result: Music export failed. all in sync (ok 10)')


class NotInICloud(unittest.TestCase):
    """Your files that iCloud doesn't carry to your other Macs: every track of yours with a file
    whose iCloud status isn't purchased, matched or uploaded. Paths are relative to the library."""

    ROOT = '/lib'

    def track(self, path, status, kind='MPEG-4 video file', cloud='0'):
        return {'path': path, 'cloud_status': str(status), 'kind': kind, 'cloud': cloud}

    def test_ineligible_unknown_removed_duplicate_and_error_are_listed(self):
        rows = [self.track(f'/lib/A/{n}.m4v', st) for n, st in (('ineligible', 4), ('unknown', 0), ('removed', 5), ('error', 6), ('duplicate', 7))]
        self.assertEqual(S.not_in_icloud(rows, self.ROOT), ['A/duplicate.m4v', 'A/error.m4v', 'A/ineligible.m4v', 'A/removed.m4v', 'A/unknown.m4v'])

    def test_your_own_music_video_is_listed(self):
        # The snapshot's 'cloud' column goes by kind and doesn't count videos as yours.
        rows = [self.track('/lib/A/Video.m4v', 4, 'MPEG-4 video file', cloud='1'), self.track('/lib/A/Old.mov', 0, 'QuickTime movie file', cloud='1')]
        self.assertEqual(S.not_in_icloud(rows, self.ROOT), ['A/Old.mov', 'A/Video.m4v'])

    def test_apple_music_no_longer_available_is_not_listed(self):
        self.assertEqual(S.not_in_icloud([self.track('/lib/Apple Music/y.m4p', 9, 'AAC audio file', cloud='1')], self.ROOT), [])

    def test_what_icloud_carries_is_not_listed(self):
        rows = [self.track(f'/lib/A/{st}.m4a', st, 'AAC audio file') for st in (1, 2, 3)]
        self.assertEqual(S.not_in_icloud(rows, self.ROOT), [])

    def test_apple_music_is_not_listed(self):
        rows = [self.track('/lib/Apple Music/x.m4p', 8, 'Apple Music AAC audio file', cloud='1')]
        self.assertEqual(S.not_in_icloud(rows, self.ROOT), [])

    def test_a_track_with_no_file_is_not_listed(self):
        self.assertEqual(S.not_in_icloud([self.track('', 4)], self.ROOT), [])

    def test_a_file_outside_the_library_is_not_listed(self):
        self.assertEqual(S.not_in_icloud([self.track('/elsewhere/x.m4v', 4)], self.ROOT), [])

    def test_itunes_lp_and_extras_bundles_are_not_listed(self):
        rows = [self.track('/lib/A/LP.itlp/', 0, 'iTunes LP'), self.track('/lib/A/Booklet.pdf', 0, 'PDF document')]
        self.assertEqual(S.not_in_icloud(rows, self.ROOT), [])

    def test_a_file_two_tracks_share_is_listed_once(self):
        rows = [self.track('/lib/A/x.m4v', 4), self.track('/lib/A/x.m4v', 0)]
        self.assertEqual(S.not_in_icloud(rows, self.ROOT), ['A/x.m4v'])

    def test_the_list_is_sorted(self):
        rows = [self.track('/lib/B/b.m4v', 4), self.track('/lib/A/a.m4v', 4)]
        self.assertEqual(S.not_in_icloud(rows, self.ROOT), ['A/a.m4v', 'B/b.m4v'])


class RsyncCommand(unittest.TestCase):
    """The command to run on another Mac, from the top folder of its media library."""

    def cmd(self):
        return S.rsync_command('bigsyd', '/Users/me/Music/iTunes/iTunes Media', '/Users/me',
                               '/Users/me/Library/Mobile Documents/com~apple~CloudDocs/Recovered Music/Not in iCloud.txt')

    def test_copies_into_the_current_folder(self):
        self.assertTrue(self.cmd().endswith(' ./'))

    def test_the_remote_library_is_relative_to_home_with_its_spaces_escaped(self):
        self.assertIn('"bigsyd:Music/iTunes/iTunes\\ Media/"', self.cmd())

    def test_the_list_is_read_from_icloud_drive_on_that_mac(self):
        self.assertIn('--files-from="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Recovered Music/Not in iCloud.txt"', self.cmd())

    def test_it_uses_the_system_rsync_and_shows_progress(self):
        self.assertTrue(self.cmd().startswith('/usr/bin/rsync --progress -av '))


class DatabaseSnapshot(unittest.TestCase):

    def test_the_snapshot_carries_each_files_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            dbp, S.DB = S.DB, os.path.join(tmp, 'h.sqlite')
            try:
                db = sqlite3.connect(S.DB)
                db.execute('create table files(path text primary key, source text not null, root text, rel text, ext text, '
                           'size integer, mtime real, audio_md5 text, error text, hashed_at text, duration real)')
                db.execute("insert into files values ('/lib/a.m4a', 'library', '/lib', 'a.m4a', '.m4a', 10, 100, 'abc', null, '', 220.960748)")
                db.execute("insert into files values ('/lib/b.m4a', 'library', '/lib', 'b.m4a', '.m4a', 10, 100, 'abd', null, '', null)")
                db.commit(); db.close()
                with contextlib.redirect_stderr(io.StringIO()):
                    out = S.snapshot_db('library', os.path.join(tmp, 'db.tsv'))
                rows = list(csv.DictReader(open(out, encoding='utf-8'), delimiter='\t'))
            finally:
                S.DB = dbp
        self.assertEqual({r['path']: r['duration'] for r in rows}, {'/lib/a.m4a': '220.961', '/lib/b.m4a': ''})


if __name__ == '__main__':
    unittest.main()
