"""STG/STO format tests against the files in tests/CHARACTERS/ANIMS (no Blender)."""

import glob
import os
import struct
import tempfile
import unittest

import _plugin
from vietcong_bes.core.stg_parser import STGAnimation, STGBoneTrack, euler_to_quaternion, read_stg_file
from vietcong_bes.core.stg_writer import write_stg_file
from vietcong_bes.core.sto_parser import read_sto_file
from vietcong_bes.core.sto_writer import write_sto_file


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


def sto_files():
    if not _plugin.ANIMS:
        return []
    return sorted(glob.glob(os.path.join(_plugin.ANIMS, '*.STO')))


def bahnar_layouts():
    if not _plugin.BAHNAR:
        return None
    from vietcong_bes.core.bes_reader import BESReader
    with BESReader(_plugin.BAHNAR) as reader:
        tree = reader.read().skeleton.tree
    return {slot: bone.channel_layout()[1] for slot, bone in tree.bones_by_slot().items()
            if bone.channel_layout()[1]}


@unittest.skipUnless(stg_files(), 'tests/CHARACTERS/ANIMS not present')
class STGTrackMappingTest(unittest.TestCase):

    def test_parse_write_byte_identical(self):
        tmp = tempfile.mkdtemp()
        out = os.path.join(tmp, 'rt.stg')
        for path in stg_files():
            anim = read_stg_file(path)
            write_stg_file(out, anim)
            with open(path, 'rb') as a, open(out, 'rb') as b:
                self.assertEqual(a.read(), b.read(), path)

    def test_repeated_entries(self):
        path = os.path.join(_plugin.ANIMS, 'A290 OTACENI KLEK SM DOLEVA.STG')
        if not os.path.exists(path):
            self.skipTest('A290 not present')
        anim = read_stg_file(path)
        slots = [t.bone_index for t in anim.bone_tracks]
        self.assertEqual(slots, [0, 1, 2, 3, 4, 0, 6, 7, 8, 9, 0])
        for track in anim.bone_tracks:
            self.assertEqual(len(track.rotations), anim.frame_count)
            self.assertEqual(track.has_position, track.bone_index == 0)
            if track.has_position:
                self.assertEqual(len(track.positions), anim.frame_count)

    @unittest.skipUnless(_plugin.BAHNAR, 'BAHNAR character not present')
    def test_skeleton_layout_gives_same_mapping(self):
        layouts = bahnar_layouts()
        self.assertEqual(layouts[0], [0, 1, 2, 6])
        for path in stg_files():
            a = read_stg_file(path)
            b = read_stg_file(path, layouts)
            self.assertEqual([(t.bone_index, t.has_position, len(t.rotations)) for t in a.bone_tracks],
                             [(t.bone_index, t.has_position, len(t.rotations)) for t in b.bone_tracks], path)

    def test_writer_alignment_for_new_tracks(self):
        # Tracks built without file Euler data (as the exporter does)
        anim = STGAnimation(fps=25.0, frame_count=3)
        hips = STGBoneTrack(bone_index=0, has_position=True, has_rotation=True,
                            positions=[(1.0, 90.0, 2.0)] * 3,
                            rotations=[euler_to_quaternion(10, 20, 30)] * 3)
        knee = STGBoneTrack(bone_index=2, has_rotation=True,
                            rotations=[euler_to_quaternion(0, 45, 0)] * 3)
        anim.bone_tracks = [hips, knee]
        out = os.path.join(tempfile.mkdtemp(), 'new.stg')
        write_stg_file(out, anim)
        raw = open(out, 'rb').read()
        self.assertEqual(raw[24:26], bytes([0, 2]))
        self.assertEqual(raw[26:35], bytes([0, 1, 2, 3, 4, 5, 3, 4, 5]))
        back = read_stg_file(out)
        self.assertEqual([t.bone_index for t in back.bone_tracks], [0, 2])
        self.assertEqual(back.bone_tracks[0].positions[0], (1.0, 90.0, 2.0))
        for q1, q2 in zip(back.bone_tracks[1].rotations[0], knee.rotations[0]):
            self.assertAlmostEqual(q1, q2, places=5)


@unittest.skipUnless(sto_files(), 'tests/CHARACTERS/ANIMS not present')
class STOTest(unittest.TestCase):

    def test_parse_write_byte_identical(self):
        out = os.path.join(tempfile.mkdtemp(), 'rt.sto')
        events = 0
        for path in sto_files():
            sto = read_sto_file(path)
            events += len(sto.events)
            write_sto_file(out, sto)
            with open(path, 'rb') as a, open(out, 'rb') as b:
                self.assertEqual(a.read(), b.read(), path)
        self.assertGreater(events, 0)

    def test_bone_field(self):
        path = os.path.join(_plugin.ANIMS, 'A720 MEDIK LECENI LEZICIHO.STO')
        if not os.path.exists(path):
            self.skipTest('A720 not present')
        sto = read_sto_file(path)
        self.assertEqual(len(sto.events), 11)
        self.assertEqual(sto.events[0].bone, 3)
        self.assertAlmostEqual(sto.events[0].time, 0.7098, places=4)
        # a new event without raw name bytes keeps its bone field
        sto.events[0].name_raw = b''
        out = os.path.join(tempfile.mkdtemp(), 'ev.sto')
        write_sto_file(out, sto)
        self.assertEqual(read_sto_file(out).events[0].bone, 3)


if __name__ == '__main__':
    unittest.main()
