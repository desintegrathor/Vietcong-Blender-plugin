"""Skeleton chunk 0x51/0x52 parsing and byte-identical BES re-write (no Blender)."""

import glob
import os
import tempfile
import unittest

import _plugin
from vietcong_bes.core.bes_reader import BESReader
from vietcong_bes.core.bes_writer import BESWriter
from vietcong_bes.core.skeleton_format import (
    parse_skeleton, serialize_skeleton, slot_for_name,
)


def read_bes(path):
    with BESReader(path) as reader:
        return reader.read()


def rewrite(bes_file):
    out = os.path.join(tempfile.mkdtemp(), 'rt.bes')
    with BESWriter(out) as writer:
        writer.write(bes_file)
    with open(out, 'rb') as f:
        return f.read()


def character_files():
    if not _plugin.asset('CHARACTERS'):
        return []
    return sorted(glob.glob(os.path.join(_plugin.ASSETS, 'CHARACTERS', '*', '*.BES')))


@unittest.skipUnless(_plugin.BAHNAR, 'BAHNAR character not present in tests/')
class BahnarSkeletonTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.bes = read_bes(_plugin.BAHNAR)
        cls.tree = cls.bes.skeleton.tree

    def test_tree_facts(self):
        tree = self.tree
        self.assertEqual(tree.name, 'kostra_new.bvh')
        self.assertAlmostEqual(tree.scale, 0.0096666, places=6)
        self.assertEqual(tree.channel_word & 0xFFFF, 0x3F)
        names = [b.name for b in tree.bones()]
        self.assertEqual(names[0], 'Hips')
        self.assertEqual(len(names), 26)
        self.assertEqual(names.count('End_Site'), 5)
        hips = tree.roots[0]
        self.assertEqual([c.name for c in hips.bone_children], ['LeftHip', 'RightHip', 'Chest'])
        self.assertEqual(hips.channel_layout(), (0, [0, 1, 2, 6]))
        left_hip = hips.bone_children[0]
        self.assertEqual(left_hip.channel_layout(), (28, [6]))

    def test_heads_match_accumulated_offsets(self):
        # matrix2 translation == sum of offset * scale along the chain
        for bone in self.tree.bones():
            acc = [0.0, 0.0, 0.0]
            b = bone
            while b is not None:
                acc = [a + o * self.tree.scale for a, o in zip(acc, b.offset)]
                b = b.parent
            for a, h in zip(acc, bone.head):
                self.assertAlmostEqual(a, h, places=4, msg=bone.name)

    def test_slots(self):
        slots = {b.name: b.slot for b in self.tree.bones() if b.name != 'End_Site'}
        self.assertEqual(slots['Hips'], 0)
        self.assertEqual(slots['Neck'], 0x16)
        self.assertEqual(slots['Weapon'], 0x19)
        ends = sorted(b.slot for b in self.tree.bones() if b.name == 'End_Site')
        self.assertEqual(ends, [5, 10, 16, 21, 24])
        self.assertEqual(slot_for_name('Something', None), 0x1B)

    def test_records_point_into_meshes(self):
        parts = {p.ordinal: p for p in self.bes.skeleton.bone_parts}
        total = 0
        for bone in self.tree.bones():
            for rec in bone.records:
                part = parts[rec.ordinal]
                mesh = part.meshes[rec.part]
                self.assertTrue(all(i < len(mesh.vertices) for i in rec.indices), bone.name)
                total += 1
        self.assertGreater(total, 500)

    def test_serialize_is_identity(self):
        raw = self.bes.skeleton.raw_iske_mesh_data
        self.assertEqual(serialize_skeleton(parse_skeleton(raw)), raw)

    def test_bes_rewrite_byte_identical(self):
        with open(_plugin.BAHNAR, 'rb') as f:
            original = f.read()
        self.assertEqual(rewrite(self.bes), original)


@unittest.skipUnless(character_files(), 'tests/CHARACTERS not present')
class AllCharactersTest(unittest.TestCase):

    def test_skeletons_round_trip(self):
        count = 0
        for path in character_files():
            bes = read_bes(path)
            if bes.skeleton is None or bes.skeleton.tree is None:
                continue
            raw = bes.skeleton.raw_iske_mesh_data
            self.assertEqual(serialize_skeleton(bes.skeleton.tree), raw, path)
            with open(path, 'rb') as f:
                self.assertEqual(rewrite(bes), f.read(), path)
            count += 1
        self.assertGreater(count, 50)


if __name__ == '__main__':
    unittest.main()
