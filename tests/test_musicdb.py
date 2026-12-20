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
