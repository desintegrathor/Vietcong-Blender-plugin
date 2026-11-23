# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Importer

Imports Vietcong STG animation files into Blender.
"""

import bpy
import math
from mathutils import Quaternion, Vector, Euler
from typing import Optional, Dict, List

from ..core.stg_parser import read_stg_file, STGAnimation, STGBoneTrack
from ..core.sto_parser import read_sto_file, STOAnimation
from ..core.anim_math import (
    DEFAULT_SKELETON_SCALE, engine_to_armature_quat, local_to_pose_basis,
    quat_conj, quat_rotate, stream_to_skeleton_position,
)


def import_stg(context, filepath: str, armature: bpy.types.Object = None, **options) -> set:
    """Import an STG animation file into Blender.

    Args:
        context: Blender context
        filepath: Path to STG file
        armature: Target armature object (optional, auto-detect if None)
        **options: Import options

    Returns:
        {'FINISHED'} on success, {'CANCELLED'} on failure
    """
    try:
        # Parse STG file
        stg_anim = read_stg_file(filepath)

        # Find target armature
        if armature is None:
            armature = find_armature(context)

        if armature is None:
            print("STG Import Error: No armature found")
            return {'CANCELLED'}

        # Create importer instance
        importer = STGImporter(context, stg_anim, armature, options)
        importer.import_animation()

        # Try to load matching STO file
        sto_path = filepath.replace('.STG', '.STO').replace('.stg', '.sto')
        try:
            sto_anim = read_sto_file(sto_path)
            importer.import_events(sto_anim)
        except FileNotFoundError:
            pass  # STO file is optional

        return {'FINISHED'}

    except Exception as e:
        print(f"STG Import Error: {e}")
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


def set_scene_fps(scene, fps: float):
    """Set scene.render.fps / fps_base so that their ratio equals fps."""
    if fps <= 0:
        return
    nearest = round(fps)
    if nearest >= 1 and abs(fps - nearest) < 1e-3:
        scene.render.fps = int(nearest)
        scene.render.fps_base = 1.0
    else:
        scene.render.fps = int(math.ceil(fps))
        scene.render.fps_base = scene.render.fps / fps


def find_armature(context) -> Optional[bpy.types.Object]:
    """Find armature in scene.

    Priority:
    1. Selected armature
    2. Active object if armature
    3. First armature in scene

    Args:
        context: Blender context

    Returns:
        Armature object or None
    """
    # Check selection first
    for obj in context.selected_objects:
        if obj.type == 'ARMATURE':
            return obj

    # Check active object
    if context.active_object and context.active_object.type == 'ARMATURE':
        return context.active_object

    # Find first armature in scene
    for obj in context.scene.objects:
        if obj.type == 'ARMATURE':
            return obj

    return None


class STGImporter:
    """STG to Blender animation importer."""

    # Bone name mapping from STG index to skeleton bone names
    # Primary names match ISKE bone names from BES files
    # Alternative names for other skeleton types (3DS Max Biped, etc.)
    # Format: index -> (primary_name, [alternative_names])
    BONE_INDEX_MAP = {
        0: ('Hips', ['pelvis', 'Root', 'Bip01']),
        1: ('LeftHip', ['L_thigh', 'Bip01 L Thigh']),
        2: ('LeftKnee', ['L_calf', 'Bip01 L Calf']),
        3: ('LeftAnkle', ['L_foot', 'LFoot', 'Bip01 L Foot']),
        4: ('LFoot', ['L_toe0', 'LToe', 'Bip01 L Toe0']),
        5: ('L_toe0Nub', ['LToeNub']),
        6: ('RightHip', ['R_thigh', 'Bip01 R Thigh']),
        7: ('RightKnee', ['R_calf', 'Bip01 R Calf']),
        8: ('RightAnkle', ['R_foot', 'RFoot', 'Bip01 R Foot']),
        9: ('RFoot', ['R_toe0', 'RToe', 'Bip01 R Toe0']),
        10: ('R_toe0Nub', ['RToeNub']),
        11: ('Chest', ['spine', 'Bip01 Spine']),
        12: ('htZ', ['spine1', 'Chest2', 'Bip01 Spine1']),
        13: ('Neck', ['neck', 'Bip01 Neck']),
        14: ('Head', ['head', 'Bip01 Head']),
        15: ('HeadTop', ['headNub', 'HeadNub']),
        16: ('LeftCollar', ['L_clavicle', 'Bip01 L Clavicle']),
        17: ('LeftShoulder', ['L_upper_arm', 'Bip01 L UpperArm']),
        18: ('LeftElbow', ['L_forearm', 'Bip01 L Forearm']),
        19: ('LeftWrist', ['L_hand', 'Bip01 L Hand']),
        20: ('LeftFingers', ['L_finger0', 'Bip01 L Finger0']),
        21: ('L_finger0Nub', ['LeftFingersNub']),
        22: ('RightCollar', ['R_clavicle', 'Bip01 R Clavicle']),
        23: ('RightShoulder', ['R_upper_arm', 'Bip01 R UpperArm']),
        24: ('RightElbow', ['R_forearm', 'Bip01 R Forearm']),
        25: ('RightWrist', ['R_hand', 'Bip01 R Hand']),
        26: ('RightFingers', ['R_finger0', 'Bip01 R Finger0']),
        27: ('R_finger0Nub', ['RightFingersNub']),
    }

    def __init__(self, context, stg_anim: STGAnimation, armature: bpy.types.Object, options: dict):
        """Initialize importer.

        Args:
            context: Blender context
            stg_anim: Parsed STG animation
            armature: Target armature
            options: Import options
        """
        self.context = context
        self.stg_anim = stg_anim
        self.armature = armature
        self.options = options

    def import_animation(self):
        """Import animation data to armature."""
        import os

        # Get animation name from filename
        anim_name = os.path.splitext(os.path.basename(self.stg_anim.filename))[0]

        # Create or get action
        action = bpy.data.actions.new(name=anim_name)
        self.armature.animation_data_create()
        self.armature.animation_data.action = action

        # Set scene FPS from the STG header (+0x08 is frames per second).
        # Non-integer rates (12.5) use fps_base; the exact value is kept on the
        # action for re-export.
        set_scene_fps(self.context.scene, self.stg_anim.fps)
        action['bes_stg_fps'] = float(self.stg_anim.fps)

        # Set frame range
        self.context.scene.frame_start = 0
        self.context.scene.frame_end = self.stg_anim.frame_count - 1

        # Import each bone track (a later entry for the same bone replaces an
        # earlier one, like the engine blend at weight 1)
        for track in self.stg_anim.bone_tracks:
            # Find matching bone in armature
            pose_bone = self._find_pose_bone_for_index(track.bone_index)
            if pose_bone is None:
                print(f"Warning: No bone found for index {track.bone_index}")
                continue

            # Import position keyframes (engine: offset added to the bind offset)
            if track.has_position and track.positions:
                self._import_position_track(pose_bone, track.positions, action)

            # Import rotation keyframes
            if track.has_rotation and track.rotations:
                self._import_rotation_track(pose_bone, track.rotations, action)

    def _build_bone_mapping(self) -> Dict[int, str]:
        """Build mapping from bone index to bone name.

        Returns:
            Dict mapping bone index to name
        """
        mapping = {}

        # Use armature bone names if available
        for bone in self.armature.data.bones:
            # Try to match by common naming patterns
            name_lower = bone.name.lower()

            for idx, std_name in self.BONE_INDEX_MAP.items():
                if std_name.lower() in name_lower or name_lower == std_name.lower():
                    mapping[idx] = bone.name
                    break

        # Fall back to standard mapping for unmapped bones
        for idx, name in self.BONE_INDEX_MAP.items():
            if idx not in mapping:
                if name in self.armature.data.bones:
                    mapping[idx] = name

        return mapping

    def _get_bone_names(self, bone_index: int) -> List[str]:
        """Get all possible bone names for an index.

        Args:
            bone_index: STG bone index

        Returns:
            List of bone names (primary + aliases), or empty list
        """
        entry = self.BONE_INDEX_MAP.get(bone_index)
        if entry is None:
            return []
        primary, aliases = entry
        return [primary] + aliases

    def _find_pose_bone_for_index(self, bone_index: int) -> Optional[bpy.types.PoseBone]:
        """Find pose bone by bone index, trying all name aliases.

        Args:
            bone_index: STG bone index

        Returns:
            Pose bone or None
        """
        names = self._get_bone_names(bone_index)

        for name in names:
            # Exact match
            if name in self.armature.pose.bones:
                return self.armature.pose.bones[name]

            # Case-insensitive match
            name_lower = name.lower()
            for pb in self.armature.pose.bones:
                if pb.name.lower() == name_lower:
                    return pb

        # Fuzzy partial match as last resort
        for name in names:
            name_lower = name.lower()
            for pb in self.armature.pose.bones:
                if name_lower in pb.name.lower() or pb.name.lower() in name_lower:
                    return pb

        return None

    def _rest_quaternion(self, pose_bone) -> tuple:
        """Armature-space rest rotation of a bone as (w, x, y, z)."""
        q = self.armature.data.bones[pose_bone.name].matrix_local.to_quaternion()
        return (q.w, q.x, q.y, q.z)

    def _skeleton_scale(self) -> float:
        return float(self.armature.get('bes_skeleton_scale', DEFAULT_SKELETON_SCALE))

    def _import_position_track(self, pose_bone: bpy.types.PoseBone,
                               positions: List[tuple], action: bpy.types.Action):
        """Import position keyframes.

        The engine (PoseNode::Evaluate 0x10105ea0) adds the stream triplet,
        mapped from BVH Y-up to the skeleton as (x, -z, y), to the bind offset of
        the node. Blender pose location is that offset in the bone rest frame.

        Args:
            pose_bone: Target pose bone
            positions: List of raw STG (x, y, z) triplets
            action: Blender action
        """
        data_path = f'pose.bones["{pose_bone.name}"].location'
        rest_q = self._rest_quaternion(pose_bone)
        inv_rest = quat_conj(rest_q)
        scale = self._skeleton_scale()

        values = [quat_rotate(inv_rest, stream_to_skeleton_position(pos, scale))
                  for pos in positions]

        for i in range(3):
            # Find or create F-curve (avoid duplicates)
            fcurve = action.fcurves.find(data_path=data_path, index=i)
            if not fcurve:
                fcurve = action.fcurves.new(data_path=data_path, index=i)

            for frame, value in enumerate(values):
                keyframe = fcurve.keyframe_points.insert(frame, value[i])
                keyframe.interpolation = 'LINEAR'

    def _import_rotation_track(self, pose_bone: bpy.types.PoseBone,
                               rotations: List[tuple], action: bpy.types.Action):
        """Import rotation keyframes.

        Engine quaternions are local rotations in skeleton axes with the
        engine convention; they are converted to the Blender pose basis
        through the rest orientation of the bone (core/anim_math.py).

        Args:
            pose_bone: Target pose bone
            rotations: List of (w, x, y, z) engine quaternions
            action: Blender action
        """
        # Set rotation mode to quaternion
        pose_bone.rotation_mode = 'QUATERNION'

        data_path = f'pose.bones["{pose_bone.name}"].rotation_quaternion'
        rest_q = self._rest_quaternion(pose_bone)

        values = []
        previous = None
        for rot in rotations:
            q = local_to_pose_basis(engine_to_armature_quat(rot), rest_q)
            # Keep the sign continuous so Blender's linear curves do not flip
            if previous is not None and sum(a * b for a, b in zip(q, previous)) < 0.0:
                q = tuple(-c for c in q)
            values.append(q)
            previous = q

        # Create F-curves for W, X, Y, Z
        for i in range(4):
            # Find or create F-curve (avoid duplicates)
            fcurve = action.fcurves.find(data_path=data_path, index=i)
            if not fcurve:
                fcurve = action.fcurves.new(data_path=data_path, index=i)

            for frame, value in enumerate(values):
                keyframe = fcurve.keyframe_points.insert(frame, value[i])
                keyframe.interpolation = 'LINEAR'

    def import_events(self, sto_anim: STOAnimation):
        """Import animation events as markers.

        Args:
            sto_anim: Parsed STO animation events
        """
        action = self.armature.animation_data.action
        if action is None:
            return

        # Clear existing markers (Blender 4.x compatible)
        while len(action.pose_markers) > 0:
            action.pose_markers.remove(action.pose_markers[0])

        # Add markers for each event
        for event in sto_anim.events:
            # Calculate frame from time
            frame = int(round(event.time * self.stg_anim.fps))

            # Create pose marker
            marker = action.pose_markers.new(event.name)
            marker.frame = frame


def register():
    """Register operator."""
    pass


def unregister():
    """Unregister operator."""
    pass
