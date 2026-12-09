# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""The level's own light: the world sector's ambient and sun, as the editor keeps them in the scene file (.sco).

The engine lights a face that has no lightmap with exactly ambient + sun x cos(angle to the sun), per colour,
straight onto the screen (as measured on in-game screenshots), and a baked face shows
exactly its lightmap when its engine light is held at plain white. So a bake can match the level: its sky and sun
are set until a face in the open comes out as the engine would light it.

Where the values are in a .sco, counted from the end of the sector's name '! World sector !' (16 bytes; the same
in every scene file looked at): +96 ambient r, g, b; +112 the way the sun's light travels, x, y, z (z up, as in
the models); +124 the sun's r, g, b; +140 fog r, g, b; +152 fog start and end. All 4-byte floats.
"""
import math
import struct

# What the editor's new-scene wizard gives a level: grey ambient 0.3, a grey sun 0.6 from the south-west, 35 up
NEW_SCENE = ((0.3, 0.3, 0.3), (0.577, 0.577, -0.577), (0.6, 0.6, 0.6))
_NAME = b'! World sector !'


def read_sector_light(sco_path):
    """(ambient rgb, sun travel xyz, sun rgb) of a scene file's world sector; ValueError if it does not read."""
    with open(sco_path, 'rb') as f:
        data = f.read()
    i = data.find(_NAME)
    if i < 0:
        raise ValueError(f'{sco_path}: no world sector')
    amb, travel, sun = (struct.unpack_from('<3f', data, i + len(_NAME) + k) for k in (96, 112, 124))
    if not 0.98 < math.sqrt(sum(c * c for c in travel)) < 1.02 or not all(0.0 <= c <= 2.0 for c in amb + sun):
        raise ValueError(f'{sco_path}: the world sector does not read as expected: {amb} {travel} {sun}')
    return amb, travel, sun


def engine_light(normal, amb, travel, sun):
    """The engine's light on an unbaked face facing `normal` (a unit vector): ambient + sun x cos, per colour."""
    length = math.sqrt(sum(c * c for c in travel))
    cos = max(0.0, -sum(n * t for n, t in zip(normal, travel)) / length)
    return tuple(a + s * cos for a, s in zip(amb, sun))
