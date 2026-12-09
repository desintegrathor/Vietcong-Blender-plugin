# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Importer

Imports Vietcong STG animation files into Blender.
"""

import bpy
import json
import math
from mathutils import Quaternion, Vector, Euler
from typing import Optional, Dict, List

from ..core.stg_parser import read_stg_file, STGAnimation, STGBoneTrack
from ..core.sto_parser import read_sto_file, STOAnimation
from ..core.skeleton_format import OTHER_SLOT, channel_layout, slot_for_name
from ..core.anim_math import (
    DEFAULT_SKELETON_SCALE, IDENTITY, engine_to_bind_relative, local_to_pose_basis,
    quat_conj, quat_rotate, stream_to_skeleton_position,
)
from ..utils.action_utils import action_fcurves, assign_action, set_linear_keys
from ..utils.bone_order import bind_rotations, bvh_bone_order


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
        # Find target armature
        if armature is None:
            armature = find_armature(context)

        if armature is None:
            print("STG Import Error: No armature found")
            return {'CANCELLED'}

        # Parse STG file; the BES channel layout of each bone decides how many
        # triplets an index entry consumes
        stg_anim = read_stg_file(filepath, armature_channel_layouts(armature))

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


def armature_channel_layouts(armature) -> Dict[int, List[int]]:
    """{engine slot: channel types} of bones imported from a BES skeleton."""
    layouts = {}
    for bone in armature.data.bones:
        if 'bes_slot' in bone and 'bes_channels' in bone:
            slot = int(bone['bes_slot'])
            if slot != OTHER_SLOT:
                layouts.setdefault(slot, channel_layout(list(bone['bes_channels']))[1])
    return layouts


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

    # STG index tables hold engine bone slots (logs.dll Fn1008f8d0), see
    # core/skeleton_format.py NAMED_SLOTS.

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
        # Bind pose of the hands and the animals (identity for characters)
        self._bind = bind_rotations(armature)

    def import_animation(self):
        """Import animation data to armature."""
        import os

        # Get animation name from filename
        anim_name = os.path.splitext(os.path.basename(self.stg_anim.filename))[0]

        # A new action for the armature (with its slot in Blender 4.4+)
        action = bpy.data.actions.new(name=anim_name)
        assign_action(self.armature, action)
        fcurves = action_fcurves(self.armature, action, create=True)

        # Set scene FPS from the STG header (+0x08 is frames per second).
        # Non-integer rates (12.5) use fps_base; the exact value is kept on the
        # action for re-export.
        set_scene_fps(self.context.scene, self.stg_anim.fps)
        action['bes_stg_fps'] = float(self.stg_anim.fps)
        # The file's index entries in order: partial-body animations repeat the
        # chain's root (the chest before each arm, 42 of the 417 in
        # G/CHARACTERS/ANIMS) with the same values; the exporter writes the same
        # entries back while the animated bones are still these
        action['bes_stg_slots'] = [int(t.bone_index) for t in self.stg_anim.bone_tracks]
        # Old format (weapons in the hands, animals): entries are numbered
        # 0, 1, 2, ... in BVH channel order instead of named slots
        action['bes_stg_format'] = self.stg_anim.format
        old_format_bones = None
        if self.stg_anim.format == 'STGI':
            old_format_bones = bvh_bone_order(self.armature)
            if len(old_format_bones) != len(self.stg_anim.bone_tracks):
                print(f"Warning: the animation moves {len(self.stg_anim.bone_tracks)} bones, "
                      f"armature '{self.armature.name}' has {len(old_format_bones)} animated bones "
                      f"(an animation of another model?)")

        # Set frame range
        self.context.scene.frame_start = 0
        self.context.scene.frame_end = self.stg_anim.frame_count - 1

        # Import each bone track (a later entry for the same bone replaces an
        # earlier one, like the engine blend at weight 1)
        for track in self.stg_anim.bone_tracks:
            # Find matching bone in armature
            if old_format_bones is not None:
                if track.bone_index >= len(old_format_bones):
                    continue
                pose_bone = self.armature.pose.bones[old_format_bones[track.bone_index]]
            else:
                pose_bone = self._find_pose_bone_for_index(track.bone_index)
            if pose_bone is None:
                print(f"Warning: No bone found for index {track.bone_index}")
                continue

            # Import position keyframes (engine: offset added to the bind offset)
            if track.has_position and track.positions:
                self._import_position_track(pose_bone, track.positions, fcurves)

            # Import rotation keyframes
            if track.has_rotation and track.rotations:
                self._import_rotation_track(pose_bone, track.rotations, fcurves)

    def _find_pose_bone_for_index(self, bone_index: int) -> Optional[bpy.types.PoseBone]:
        """Find the pose bone for an engine slot.

        Bones imported from a BES skeleton carry their slot ('bes_slot');
        otherwise the slot is derived from the exact engine bone name.

        Args:
            bone_index: STG index entry (engine slot)

        Returns:
            Pose bone or None
        """
        for bone in self.armature.data.bones:
            if bone.get('bes_slot') == bone_index:
                return self.armature.pose.bones[bone.name]
        for bone in self.armature.data.bones:
            parent_slot = None
            if bone.parent is not None:
                parent_slot = slot_for_name(bone.parent.get('bes_name', bone.parent.name), None)
            if 'bes_slot' not in bone and slot_for_name(bone.get('bes_name', bone.name), parent_slot) == bone_index:
                return self.armature.pose.bones[bone.name]
        return None

    def _rest_quaternion(self, pose_bone) -> tuple:
        """Armature-space rest rotation of a bone as (w, x, y, z)."""
        q = self.armature.data.bones[pose_bone.name].matrix_local.to_quaternion()
        return (q.w, q.x, q.y, q.z)

    def _skeleton_scale(self) -> float:
        return float(self.armature.get('bes_skeleton_scale', DEFAULT_SKELETON_SCALE))

    def _import_position_track(self, pose_bone: bpy.types.PoseBone,
                               positions: List[tuple], fcurves):
        """Import position keyframes.

        The engine (PoseNode::Evaluate 0x10105ea0) adds the stream triplet,
        mapped from BVH Y-up to the skeleton as (x, -z, y), to the bind offset of
        the node. Blender pose location is that offset in the bone rest frame.

        Args:
            pose_bone: Target pose bone
            positions: List of raw STG (x, y, z) triplets
            fcurves: F-curves of the armature in the action (utils/action_utils.py)
        """
        data_path = f'pose.bones["{pose_bone.name}"].location'
        rest_q = self._rest_quaternion(pose_bone)
        inv_rest = quat_conj(rest_q)
        scale = self._skeleton_scale()

        values = [quat_rotate(inv_rest, stream_to_skeleton_position(pos, scale))
                  for pos in positions]

        for i in range(3):
            set_linear_keys(fcurves, data_path, i, [value[i] for value in values])

    def _import_rotation_track(self, pose_bone: bpy.types.PoseBone,
                               rotations: List[tuple], fcurves):
        """Import rotation keyframes.

        Engine quaternions are local rotations in skeleton axes with the
        engine convention; they are converted to the Blender pose basis
        through the rest orientation of the bone (core/anim_math.py).

        Args:
            pose_bone: Target pose bone
            rotations: List of (w, x, y, z) engine quaternions
            fcurves: F-curves of the armature in the action (utils/action_utils.py)
        """
        # Set rotation mode to quaternion
        pose_bone.rotation_mode = 'QUATERNION'

        data_path = f'pose.bones["{pose_bone.name}"].rotation_quaternion'
        rest_q = self._rest_quaternion(pose_bone)
        bind = self._bind.get(pose_bone.name, (IDENTITY, IDENTITY))

        values = []
        previous = None
        for rot in rotations:
            q = local_to_pose_basis(engine_to_bind_relative(rot, *bind), rest_q)
            # Keep the sign continuous so Blender's linear curves do not flip
            if previous is not None and sum(a * b for a, b in zip(q, previous)) < 0.0:
                q = tuple(-c for c in q)
            values.append(q)
            previous = q

        # Create F-curves for W, X, Y, Z
        for i in range(4):
            set_linear_keys(fcurves, data_path, i, [value[i] for value in values])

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

        # Add markers for each event; the other event fields (bone, particle,
        # character event, sound) and the exact time are kept on the action
        stored = []
        for event in sto_anim.events:
            # Calculate frame from time
            frame = int(round(event.time * self.stg_anim.fps))

            # Create pose marker
            marker = action.pose_markers.new(event.name)
            marker.frame = frame
            stored.append({
                'name': event.name, 'frame': frame, 'time': event.time,
                'bone': event.bone, 'particle': event.particle,
                'char_event': event.char_event, 'word20': event.word20,
                'sound': event.sound, 'name_raw': event.name_raw.hex(),
            })
        action['bes_sto_events'] = json.dumps(stored)


def register():
    """Register operator."""
    pass


def unregister():
    """Unregister operator."""
    pass
