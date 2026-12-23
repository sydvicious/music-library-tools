"""Tests for musicdb.py. Run from the repository:  python3 -m unittest discover tests"""
import os, struct, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(os.path.dirname(__file__))))
import musicdb as M


def field01(ms):
    """A 'boma' 0x01 field with a length in milliseconds at +176."""
    f = bytearray(384)
    f[0:4] = b'boma'; struct.pack_into('<II', f, 8, 384, 0x01)
    struct.pack_into('<I', f, 176, ms)
    return bytes(f)


def blob(pid, status, lengths=()):
    """The smallest decoded Library.musicdb that parse() accepts: one track and a master playlist
    holding it, with the track's iCloud status at +58 of its 'itma' record, followed by one
    'boma' 0x01 field per entry in lengths (milliseconds)."""
    fields = b''.join(field01(ms) for ms in lengths)
    itma = bytearray(376)
    itma[0:4] = b'itma'; struct.pack_into('<II', itma, 4, 376, 376 + len(fields))
    struct.pack_into('<Q', itma, 16, pid); itma[58] = status
    itma += fields
    boma = bytearray(48)
    boma[0:4] = b'boma'; struct.pack_into('<II', boma, 8, 48, 0xce); boma[20:24] = b'ipfa'
    struct.pack_into('<Q', boma, 40, pid)
    lpma = bytearray(16)
    lpma[0:4] = b'lpma'; struct.pack_into('<II', lpma, 4, 16, 16 + len(boma))
    return b'ltma' + bytes(12) + bytes(itma) + bytes(lpma) + bytes(boma)


def track(kind, status, path='', **extra):
    return {'pid': '00000000000000AB', 'url': '', 'path': path, 'kind': kind, 'visible': True, 'cloud_status': status, **extra}


def column(t, name):
    return dict(zip(M.HEADER, next(M.rows({t['pid']: t}))))[name]


def cloud_column(t):
    return dict(zip(M.HEADER, next(M.rows({t['pid']: t}))))['cloud']


class CloudStatus(unittest.TestCase):

    def test_parse_reads_the_icloud_status(self):
        tracks, _ = M.parse(blob(0xAB, 9))
        self.assertEqual(tracks['00000000000000AB']['cloud_status'], 9)

    def test_apple_music_no_longer_available_is_not_yours_whatever_its_kind_says(self):
        # Music labels some pulled Apple Music tracks plain 'AAC audio file'.
        self.assertEqual(cloud_column(track('AAC audio file', M.NO_LONGER_AVAILABLE)), '1')

    def test_apple_music_subscription_is_not_yours(self):
        self.assertEqual(cloud_column(track('AAC audio file', M.SUBSCRIPTION)), '1')

    def test_your_upload_is_yours(self):
        self.assertEqual(cloud_column(track('AAC audio file', 3)), '0')

    def test_your_purchase_is_yours(self):
        self.assertEqual(cloud_column(track('Purchased AAC audio file', 1)), '0')

    def test_apple_music_kind_is_still_not_yours(self):
        self.assertEqual(cloud_column(track('Apple Music AAC audio file', 0)), '1')

    # Kinds that a file of your own has, but that the kind list didn't know.
    def test_a_matched_mpeg4_audio_file_is_yours(self):
        self.assertEqual(cloud_column(track('MPEG-4 audio file', 2)), '0')

    def test_an_uploaded_mpeg4_audio_file_is_yours(self):
        self.assertEqual(cloud_column(track('MPEG-4 audio file', 3)), '0')

    def test_an_mpeg4_audio_file_of_unknown_status_is_yours(self):
        self.assertEqual(cloud_column(track('MPEG-4 audio file', 0)), '0')

    def test_a_purchase_is_yours_whatever_its_kind(self):
        self.assertEqual(cloud_column(track('Purchased MPEG-4 video file', 1)), '0')

    def test_a_match_is_yours_whatever_its_kind(self):
        self.assertEqual(cloud_column(track('Some kind Music adds later', 2)), '0')

    def test_an_upload_is_yours_whatever_its_kind(self):
        self.assertEqual(cloud_column(track('Some kind Music adds later', 3)), '0')

    # Purchased extras aren't music, so a missing one isn't a lost track.
    def test_a_purchased_booklet_is_not_counted(self):
        self.assertEqual(cloud_column(track('PDF document', 1)), '1')

    def test_a_purchased_itunes_lp_with_no_kind_is_not_counted(self):
        self.assertEqual(cloud_column(track('', 1)), '1')

    def test_an_apple_music_video_is_not_yours(self):
        self.assertEqual(cloud_column(track('MPEG-4 video file', M.SUBSCRIPTION)), '1')


def header(account):
    """The start of a decoded Library.musicdb: an 'hsma' record, then an 'hfma' record with the
    signed-in account's ID at +92."""
    hsma = bytearray(56); hsma[0:4] = b'hsma'; struct.pack_into('<I', hsma, 4, 56)
    hfma = bytearray(160); hfma[0:4] = b'hfma'; struct.pack_into('<I', hfma, 4, 160)
    struct.pack_into('<Q', hfma, 92, account)
    return bytes(hsma + hfma)


class Account(unittest.TestCase):
    """The Apple Account Music is signed in to, from the library's header."""

    def test_reads_the_account(self):
        self.assertEqual(M.account(header(12345678) + blob(0xAB, 3)), '12345678')

    def test_no_account_is_zero(self):
        self.assertEqual(M.account(header(0) + blob(0xAB, 3)), '0')

    def test_an_unfamiliar_header_is_unknown(self):
        self.assertIsNone(M.account(blob(0xAB, 3)))

    def test_a_header_cut_short_is_unknown(self):
        self.assertIsNone(M.account(header(12345678)[:100]))


class Hidden(unittest.TestCase):
    """Music keeps some tracks in the library but doesn't show them: +34 of the 'itma' record is 1."""

    def blob(self, flag):
        b = bytearray(blob(0xAB, 2)); b[b.find(b'itma') + 34] = flag
        return bytes(b)

    def test_parse_reads_the_flag(self):
        for flag, hidden in ((1, True), (0, False)):
            tracks, _ = M.parse(self.blob(flag))
            self.assertIs(tracks['00000000000000AB']['hidden'], hidden)

    def test_a_hidden_track_is_still_in_the_library(self):
        tracks, _ = M.parse(self.blob(1))
        self.assertTrue(tracks['00000000000000AB']['visible'])

    def test_rows_give_the_flag(self):
        self.assertEqual(column(track('HLS media', 2, hidden=True), 'hidden'), '1')
        self.assertEqual(column(track('HLS media', 2, hidden=False), 'hidden'), '0')
        self.assertEqual(column(track('HLS media', 2), 'hidden'), '0')


class Length(unittest.TestCase):
    """Music's length for a track is the first 'boma' 0x01 field's u32 at +176, in milliseconds.
    Matched and purchased tracks carry a second 0x01 field with the catalog version's length."""

    def test_parse_reads_the_length(self):
        tracks, _ = M.parse(blob(0xAB, 3, [281387]))
        self.assertEqual(tracks['00000000000000AB']['duration_ms'], 281387)

    def test_the_first_length_is_the_tracks_own_not_the_catalogs(self):
        tracks, _ = M.parse(blob(0xAB, 2, [190560, 194000]))
        self.assertEqual(tracks['00000000000000AB']['duration_ms'], 190560)

    def test_no_length_field_means_no_length(self):
        tracks, _ = M.parse(blob(0xAB, 3))
        self.assertNotIn('duration_ms', tracks['00000000000000AB'])

    def test_rows_give_the_length_in_seconds(self):
        self.assertEqual(column(track('AAC audio file', 3, '/a.m4a', duration_ms=281387), 'duration'), '281.387')

    def test_rows_leave_an_unknown_length_blank(self):
        self.assertEqual(column(track('AAC audio file', 3, '/a.m4a'), 'duration'), '')

    def test_rows_give_the_icloud_status(self):
        self.assertEqual(column(track('Apple Music AAC audio file', M.SUBSCRIPTION, ''), 'cloud_status'), '8')

    def test_rows_leave_an_unknown_icloud_status_blank(self):
        t = track('AAC audio file', 3, '/a.m4a'); del t['cloud_status']
        self.assertEqual(column(t, 'cloud_status'), '')

    def test_visible_is_still_the_last_column(self):
        # snapshot_musicdb drops it by position.
        self.assertEqual(M.HEADER[-1], 'visible')


if __name__ == '__main__':
    unittest.main()


class MissingFiles(unittest.TestCase):
    """Tracks Music would mark missing on this Mac: in the library, with a file location, and no
    file there. Apple Music, cleared Apple Music caches and iTunes LP bundles aren't listed."""

    def t(self, path, status=3, kind='MPEG-4 video file', visible=True, title='x'):
        return {'pid': title, 'path': path, 'cloud_status': status, 'kind': kind, 'visible': visible,
                'title': title, 'artist': 'A', 'album': 'B'}

    def missing(self, *tracks, on_disk=()):
        return [t['pid'] for t in M.missing_files({t['pid']: t for t in tracks}, exists=lambda p: p in on_disk)]

    def test_a_file_that_isnt_there_is_listed(self):
        self.assertEqual(self.missing(self.t('/m/a.m4v', 4, title='a')), ['a'])

    def test_a_file_that_is_there_is_not(self):
        self.assertEqual(self.missing(self.t('/m/a.m4v', title='a'), on_disk=('/m/a.m4v',)), [])

    def test_a_track_with_no_file_location_is_not_listed(self):
        # iCloud tracks not downloaded to this Mac, radio stations
        self.assertEqual(self.missing(self.t('', 3, title='a')), [])

    def test_a_track_not_in_the_library_is_not_listed(self):
        self.assertEqual(self.missing(self.t('/m/a.m4v', visible=False, title='a')), [])

    def test_apple_music_is_not_listed(self):
        self.assertEqual(self.missing(self.t('/m/a.m4p', M.SUBSCRIPTION, 'Apple Music AAC audio file', title='a'),
                                      self.t('/m/b.m4p', M.NO_LONGER_AVAILABLE, 'AAC audio file', title='b')), [])

    def test_a_cleared_apple_music_cache_is_not_listed(self):
        self.assertEqual(self.missing(self.t('/m/Apple Music/x.movpkg/', 0, 'HLS media', title='a'),
                                      self.t('/m/Apple Music/y.movpkg/', 0, 'MPEG-4 audio file', title='b')), [])

    def test_an_itunes_lp_bundle_is_not_listed(self):
        self.assertEqual(self.missing(self.t('/m/LP.itlp/', 0, 'iTunes LP', title='a')), [])

    def test_a_track_with_no_kind_is_listed(self):
        self.assertEqual(self.missing(self.t('/m/a.m4a', 2, '', title='a')), ['a'])

    def test_sorted_by_path(self):
        self.assertEqual(self.missing(self.t('/m/b.m4v', title='b'), self.t('/m/a.m4v', title='a')), ['a', 'b'])


class VoiceMemos(unittest.TestCase):
    """Voice memos in the library: genre Voice Memo, a file in a 'Voice Memos' folder, or a title
    like Memo or Memo 2 (what Music names an untitled recording)."""

    def t(self, pid, path='', genre='', title='x', visible=True):
        return {'pid': pid, 'path': path, 'genre': genre, 'title': title, 'visible': visible, 'cloud_status': 0}

    def memos(self, *tracks):
        return [t['pid'] for t in M.voice_memos({t['pid']: t for t in tracks})]

    def test_genre_voice_memo(self):
        self.assertEqual(self.memos(self.t('A', '/m/Music/x/1.m4a', 'Voice Memo')), ['A'])

    def test_a_file_in_a_voice_memos_folder(self):
        self.assertEqual(self.memos(self.t('A', "/m/Music/Syd's iPhone/Voice Memos/1.m4a"), self.t('B', '/m/Voice Memos/2.m4a')), ['A', 'B'])

    def test_untitled_memos(self):
        self.assertEqual(sorted(self.memos(self.t('A', '/m/u/Memo.m4a', title='Memo'), self.t('B', '/m/u/Memo 1.m4a', title='Memo 1'))), ['A', 'B'])

    def test_a_song_with_memo_in_its_name_is_not_one(self):
        self.assertEqual(self.memos(self.t('A', '/m/x/Memories Are Made Of This.m4a', 'Pop', 'Memories Are Made Of This'),
                                    self.t('B', '/m/x/Memo Blues.m4a', 'Jazz', 'Memo Blues')), [])

    def test_a_memo_with_no_file_is_listed(self):
        # an uploaded memo iCloud hasn't downloaded to this Mac
        self.assertEqual(self.memos(self.t('A', '', 'Voice Memo')), ['A'])

    def test_a_ghost_is_not_listed(self):
        self.assertEqual(self.memos(self.t('A', '/m/Voice Memos/1.m4a', visible=False)), [])

    def test_sorted_by_path_then_title(self):
        self.assertEqual(self.memos(self.t('B', '/m/Voice Memos/b.m4a'), self.t('A', '/m/Voice Memos/a.m4a')), ['A', 'B'])
