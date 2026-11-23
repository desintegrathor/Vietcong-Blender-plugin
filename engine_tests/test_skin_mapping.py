"""Skin weights: FVF palette slots vs. 0x52 skin records (no Blender)."""

import unittest

import _plugin
from vietcong_bes.core.bes_reader import BESReader
from vietcong_bes.core.bes_types import BESBoneVertex
from vietcong_bes.core.skeleton_format import (
    default_channels, deforming_bone, encode_fvf_influences, fvf_influences,
    object_vertex_weights, parse_skeleton, rebuild_skin_records, serialize_skeleton,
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

    def test_records_rebuilt_from_vertex_weights(self):
        """Regenerating every record from per-vertex weights (FVF palette data,
        the CPU-only records for plain meshes) reproduces the records.

        Not byte-identical: the shipped exporter stored e.g. 1/3 in the record
        while the FVF keeps 2/3 and the implicit 1 - 2/3 differs by one ulp."""
        tree = parse_skeleton(self.bes.skeleton.raw_iske_mesh_data)
        by_slot = tree.bones_by_slot()
        plain = {}
        for bone in tree.bones():
            for rec in bone.records:
                if not rec.hardware:
                    plain.setdefault((rec.ordinal, rec.part), []).append((bone, rec))
        influences = []
        for part_obj in self.bes.skeleton.bone_parts:
            for part, mesh in enumerate(part_obj.meshes):
                key = (part_obj.ordinal, part)
                if mesh.vertices and isinstance(mesh.vertices[0], BESBoneVertex):
                    for vi, vert in enumerate(mesh.vertices):
                        for slot, w in fvf_influences(vert.weights, vert.bone_indices):
                            influences.append((key[0], key[1], vi, by_slot[slot], w, True))
                for bone, rec in plain.get(key, []):
                    for vi, w in zip(rec.indices, rec.weights):
                        influences.append((key[0], key[1], vi, bone, w, False))
        rebuild_skin_records(tree, influences)
        original = parse_skeleton(self.bes.skeleton.raw_iske_mesh_data)
        for new, old in zip(tree.bones(), original.bones()):
            self.assertEqual(len(new.records), len(old.records), old.name)
            # (record order is not significant; the shipped files put the
            # CPU-only head records first in some bones)
            key = lambda r: (r.ordinal, r.part)
            for a, b in zip(sorted(new.records, key=key), sorted(old.records, key=key)):
                self.assertEqual((a.ordinal, a.part, a.hardware, a.indices),
                                 (b.ordinal, b.part, b.hardware, b.indices), old.name)
                for x, y in zip(a.weights, b.weights):
                    self.assertAlmostEqual(x, y, places=6)
        self.assertEqual(len(serialize_skeleton(tree)), len(self.bes.skeleton.raw_iske_mesh_data))

    def test_default_channels_match_shipped_numbering(self):
        tree = parse_skeleton(self.bes.skeleton.raw_iske_mesh_data)
        bones = list(tree.bones())
        original = [list(b.channels) for b in bones]
        default_channels(bones)
        self.assertEqual([b.channels for b in bones], original)


if __name__ == '__main__':
    unittest.main()
