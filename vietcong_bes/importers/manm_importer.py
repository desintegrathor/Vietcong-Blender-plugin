# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
MANM Animation Importer

Imports Vietcong MANM weapon animations into Blender.
MANM files animate individual weapon parts (trigger, magazine, bolt, etc.).
Automatically loads the matching MOVEMENT/*.STG file for hand animation.
Both are combined into a single Blender action.
"""

import bpy
import os
import math
from mathutils import Quaternion, Vector
from typing import Optional, List, Tuple

from ..core.manm_parser import read_manm_file, MANMAnimation
from ..core.stg_parser import read_stg_file, STGAnimation

# Bone index → Bip01 bone name mapping for FPV hands skeleton.
# Order matches the STGI old-format rotation slot order, which is the
# same as the bone appearance order in HANDS_US.BES.
FPV_BONE_INDEX_TO_NAME = {
    0: 'Bip01 Neck',
    1: 'Bip01 L Clavicle',
    2: 'Bip01 L UpperArm',
    3: 'Bip01 L Forearm',
    4: 'Bip01 L Hand',
    5: 'Bip01 L Finger0',
    6: 'Bip01 L Finger01',
    7: 'Bip01 L Finger02',
    8: 'Bip01 L Finger3',
    9: 'Bip01 L Finger11',
    10: 'Bip01 L Finger12',
    11: 'Bip01 L Finger13',
    12: 'Bip01 L Finger21',
    13: 'Bip01 L Finger22',
    14: 'Bip01 L Finger23',
    15: 'Bip01 L Finger31',
    16: 'Bip01 L Finger32',
    17: 'Bip01 L Finger4',
    18: 'Bip01 L Finger41',
    19: 'Bip01 L Finger42',
    20: 'Bip01 R Clavicle',
    21: 'Bip01 R UpperArm',
    22: 'Bip01 R Forearm',
    23: 'Bip01 R Hand',
    24: 'Bip01 R Finger0',
    25: 'Bip01 R Finger01',
    26: 'Bip01 R Finger02',
    27: 'Bip01 R Finger3',
    28: 'Bip01 R Finger11',
    29: 'Bip01 R Finger12',
    30: 'Bip01 R Finger13',
    31: 'Bip01 R Finger21',
    32: 'Bip01 R Finger22',
    33: 'Bip01 R Finger23',
    34: 'Bip01 R Finger31',
    35: 'Bip01 R Finger32',
    36: 'Bip01 R Finger4',
    37: 'Bip01 R Finger41',
    38: 'Bip01 R Finger42',
}


def import_manm(context, filepath: str, armature: bpy.types.Object = None) -> set:
    """Import a MANM animation file into Blender.

    Automatically finds and loads the matching MOVEMENT/*.STG file for
    hand animation. Both weapon part animation (MANM) and hand animation
    (STG) are combined into a single Blender action.

    Args:
        context: Blender context
        filepath: Path to MANM file
        armature: Target armature object (optional, auto-detect if None)

    Returns:
        {'FINISHED'} on success, {'CANCELLED'} on failure
    """
    try:
        manm_anim = read_manm_file(filepath)

        if armature is None:
            armature = _find_armature(context)

        if armature is None:
            print("MANM Import Error: No armature found")
            return {'CANCELLED'}

        # Find matching MOVEMENT STG for hand animation
        movement_stg = _find_matching_movement(filepath)

        # Create action and apply both animations
        anim_name = os.path.splitext(os.path.basename(filepath))[0]
        action = bpy.data.actions.new(name=anim_name)
        armature.animation_data_create()
        armature.animation_data.action = action

        # Apply MANM (weapon parts)
        max_frame_manm = _apply_manm_tracks(action, manm_anim, armature)

        # Apply MOVEMENT STG (hands)
        max_frame_stg = 0
        hand_status = 'no matching MOVEMENT STG'
        if movement_stg:
            try:
                stg_anim = read_stg_file(movement_stg)
                max_frame_stg = _apply_hand_tracks(context, action, stg_anim, armature)
                hand_status = f'{os.path.basename(movement_stg)}: {stg_anim.frame_count}fr, {stg_anim.fps:.0f}fps'
                print(f"[MANM] Loaded hand animation: {hand_status}")
            except Exception as e:
                hand_status = f'FAILED: {e}'
                print(f"[MANM] WARNING: Failed to load hand animation: {e}")
                import traceback
                traceback.print_exc()
        else:
            print(f"[MANM] No matching MOVEMENT STG found for hand animation")

        print(f"[MANM] Armature: {armature.name}, bones: {[b.name for b in armature.data.bones]}")
        print(f"[MANM] Hands: {hand_status}")

        # Set frame range and FPS
        max_frame = max(max_frame_manm, max_frame_stg)
        context.scene.frame_start = 0
        context.scene.frame_end = max(max_frame, 0)

        return {'FINISHED'}

    except Exception as e:
        print(f"MANM Import Error: {e}")
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


def _find_armature(context) -> Optional[bpy.types.Object]:
    """Find armature for weapon animation."""
    for obj in context.selected_objects:
        if obj.type == 'ARMATURE':
            return obj
        if obj.parent and obj.parent.type == 'ARMATURE':
            return obj.parent

    if context.active_object:
        if context.active_object.type == 'ARMATURE':
            return context.active_object
        if context.active_object.parent and context.active_object.parent.type == 'ARMATURE':
            return context.active_object.parent

    for obj in context.scene.objects:
        if obj.type == 'ARMATURE':
            if any(b.name.startswith('Bip01') for b in obj.data.bones):
                return obj

    for obj in context.scene.objects:
        if obj.type == 'ARMATURE':
            return obj

    return None


def _find_matching_movement(manm_filepath: str) -> Optional[str]:
    """Find the matching MOVEMENT/*.STG file for a MANM animation.

    MANM files are in WEAPONS/<weapon>/FPV/*.MANM.
    Matching MOVEMENT STGs are in WEAPONS/<weapon>/MOVEMENT/*.STG.

    Matching rules (by MANM filename pattern):
    - *SHOOT* → SHOOTING.STG
    - *RELOAD*LIE* → RELOAD_LIE.STG
    - *RELOAD* → RELOAD.STG
    - *TAKE*LIE* → TAKE_LIE.STG
    - *TAKE* → TAKE.STG
    - *CHANGE*MODE*DOWN* → CHANGE_MODE DOWN.STG
    - *CHANGE*MODE* → CHANGE_MODE.STG
    - fallback → MOVEMENT.STG or STATIV.STG
    """
    manm_dir = os.path.dirname(manm_filepath)
    weapon_dir = os.path.dirname(manm_dir)  # Up from FPV/ to weapon dir
    movement_dir = os.path.join(weapon_dir, 'MOVEMENT')

    if not os.path.isdir(movement_dir):
        return None

    manm_name = os.path.splitext(os.path.basename(manm_filepath))[0].upper()

    # Build mapping rules
    rules = [
        ('RELOAD', 'LIE', 'RELOAD_LIE.STG'),
        ('RELOAD', None, 'RELOAD.STG'),
        ('SHOOT', None, 'SHOOTING.STG'),
        ('TAKE', 'LIE', 'TAKE_LIE.STG'),
        ('TAKE', None, 'TAKE.STG'),
        ('CHANGE', 'DOWN', 'CHANGE_MODE DOWN.STG'),
        ('CHANGE', None, 'CHANGE_MODE.STG'),
        ('BORING', None, None),  # boring animations have their own STG in MOVEMENT
    ]

    # Available STG files (case-insensitive lookup)
    available = {}
    for f in os.listdir(movement_dir):
        if f.upper().endswith('.STG'):
            available[f.upper()] = os.path.join(movement_dir, f)

    # Try matching rules
    for keyword, sub_keyword, stg_name in rules:
        if keyword in manm_name:
            if sub_keyword and sub_keyword not in manm_name:
                continue
            if stg_name and stg_name.upper() in available:
                return available[stg_name.upper()]
            # Try matching by MANM base name (e.g. BORING1 → BORING1.STG)
            direct = manm_name + '.STG'
            if direct in available:
                return available[direct]
            break

    # Fallback: MOVEMENT.STG or STATIV.STG
    for fallback in ['MOVEMENT.STG', 'STATIV.STG']:
        if fallback in available:
            return available[fallback]

    return None


def _apply_manm_tracks(action: bpy.types.Action, manm_anim: MANMAnimation,
                        armature: bpy.types.Object) -> int:
    """Apply MANM weapon part tracks to action. Returns max frame index."""
    max_frame = 0
    mapped = 0
    unmapped = []

    for track in manm_anim.bone_tracks:
        pose_bone = None
        for pb in armature.pose.bones:
            if pb.name.lower() == track.name.lower():
                pose_bone = pb
                break

        if pose_bone is None:
            unmapped.append(track.name)
            continue

        mapped += 1
        pose_bone.rotation_mode = 'QUATERNION'

        # Position keyframes
        if track.positions:
            data_path = f'pose.bones["{pose_bone.name}"].location'
            fcs = [action.fcurve_ensure_for_datablock(armature, data_path, index=i)
                   for i in range(3)]
            for kf_idx, (x, y, z) in track.positions:
                for i, val in enumerate((x, y, z)):
                    kf = fcs[i].keyframe_points.insert(kf_idx, val)
                    kf.interpolation = 'LINEAR'
                max_frame = max(max_frame, kf_idx)

        # Rotation keyframes (quaternion)
        if track.rotations:
            data_path = f'pose.bones["{pose_bone.name}"].rotation_quaternion'
            fcs = [action.fcurve_ensure_for_datablock(armature, data_path, index=i)
                   for i in range(4)]
            prev_q = None
            for kf_idx, (qx, qy, qz, qw) in track.rotations:
                q = Quaternion((qw, qx, qy, qz))
                if prev_q is not None and q.dot(prev_q) < 0:
                    q = -q
                prev_q = q
                vals = (q.w, q.x, q.y, q.z)
                for i in range(4):
                    kf = fcs[i].keyframe_points.insert(kf_idx, vals[i])
                    kf.interpolation = 'LINEAR'
                max_frame = max(max_frame, kf_idx)

        # Scale keyframes
        if track.scales:
            data_path = f'pose.bones["{pose_bone.name}"].scale'
            fcs = [action.fcurve_ensure_for_datablock(armature, data_path, index=i)
                   for i in range(3)]
            for kf_idx, (sx, sy, sz) in track.scales:
                for i, val in enumerate((sx, sy, sz)):
                    kf = fcs[i].keyframe_points.insert(kf_idx, val)
                    kf.interpolation = 'LINEAR'
                max_frame = max(max_frame, kf_idx)

        print(f"[MANM] Weapon '{track.name}' -> '{pose_bone.name}': "
              f"{len(track.positions)}p {len(track.rotations)}r {len(track.scales)}s")

    if unmapped:
        print(f"[MANM] Unmapped weapon bones: {unmapped}")

    return max_frame


def _apply_hand_tracks(context, action: bpy.types.Action,
                        stg_anim: STGAnimation,
                        armature: bpy.types.Object) -> int:
    """Apply STGI hand animation tracks to action. Returns max frame index."""
    max_frame = stg_anim.frame_count - 1
    mapped = 0

    # Set scene FPS from hand animation
    if stg_anim.fps > 0:
        context.scene.render.fps = int(round(stg_anim.fps))
        context.scene.render.fps_base = 1.0

    for track in stg_anim.bone_tracks:
        bone_name = FPV_BONE_INDEX_TO_NAME.get(track.bone_index)
        if bone_name is None:
            continue

        pose_bone = armature.pose.bones.get(bone_name)
        if pose_bone is None:
            continue

        mapped += 1
        pose_bone.rotation_mode = 'QUATERNION'

        # Root bone (index 0) has position track
        if track.has_position and track.positions:
            data_path = f'pose.bones["{pose_bone.name}"].location'
            fcs = [action.fcurve_ensure_for_datablock(armature, data_path, index=i)
                   for i in range(3)]
            for frame, pos in enumerate(track.positions):
                for i, val in enumerate(pos):
                    kf = fcs[i].keyframe_points.insert(frame, val)
                    kf.interpolation = 'LINEAR'

        # Rotation tracks
        if track.has_rotation and track.rotations:
            data_path = f'pose.bones["{pose_bone.name}"].rotation_quaternion'
            fcs = [action.fcurve_ensure_for_datablock(armature, data_path, index=i)
                   for i in range(4)]
            prev_q = None
            for frame, quat in enumerate(track.rotations):
                q = Quaternion(quat)  # Already (W,X,Y,Z) from euler_to_quaternion
                if prev_q is not None and q.dot(prev_q) < 0:
                    q = -q
                prev_q = q
                vals = (q.w, q.x, q.y, q.z)
                for i in range(4):
                    kf = fcs[i].keyframe_points.insert(frame, vals[i])
                    kf.interpolation = 'LINEAR'

    print(f"[MANM] Hands: {mapped}/{len(FPV_BONE_INDEX_TO_NAME)} bones mapped")
    return max_frame
