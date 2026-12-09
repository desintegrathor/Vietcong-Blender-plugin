# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
UV sets of BES vertices and the Blender UV maps they map to.

A PteroMat vertex carries one UV set per texture group in PTEROMAT_UV_ORDER
(Ground, Overlay, Multitexture, Environment, LightMap). The importer names
the Blender UV maps after these groups and the exporter writes them back in
the same order. No bpy dependency.
"""

from typing import List

from .constants import PteroMatTexFlag

MAIN_UV = 'UVMap'
OVERLAY_UV = 'Overlay'
MULTI_UV = 'Multi'
ENVIRONMENT_UV = 'Environment'
LIGHTMAP_UV = 'LightMap'

# (flags of the group, default UV map name), in vertex order
PTEROMAT_UV_GROUPS = (
    (PteroMatTexFlag.DIFFUSE_1, MAIN_UV),
    (PteroMatTexFlag.DIFFUSE_3 | PteroMatTexFlag.OVERLAY_MULTI, OVERLAY_UV),
    (PteroMatTexFlag.DIFFUSE_2, MULTI_UV),
    (PteroMatTexFlag.ENVIRONMENT_1, ENVIRONMENT_UV),
    (PteroMatTexFlag.LIGHTMAP | PteroMatTexFlag.LIGHTMAP_ENGINE, LIGHTMAP_UV),
)


def pteromat_uv_names(texture_flags: int) -> List[str]:
    """UV map names of a PteroMat's UV sets, in vertex order."""
    return [name for flags, name in PTEROMAT_UV_GROUPS if texture_flags & flags]


def generic_uv_names(count: int) -> List[str]:
    """'UVMap', 'UV2', 'UV3', ... for materials without a known layout."""
    return [MAIN_UV] + [f'UV{i + 1}' for i in range(1, count)] if count > 0 else []


def uv_names_for(expected: List[str], count: int) -> List[str]:
    """Names for `count` UV sets: the expected layout when it fits, else generic names."""
    if count == len(expected):
        return list(expected)
    return generic_uv_names(count)
