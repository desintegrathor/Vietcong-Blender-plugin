# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
Shader IDs the game draws a material with.

pd3d8 CreateFrame (0x1000b1e0) sums one bit per texture layer of a mesh
part's material: lightmap +1, diffuse #2 (structure) +2, environment #1 +4,
environment #2 +8, overlay +0x10 (overlay multitexture +0x40 instead),
lightmap with engine lights +0x20. The part is drawn with
ini\\shaders2\\shader_<id>*.txt; FramePart::Render (0x1000ff30) skips parts
whose ID has no shader file, so any other combination is invisible in game.
No bpy dependency.
"""

from typing import Dict, Iterable, List, Optional

from .constants import PteroMatTexFlag, StdMatTexFlag

# IDs of the shader files the game ships (INI\SHADERS2)
SHIPPED_SHADER_IDS = frozenset({0, 1, 2, 3, 4, 5, 8, 16, 17, 18, 19, 32, 34, 36, 48, 50, 66, 67})

SHADER_LIGHTMAP = 0x01
SHADER_STRUCTURE = 0x02
SHADER_ENV1 = 0x04
SHADER_ENV2 = 0x08
SHADER_OVERLAY = 0x10
SHADER_LIGHTMAP_ENGINE = 0x20
SHADER_OVERLAY_MULTI = 0x40

_LAYER_NAMES = (
    (SHADER_LIGHTMAP, 'LightMap'),
    (SHADER_STRUCTURE, 'Multitexture (dif2)'),
    (SHADER_ENV1, 'Environment #1'),
    (SHADER_ENV2, 'Environment #2'),
    (SHADER_OVERLAY, 'Overlay'),
    (SHADER_LIGHTMAP_ENGINE, 'LightMap Engine Lights'),
    (SHADER_OVERLAY_MULTI, 'Overlay Multitexture'),
)


def pteromat_shader_id(texture_flags: int, coord_words: Iterable[int] = ()) -> int:
    """Shader ID of a PteroMat from its texture-type word (+4) and its
    textures' coordinate words.

    The overlay is a multitexture overlay when 0x800000 is set in the type
    word (the loader then counts it as an overlay) or in the overlay
    record's coordinate word (pd3d8 tests the material's +0x60 word, the
    overlay record's coordinate word).
    """
    flags = int(texture_flags)
    multi = bool(flags & PteroMatTexFlag.OVERLAY_MULTI) or any(
        int(c) & PteroMatTexFlag.OVERLAY_MULTI for c in coord_words)
    shader = 0
    if flags & PteroMatTexFlag.LIGHTMAP:
        shader += SHADER_LIGHTMAP
    if flags & PteroMatTexFlag.DIFFUSE_2:
        shader += SHADER_STRUCTURE
    if flags & PteroMatTexFlag.ENVIRONMENT_1:
        shader += SHADER_ENV1
    if flags & PteroMatTexFlag.ENVIRONMENT_2:
        shader += SHADER_ENV2
    if flags & (PteroMatTexFlag.DIFFUSE_3 | PteroMatTexFlag.OVERLAY_MULTI):
        shader += SHADER_OVERLAY_MULTI if multi else SHADER_OVERLAY
    if flags & PteroMatTexFlag.LIGHTMAP_ENGINE:
        shader += SHADER_LIGHTMAP_ENGINE
    return shader


def stdmat_shader_id(map_flags: int) -> int:
    """Shader ID of a Standard material from its map flags."""
    flags = int(map_flags)
    shader = 0
    if flags & StdMatTexFlag.STRUCTURE:
        shader += SHADER_STRUCTURE
    if flags & StdMatTexFlag.ENVIRONMENT_1:
        shader += SHADER_ENV1
    if flags & StdMatTexFlag.ENVIRONMENT_2:
        shader += SHADER_ENV2
    if flags & StdMatTexFlag.OVERLAY:
        shader += SHADER_OVERLAY
    return shader


def shader_layers(shader_id: int) -> List[str]:
    """Names of the layers in a shader ID."""
    return [name for bit, name in _LAYER_NAMES if shader_id & bit]


def describe_shader(shader_id: int) -> str:
    """'18 (Multitexture (dif2) + Overlay)'."""
    layers = shader_layers(shader_id)
    return f"{shader_id} ({' + '.join(layers) if layers else 'Diffuse only'})"


def shader_hint(shader_id: int) -> str:
    """Why a combination has no shader and which ones exist."""
    hints = []
    if shader_id & SHADER_LIGHTMAP and shader_id & SHADER_LIGHTMAP_ENGINE:
        hints.append("use either LightMap or LightMap Engine Lights, not both")
    if shader_id & SHADER_ENV1 and shader_id & (SHADER_STRUCTURE | SHADER_OVERLAY | SHADER_OVERLAY_MULTI):
        hints.append("Environment #1 cannot be combined with Multitexture/Overlay")
    if shader_id & SHADER_ENV1 and shader_id & SHADER_ENV2:
        hints.append("Environment #1 and #2 cannot be combined")
    if shader_id & SHADER_ENV2 and shader_id != SHADER_ENV2:
        hints.append("Environment #2 only works with Diffuse #1 alone")
    if shader_id & SHADER_OVERLAY_MULTI and not shader_id & SHADER_STRUCTURE:
        hints.append("Overlay Multitexture needs the Multitexture (dif2) layer")
    if shader_id & SHADER_OVERLAY_MULTI and shader_id & SHADER_LIGHTMAP_ENGINE:
        hints.append("Overlay Multitexture only works with plain LightMap")
    existing = ', '.join(describe_shader(i) for i in sorted(SHIPPED_SHADER_IDS))
    text = '; '.join(hints) + '. ' if hints else ''
    return f"{text}Existing combinations: {existing}"


def is_shipped(shader_id: int) -> bool:
    return shader_id in SHIPPED_SHADER_IDS
