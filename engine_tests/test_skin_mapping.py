"""Skin weights: FVF palette slots vs. 0x52 skin records (no Blender)."""

import unittest

import _plugin
from vietcong_bes.core.bes_reader import BESReader
from vietcong_bes.core.bes_types import BESBoneVertex
from vietcong_bes.core.skeleton_format import (
    deforming_bone, encode_fvf_influences, fvf_influences, object_vertex_weights,
    skin_slot_for_group,
)


@unittest.skipUnless(_plugin.BAHNAR, 'BAHNAR character not present in tests/')
class SkinMappingTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with BESReader(_plugin.BAHNAR) as reader:
            cls.bes = reader.read()
        cls.tree = cls.bes.skeleton.tree
        cls.by_slot = cls.tree.bones_by_slot()

    def test_fvf_matches_records(self):
        """Palette slot s deforms with parent(bone(s)); the records say the same."""
        checked = 0
        for part_obj in self.bes.skeleton.bone_parts:
            from_records = object_vertex_weights(self.tree, part_obj.ordinal)
            for part, mesh in enumerate(part_obj.meshes):
                if not mesh.vertices or not isinstance(mesh.vertices[0], BESBoneVertex):
                    continue
                for vi, vert in enumerate(mesh.vertices):
                    expected = {}
                    for slot, w in fvf_influences(vert.weights, vert.bone_indices):
                        key = id(deforming_bone(self.by_slot[slot]))
                        expected[key] = expected.get(key, 0.0) + w
                    got = from_records.get(part, {}).get(vi, {})
                    self.assertEqual(set(expected), set(got), (part_obj.name, part, vi))
                    for key, w in expected.items():
                        self.assertAlmostEqual(w, got[key], places=5)
                    checked += 1
        self.assertGreater(checked, 5000)

    def test_implicit_weight_and_slot_zero(self):
        # [0.5] with indices [13, 14] -> two influences of 0.5 each
        self.assertEqual(fvf_influences([0.5], [13, 14, 0, 0]), [(13, 0.5), (14, 0.5)])
        # slot 0 (Hips) with weight 1 is kept
        self.assertEqual(fvf_influences([1.0], [0, 0, 0, 0]), [(0, 1.0)])
        self.assertEqual(encode_fvf_influences([(13, 0.5), (14, 0.5)], 1), ([0.5], [13, 14, 0, 0]))

    def test_fvf_round_trip(self):
        for part_obj in self.bes.skeleton.bone_parts:
            for mesh in part_obj.meshes:
                for vert in mesh.vertices:
                    if not isinstance(vert, BESBoneVertex):
                        break
                    inf = fvf_influences(vert.weights, vert.bone_indices)
                    w, i = encode_fvf_influences(inf, len(vert.weights))
                    self.assertEqual(fvf_influences(w, i), inf)

    def test_group_slots(self):
        names = {b.name: b for b in self.tree.bones() if b.name != 'End_Site'}
        self.assertEqual(skin_slot_for_group(names['Hips']).name, 'Chest')
        self.assertEqual(skin_slot_for_group(names['Chest']).name, 'Neck')
        self.assertEqual(skin_slot_for_group(names['LeftHip']).name, 'LeftKnee')
        self.assertIsNone(skin_slot_for_group(names['Weapon']))


if __name__ == '__main__':
    unittest.main()
