# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
ISKE Bone Hierarchy Reconstruction

Reconstructs parent-child bone relationships from ISKE bone names.
Based on standard humanoid skeleton structure used in Vietcong.

Bone names discovered from IDA analysis of logs.dll (sub_1008F8D0).
"""

from typing import Optional, List, Dict

# =============================================================================
# Canonical bone index mapping — MATCHES ENGINE EXACTLY
# =============================================================================
# Verified two ways:
#   (1) Frida runtime dump on dev_editor.exe.
#   (2) IDA RE of logs.dll (2026-04-16) — sub_10107F60 line 25 stores
#       bone pointer at skelet+28 + 4*bone_info[+12], where bone_info[+12]
#       is the SEMANTIC SLOT ID assigned in sub_1008F8D0 (SKE_FindHips)
#       lines 252-371 by case-insensitive name compare against literals
#       "Hips", "Lefthip", "Leftknee", ..., "Head", "Weapon".
#
# BES per-vertex bone_indices[0..3] reference these slots DIRECTLY — no
# DFS order, no parent shift, no remapping. The slot table below IS the
# engine's name → slot mapping.
#
# Engine bone array layout (26 named slots + 2 overflow, idx 0-27):
#
#   0  Hips          (root, no length)
#   1-4  Left leg: LeftHip, LeftKnee, LeftAnkle, LFoot
#   5    End_Site (LFoot tip) → Blender: "LToeNub"
#   6-9  Right leg: RightHip, RightKnee, RightAnkle, RFoot
#   10   End_Site (RFoot tip) → Blender: "RToeNub"
#   11   Chest   (only ONE spine bone — NO Chest2 in engine)
#   12-15 Left arm: LeftCollar, LeftShoulder, LeftElbow, LeftWrist
#   16   End_Site (LeftWrist tip, fingers) → Blender: "LeftFingers"
#   17-20 Right arm: RightCollar, RightShoulder, RightElbow, RightWrist
#   21   End_Site (RightWrist tip, fingers) → Blender: "RightFingers"
#   22-23 Neck, Head
#   24   End_Site (Head tip) → Blender: "HeadTop"
#   25   Weapon  (parent = End_Site idx 21, i.e. RightFingers tip)
#
# STG animation bone indices reference the SAME canonical ordering (verified
# via A000 bone_indices = [0,1,2,3,4, 6,7,8,9, 11,12,13,14,15, 17,18,19,20,
# 22,23] — exactly the 20 rotated bones, skipping End_Sites).

BES_BONE_INDEX_TO_NAME = {
    0:  'Hips',
    1:  'LeftHip',
    2:  'LeftKnee',
    3:  'LeftAnkle',
    4:  'LFoot',
    5:  'LToeNub',        # engine: End_Site
    6:  'RightHip',
    7:  'RightKnee',
    8:  'RightAnkle',
    9:  'RFoot',
    10: 'RToeNub',        # engine: End_Site
    11: 'Chest',
    12: 'LeftCollar',
    13: 'LeftShoulder',
    14: 'LeftElbow',
    15: 'LeftWrist',
    16: 'LeftFingers',    # engine: End_Site
    17: 'RightCollar',
    18: 'RightShoulder',
    19: 'RightElbow',
    20: 'RightWrist',
    21: 'RightFingers',   # engine: End_Site
    22: 'Neck',
    23: 'Head',
    24: 'HeadTop',        # engine: End_Site
    25: 'Weapon',
}

# STG indices are identical to engine/BES canonical — no remap needed.
# Kept for backwards compatibility (identity mapping).
BES_TO_STG_BONE_INDEX = {i: i for i in BES_BONE_INDEX_TO_NAME}
STG_TO_BES_BONE_INDEX = {v: k for k, v in BES_TO_STG_BONE_INDEX.items()}


# =============================================================================
# BES VERTEX WEIGHT INDICES (legacy table — empirically correct)
# =============================================================================
# BES v0005 per-vertex `bone_indices[4]` use this legacy mapping plus the
# asymmetric parent-shift in `bes_importer._create_bone_mesh_object`. The
# residual arm-junction tearing reported in earlier sessions was actually
# caused by missing IMPLICIT WEIGHT handling, not by the index mapping.
# After fixing implicit weight (D3DFVF_XYZBn convention: weight on
# bone_indices[N] = 1 - sum_explicit), the legacy mapping renders correctly.
# User confirmed 2026-04-17.
#
# Mapping rule:
#   idx in arm range (13–21): vg = bone_name (no shift)
#   idx outside arm range:    vg = ISKE_BONE_PARENTS[bone_name] (parent-shift)
#
# DO NOT switch to canonical-direct mapping. It was attempted three times in
# 2026-04-16/17 and consistently produces broken renders even with correct
# tip-bone positions and implicit weight handling. The IDA-RE'd engine slot
# table IS correct for the engine's runtime palette, but BES file vertex
# bone_indices use a slightly different convention with the phantom Chest2
# slot at idx 12 — likely a 3DS Max plugin export artifact.

BES_VERTEX_IDX_TO_NAME = {
    0:  'Hips',
    1:  'LeftHip',
    2:  'LeftKnee',
    3:  'LeftAnkle',
    4:  'LFoot',
    5:  'LToeNub',
    6:  'RightHip',
    7:  'RightKnee',
    8:  'RightAnkle',
    9:  'RFoot',
    10: 'RToeNub',
    11: 'Chest',
    12: 'Chest',          # phantom "Chest2" — 3DS Max export artifact
    13: 'LeftCollar',
    14: 'LeftShoulder',
    15: 'LeftElbow',
    16: 'LeftWrist',
    17: 'LeftFingers',
    18: 'RightCollar',
    19: 'RightShoulder',
    20: 'RightElbow',
    21: 'RightWrist',
    22: 'Neck',
    23: 'Head',
    24: 'HeadTop',
}

# Reverse: bone name -> BES vertex bone index
BES_BONE_NAME_TO_INDEX = {v: k for k, v in BES_BONE_INDEX_TO_NAME.items()}


def bes_bone_index_to_name(bes_index: int) -> Optional[str]:
    """Get bone name from BES vertex bone index.

    Args:
        bes_index: BES vertex bone index (0-24)

    Returns:
        Bone name or None if unknown
    """
    return BES_BONE_INDEX_TO_NAME.get(bes_index)


def bes_to_stg_bone_index(bes_index: int) -> Optional[int]:
    """Convert BES vertex bone index to STG animation bone index.

    Args:
        bes_index: BES vertex bone index (0-24)

    Returns:
        STG bone index (0-27) or None if no mapping
    """
    return BES_TO_STG_BONE_INDEX.get(bes_index)


def stg_to_bes_bone_index(stg_index: int) -> Optional[int]:
    """Convert STG animation bone index to BES vertex bone index.

    Args:
        stg_index: STG bone index (0-27)

    Returns:
        BES bone index (0-24) or None if no mapping (Nub bones without vertices)
    """
    return STG_TO_BES_BONE_INDEX.get(stg_index)


# =============================================================================
# ISKE bone hierarchy (parent-child relationships)
# =============================================================================

# Parent mapping: bone_name -> parent_name (None for root)
# VERIFIED via Frida runtime dump (HANDOFF_armature_dump.md).
# KEY CORRECTIONS vs previous version:
#   - NO Chest2. Engine has only Chest. Spine is Hips -> Chest -> (branches).
#   - Weapon's parent is RightFingers (the End_Site tip), not RightWrist.
ISKE_BONE_PARENTS = {
    'Hips': None,

    'LeftHip': 'Hips',
    'LeftKnee': 'LeftHip',
    'LeftAnkle': 'LeftKnee',
    'LFoot': 'LeftAnkle',
    'LToeNub': 'LFoot',

    'RightHip': 'Hips',
    'RightKnee': 'RightHip',
    'RightAnkle': 'RightKnee',
    'RFoot': 'RightAnkle',
    'RToeNub': 'RFoot',

    'Chest': 'Hips',

    'LeftCollar': 'Chest',
    'LeftShoulder': 'LeftCollar',
    'LeftElbow': 'LeftShoulder',
    'LeftWrist': 'LeftElbow',
    'LeftFingers': 'LeftWrist',

    'RightCollar': 'Chest',
    'RightShoulder': 'RightCollar',
    'RightElbow': 'RightShoulder',
    'RightWrist': 'RightElbow',
    'RightFingers': 'RightWrist',

    'Neck': 'Chest',
    'Head': 'Neck',
    'HeadTop': 'Head',

    'Weapon': 'RightFingers',
}


def get_bone_parent(bone_name: str) -> Optional[str]:
    """Get parent bone name for ISKE bone.

    Args:
        bone_name: Name of the bone

    Returns:
        Parent bone name, or None if root or unknown
    """
    return ISKE_BONE_PARENTS.get(bone_name)


def build_bone_hierarchy(bone_names: List[str]) -> Dict[Optional[str], List[str]]:
    """Build hierarchy dict from list of bone names.

    Args:
        bone_names: List of bone names found in file

    Returns:
        Dict mapping parent -> [children]
        Key None contains root bones
    """
    hierarchy: Dict[Optional[str], List[str]] = {}
    for name in bone_names:
        parent = get_bone_parent(name)
        if parent not in hierarchy:
            hierarchy[parent] = []
        hierarchy[parent].append(name)
    return hierarchy


def get_root_bones(bone_names: List[str]) -> List[str]:
    """Get bones that have no parent (roots).

    Args:
        bone_names: List of bone names

    Returns:
        List of root bone names
    """
    roots = []
    for name in bone_names:
        if get_bone_parent(name) is None:
            roots.append(name)
    return roots


def get_bone_chain(bone_name: str) -> List[str]:
    """Get full bone chain from root to this bone.

    Args:
        bone_name: Name of the target bone

    Returns:
        List of bone names from root to target (inclusive)
    """
    chain = []
    current = bone_name
    while current is not None:
        chain.append(current)
        current = get_bone_parent(current)
    chain.reverse()
    return chain


def is_known_bone(bone_name: str) -> bool:
    """Check if bone name is in the known ISKE hierarchy.

    Args:
        bone_name: Name to check

    Returns:
        True if bone name is recognized
    """
    return bone_name in ISKE_BONE_PARENTS
