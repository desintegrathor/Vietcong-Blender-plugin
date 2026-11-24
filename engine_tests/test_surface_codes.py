"""Collision (surface sound) material codes in BES materials (no Blender).

The game takes each face's collision material from its BES material and
stores the same 4 bytes in the COL.OCT face records (+0x34). Stock levels use
Standard materials named DK--, K---, Z--- etc.; a field of zeros or spaces
resolves to the default material, which has no surface sounds.
"""

import os
import tempfile
import unittest

import _plugin
from vietcong_bes.core.bes_reader import read_bes_file
from vietcong_bes.core.bes_types import BESPteroLayer, BESPteroMat
from vietcong_bes.core.bes_writer import BESWriter, write_bes_file
from vietcong_bes.core.surface_codes import (
    code_from_field, field_for_code, normalize_code, pteromat_bytes,
)
from vietcong_bes.utils.binary_utils import BinaryWriter


class CodeTest(unittest.TestCase):

    def test_code_from_stock_fields(self):
        # Fields seen in NVA_BASE TEREN.BES and its COL.OCT.
        self.assertEqual(code_from_field(b'DK--'), 'DK')
        self.assertEqual(code_from_field(b'DK__'), 'DK')
        self.assertEqual(code_from_field(b'K---'), 'K-')
        self.assertEqual(code_from_field(b'J-A\x00'), 'J-')
        self.assertEqual(code_from_field(b'X\x00R\x05'), 'X-')
        self.assertEqual(code_from_field(b'DK\x00\x1c'), 'DK')
        for name in (b'svah', b'PODL', b'Mate', b'#1 K', b'14 -', b'\x00\x00\x00\x00', b'    '):
            self.assertEqual(code_from_field(name), '', name)

    def test_field_for_code(self):
        # unchanged code keeps the original bytes
        self.assertEqual(field_for_code('DK', b'DK__'), b'DK__')
        self.assertEqual(field_for_code('J-', b'J-A\x00'), b'J-A\x00')
        # a new code is written as the stock files store it
        self.assertEqual(field_for_code('DK', b'svah'), b'DK--')
        self.assertEqual(field_for_code('K-', b'\x00\x00\x00\x00'), b'K---')
        self.assertEqual(field_for_code('KR', b'DK--'), b'KR--')
        # no code chosen: keep what is there
        self.assertEqual(field_for_code('- ', b'svah'), b'svah')
        self.assertEqual(field_for_code('', b'DK--'), b'DK--')

    def test_normalize(self):
        self.assertEqual(normalize_code('K'), 'K-')
        self.assertEqual(normalize_code('K '), 'K-')
        self.assertEqual(normalize_code('dk'), 'DK')

    def test_pteromat_bytes_are_nul_padded(self):
        self.assertEqual(pteromat_bytes(''), b'\x00\x00\x00\x00')
        self.assertEqual(pteromat_bytes('K'), b'K\x00\x00\x00')
        self.assertEqual(pteromat_bytes('DK'), b'DK\x00\x00')


class WriterTest(unittest.TestCase):

    def _material_payload(self, method, mat):
        out = BinaryWriter()
        method(out, mat)
        data = out.get_bytes()
        return data[8:]  # chunk type + size

    def test_pteromat_empty_code_is_not_spaces(self):
        writer = BESWriter.__new__(BESWriter)
        payload = self._material_payload(writer._write_pteromat_to_builder,
                                         BESPteroMat(name='new', collision_material=''))
        self.assertEqual(payload[8:12], b'\x00\x00\x00\x00')

    def test_pterolayer_raw_passthrough_with_surface_patch(self):
        writer = BESWriter.__new__(BESWriter)
        built = self._material_payload(writer._write_pterolayer_to_builder,
                                       BESPteroLayer(name='layer', surface='DK--'))
        self.assertEqual(built[4:8], b'DK--')
        same = self._material_payload(writer._write_pterolayer_to_builder,
                                      BESPteroLayer(name='x', surface='DK--', raw_chunk=built))
        self.assertEqual(same, built)
        patched = self._material_payload(writer._write_pterolayer_to_builder,
                                         BESPteroLayer(name='x', surface='KR--', raw_chunk=built))
        self.assertEqual(patched[4:8], b'KR--')
        self.assertEqual(patched[:4] + patched[8:], built[:4] + built[8:])


@unittest.skipUnless(_plugin.ARROYO, 'tests/ARROYO.BES not present')
class StockRoundtripTest(unittest.TestCase):

    def test_arroyo_material_fields_survive(self):
        original = read_bes_file(_plugin.ARROYO)
        out = os.path.join(tempfile.mkdtemp(), 'arroyo.bes')
        write_bes_file(out, original)
        again = read_bes_file(out)
        before = [m.unknown_field for m in original.materials]
        after = [m.unknown_field for m in again.materials]
        self.assertEqual(before, after)
        self.assertIn(b'DS--', before)
        self.assertIn(b'C---', before)


if __name__ == '__main__':
    unittest.main()
