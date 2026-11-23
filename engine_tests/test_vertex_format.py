"""Static vs. skinned vertex detection by FVF flags (no Blender)."""

import os
import tempfile
import unittest

import _plugin
from vietcong_bes.core.bes_reader import BESReader
from vietcong_bes.core.bes_types import BESBoneVertex, BESVertex
from vietcong_bes.core.bes_writer import BESWriter
from vietcong_bes.core.chunk_parser import skeletal_weight_count


def meshes(node):
    for mesh in node.meshes:
        yield node, mesh
    for child in node.children:
        yield from meshes(child)


class FlagTest(unittest.TestCase):

    def test_flags(self):
        self.assertIsNone(skeletal_weight_count(0x212))   # XYZ|NORMAL|TEX2, 40 bytes
        self.assertIsNone(skeletal_weight_count(0x112))   # XYZ|NORMAL|TEX1
        self.assertEqual(skeletal_weight_count(0x1118), 1)  # XYZB2|UBYTE4
        self.assertEqual(skeletal_weight_count(0x111A), 2)  # XYZB3|UBYTE4


@unittest.skipUnless(_plugin.ARROYO, 'ARROYO.BES not present in tests/')
class ArroyoTest(unittest.TestCase):

    def test_two_uv_sets_are_static(self):
        with BESReader(_plugin.ARROYO) as reader:
            bes = reader.read()
        tex2 = [m for _n, m in meshes(bes.root_node) if m.flags == 0x212]
        self.assertTrue(tex2)
        for mesh in tex2:
            self.assertTrue(all(isinstance(v, BESVertex) for v in mesh.vertices))
            self.assertTrue(all(len(v.uvs) == 2 for v in mesh.vertices))
        self.assertFalse(any(isinstance(v, BESBoneVertex)
                             for _n, m in meshes(bes.root_node) for v in m.vertices))

    def test_rewrite_keeps_vertices(self):
        # (The whole file is not byte-identical: the writer orders the
        # properties/transform chunks of some nodes differently; unrelated.)
        with BESReader(_plugin.ARROYO) as reader:
            bes = reader.read()
        out = os.path.join(tempfile.mkdtemp(), 'arroyo.bes')
        with BESWriter(out) as writer:
            writer.write(bes)
        with BESReader(out) as reader:
            again = reader.read()
        before = [(m.flags, [(v.position, v.normal, v.uvs) for v in m.vertices])
                  for _n, m in meshes(bes.root_node)]
        after = [(m.flags, [(v.position, v.normal, v.uvs) for v in m.vertices])
                 for _n, m in meshes(again.root_node)]
        self.assertEqual(before, after)


if __name__ == '__main__':
    unittest.main()
