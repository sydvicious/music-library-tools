"""Tests for audio_hash.py. Run from the repository:  python3 -m unittest discover tests

These make short audio files with ffmpeg, so ffmpeg and ffprobe must be installed."""
import contextlib, io, os, sqlite3, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import audio_hash as A


def make_audio(path, seconds):
    subprocess.run([A.FFMPEG, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
                    '-t', str(seconds), '-c:a', 'aac', path], check=True)


class Lengths(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path, A.DB = A.DB, os.path.join(self.tmp.name, 'hashes.sqlite')
        self.lib = os.path.join(self.tmp.name, 'lib'); os.makedirs(self.lib)

    def tearDown(self):
        A.DB = self.db_path
        self.tmp.cleanup()

    def lite(self):
        with contextlib.redirect_stdout(io.StringIO()):
            A.lite('library', self.lib)

    def length_of(self, path):
        return sqlite3.connect(A.DB).execute('select duration from files where path=?', (path,)).fetchone()[0]

    def test_file_length_measures_the_file(self):
        f = os.path.join(self.lib, 'three.m4a'); make_audio(f, 3)
        self.assertAlmostEqual(A.file_length(f), 3.0, delta=0.1)

    def test_file_length_of_something_that_is_not_audio_is_none(self):
        f = os.path.join(self.lib, 'junk.m4a')
        with open(f, 'w') as fh: fh.write('not audio')
        self.assertIsNone(A.file_length(f))

    def test_hashing_records_the_length(self):
        f = os.path.join(self.lib, 'three.m4a'); make_audio(f, 3)
        self.lite()
        self.assertAlmostEqual(self.length_of(f), 3.0, delta=0.1)

    def test_an_old_database_gains_the_length_column(self):
        old = sqlite3.connect(A.DB)
        old.execute('create table files(path text primary key, source text not null, root text, rel text, ext text, '
                    'size integer, mtime real, audio_md5 text, error text, hashed_at text)')
        old.commit(); old.close()
        cols = [r[1] for r in A.connect().execute('pragma table_info(files)')]
        self.assertIn('duration', cols)

    def test_lite_fills_in_lengths_missing_from_files_already_hashed(self):
        f = os.path.join(self.lib, 'three.m4a'); make_audio(f, 3)
        self.lite()
        db = sqlite3.connect(A.DB); db.execute('update files set duration = null'); db.commit(); db.close()
        self.lite()
        self.assertAlmostEqual(self.length_of(f), 3.0, delta=0.1)


if __name__ == '__main__':
    unittest.main()
