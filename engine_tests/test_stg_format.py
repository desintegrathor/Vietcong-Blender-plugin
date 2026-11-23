"""STG/STO format tests against the files in tests/CHARACTERS/ANIMS (no Blender)."""

import glob
import os
import struct
import tempfile
import unittest

import _plugin
from vietcong_bes.core.stg_parser import read_stg_file
from vietcong_bes.core.stg_writer import write_stg_file


def stg_files():
    if not _plugin.ANIMS:
        return []
    return sorted(glob.glob(os.path.join(_plugin.ANIMS, '*.STG')))


@unittest.skipUnless(stg_files(), 'tests/CHARACTERS/ANIMS not present')
class STGHeaderTest(unittest.TestCase):

    def test_fps_is_header_value(self):
        for path in stg_files():
            raw = open(path, 'rb').read()
            fps = struct.unpack_from('<f', raw, 8)[0]
            anim = read_stg_file(path)
            self.assertEqual(anim.fps, fps, path)
            self.assertGreater(anim.fps, 5.0, path)
            self.assertLess(anim.fps, 61.0, path)
            self.assertAlmostEqual(anim.duration, anim.frame_count / fps, places=6)

    def test_writer_keeps_fps_and_frame_count(self):
        tmp = tempfile.mkdtemp()
        for path in stg_files()[:40]:
            anim = read_stg_file(path)
            out = os.path.join(tmp, 'rt.stg')
            write_stg_file(out, anim)
            raw = open(out, 'rb').read()
            fps, frames = struct.unpack_from('<fI', raw, 8)
            self.assertEqual(struct.pack('<f', fps), struct.pack('<f', anim.fps), path)
            self.assertEqual(frames, anim.frame_count, path)


if __name__ == '__main__':
    unittest.main()
