# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
Which Blender bone is which entry of an old-format (STGI) animation.

An STGI frame is one BVH frame: the root position, then one Euler triplet per
animated bone. logs.dll 0x101078d0 numbers those entries 0, 1, 2, ... and
the BES skeleton gives every bone its BVH channel numbers (chunk 0x52), so
entry i is the bone whose rotation channels come i-th (the root first).
HANDS_US.BES: 49 bones, 39 with channels, 120 values per frame.

A skeleton the BES exporter builds itself (armature not imported, or changed
since) is numbered by default_channels() in core/skeleton_format.py: the
first root, then every bone with children in depth-first order, End_Site and
Weapon left out. bvh_bone_order() follows the same rule, so an animation
exported from such an armature fits the .bes exported from it.

bind_rotations() reads the bind pose of the imported skeleton (matrix1 /
matrix2 of each bone), which the STG importer and exporter need for the
hands and the animals (core/anim_math.py engine_to_bind_relative).
"""

import base64
import json
import struct
from typing import Dict, List, Tuple

from ..core.anim_math import matrix3_to_quat
from ..core.skeleton_format import OTHER_SLOT, parse_skeleton, slot_for_name


def _bes_name(bone) -> str:
    return bone.get('bes_name', bone.name.split('.')[0])


def _imported_skeleton_kept(armature) -> bool:
    """True when the BES exporter would write the imported skeleton (and its
    channel numbers) again: the same bones as at import, all still there."""
    bones = armature.data.bones
    if not armature.get('bes_raw_iske_mesh_data'):
        return False
    try:
        names = json.loads(armature.get('bes_bone_order', '[]'))
    except (TypeError, ValueError):
        return False
    return (len(names) == len(bones) and all(n in bones for n in names)
            and all('bes_channels' in b for b in bones))


def bvh_bone_order(armature) -> List[str]:
    """Blender bone names of the STGI entries 0, 1, 2, ... of this armature."""
    bones = armature.data.bones
    if _imported_skeleton_kept(armature):
        keyed = []
        for bone in bones:
            channels = [c & 0xFFFF for c in bone['bes_channels']]
            rotation = [c for c in channels[3:] if c]
            if rotation:
                keyed.append((min(rotation), bone.name))
        return [name for _first, name in sorted(keyed)]

    order: List[str] = []

    def visit(bone, is_first_root):
        if is_first_root or (bone.children and _bes_name(bone) not in ('End_Site', 'Weapon')):
            order.append(bone.name)
        for child in bone.children:
            visit(child, False)

    first = True
    for bone in bones:
        if bone.parent is None:
            visit(bone, first)
            first = False
    return order


def bind_rotations(armature) -> Dict[str, Tuple[tuple, tuple]]:
    """{Blender bone name: (bind local, parent's world bind)} as engine
    quaternions, from matrix1 / matrix2 of the imported skeleton (see
    core/anim_math.py engine_to_bind_relative). Empty when the BES exporter
    would build a new skeleton, whose matrices are identity."""
    if not _imported_skeleton_kept(armature):
        return {}
    try:
        tree = parse_skeleton(base64.b64decode(armature['bes_raw_iske_mesh_data'].encode('ascii')))
        names = json.loads(armature['bes_bone_order'])
    except (ValueError, KeyError, struct.error):
        return {}
    bones = list(tree.bones())
    if len(bones) != len(names):
        return {}
    return {name: (matrix3_to_quat(b.matrix1), matrix3_to_quat(b.matrix2))
            for b, name in zip(bones, names)}


def has_named_slots(armature) -> bool:
    """True when some bone has a named engine slot (Hips, Chest, ...): the
    skeleton of a character, animated by new-format STG files. The hands and
    the animals have none, and only STGI files can address their bones."""
    for bone in armature.data.bones:
        if 'bes_slot' in bone:
            if int(bone['bes_slot']) != OTHER_SLOT:
                return True
            continue
        parent_slot = None
        if bone.parent is not None:
            parent_slot = slot_for_name(_bes_name(bone.parent), None)
        if slot_for_name(_bes_name(bone), parent_slot) != OTHER_SLOT:
            return True
    return False
