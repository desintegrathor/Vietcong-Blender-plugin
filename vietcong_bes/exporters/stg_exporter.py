# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Exporter

Exports Blender animations to Vietcong STG format.
"""

import bpy
import os
from typing import Optional, Dict, List, Tuple

from ..core.stg_parser import STGAnimation, STGBoneTrack
from ..core.stg_writer import write_stg_file
from ..core.sto_parser import STOAnimation, STOEvent
from ..core.sto_writer import write_sto_file
from ..core.skeleton_format import OTHER_SLOT, slot_for_name
from ..core.anim_math import (
    DEFAULT_SKELETON_SCALE, armature_to_engine_quat, pose_basis_to_local,
    quat_normalize, quat_rotate, skeleton_to_stream_position,
)


def export_stg(context, filepath: str, armature: bpy.types.Object = None, **options) -> set:
    """Export animation from Blender to STG file.

    Args:
        context: Blender context
        filepath: Output STG file path
        armature: Source armature object (optional, auto-detect if None)
        **options: Export options

    Returns:
        {'FINISHED'} on success, {'CANCELLED'} on failure
    """
    try:
        # Find source armature
        if armature is None:
            armature = find_armature(context)

        if armature is None:
            print("STG Export Error: No armature found")
            return {'CANCELLED'}

        if armature.animation_data is None or armature.animation_data.action is None:
            print("STG Export Error: Armature has no animation")
            return {'CANCELLED'}

        # Create exporter instance
        exporter = STGExporter(context, armature, options)
        stg_anim = exporter.export_animation()

        # Write STG file
        write_stg_file(filepath, stg_anim)

        # Export STO events if there are pose markers
        action = armature.animation_data.action
        if len(action.pose_markers) > 0:
            sto_anim = exporter.export_events()
            sto_path = filepath.replace('.STG', '.STO').replace('.stg', '.sto')
            write_sto_file(sto_path, sto_anim)

        return {'FINISHED'}

    except Exception as e:
        print(f"STG Export Error: {e}")
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


def find_armature(context) -> Optional[bpy.types.Object]:
    """Find armature in scene."""
    for obj in context.selected_objects:
        if obj.type == 'ARMATURE':
            return obj

    if context.active_object and context.active_object.type == 'ARMATURE':
        return context.active_object

    for obj in context.scene.objects:
        if obj.type == 'ARMATURE':
            return obj

    return None


class STGExporter:
    """Blender to STG animation exporter."""

    # STG index tables hold engine bone slots (logs.dll Fn1008f8d0), see
    # core/skeleton_format.py NAMED_SLOTS.

    def __init__(self, context, armature: bpy.types.Object, options: dict):
        """Initialize exporter.

        Args:
            context: Blender context
            armature: Source armature
            options: Export options
        """
        self.context = context
        self.armature = armature
        self.options = options
        self.action = armature.animation_data.action

    def export_animation(self) -> STGAnimation:
        """Export animation data from armature."""
        action = self.action

        # Calculate frame range
        frame_start = int(self.context.scene.frame_start)
        frame_end = int(self.context.scene.frame_end)
        frame_count = frame_end - frame_start + 1

        # STG header +0x08 is frames per second
        fps = self._get_fps()

        anim = STGAnimation(
            filename=os.path.basename(action.name),
            version=1,
            frame_count=frame_count,
            fps=fps
        )

        # Collect bone tracks from F-curves
        bone_tracks: Dict[int, STGBoneTrack] = {}

        # Group F-curves by bone
        bone_fcurves: Dict[str, Dict[str, List]] = {}

        for fcurve in action.fcurves:
            # Parse data path like 'pose.bones["pelvis"].location'
            if not fcurve.data_path.startswith('pose.bones["'):
                continue

            try:
                # Extract bone name
                start = fcurve.data_path.index('["') + 2
                end = fcurve.data_path.index('"]')
                bone_name = fcurve.data_path[start:end]

                # Determine property type
                if '.location' in fcurve.data_path:
                    prop_type = 'location'
                elif '.rotation_quaternion' in fcurve.data_path:
                    prop_type = 'rotation_quaternion'
                else:
                    continue

                if bone_name not in bone_fcurves:
                    bone_fcurves[bone_name] = {'location': [], 'rotation_quaternion': []}

                bone_fcurves[bone_name][prop_type].append(fcurve)

            except (ValueError, IndexError):
                continue

        # Process each bone
        for bone_name, curves in bone_fcurves.items():
            bone_index = self._get_bone_index(bone_name)
            if bone_index is None:
                continue

            if bone_index not in bone_tracks:
                bone_tracks[bone_index] = STGBoneTrack(bone_index=bone_index)

            track = bone_tracks[bone_index]

            rest_q = self._rest_quaternion(bone_name)
            scale = float(self.armature.get('bes_skeleton_scale', DEFAULT_SKELETON_SCALE))

            # Extract position keyframes (pose location is in the bone rest
            # frame; the stream is BVH Y-up, see core/anim_math.py)
            loc_curves = curves.get('location', [])
            if len(loc_curves) >= 3:
                track.has_position = True
                for frame in range(frame_start, frame_end + 1):
                    loc = (self._evaluate_fcurve(loc_curves, 0, frame),
                           self._evaluate_fcurve(loc_curves, 1, frame),
                           self._evaluate_fcurve(loc_curves, 2, frame))
                    offset = quat_rotate(rest_q, loc)
                    track.positions.append(skeleton_to_stream_position(offset, scale))

            # Extract rotation keyframes (pose basis -> engine local quaternion)
            rot_curves = curves.get('rotation_quaternion', [])
            if len(rot_curves) >= 4:
                track.has_rotation = True
                for frame in range(frame_start, frame_end + 1):
                    basis = quat_normalize((self._evaluate_fcurve(rot_curves, 0, frame),
                                            self._evaluate_fcurve(rot_curves, 1, frame),
                                            self._evaluate_fcurve(rot_curves, 2, frame),
                                            self._evaluate_fcurve(rot_curves, 3, frame)))
                    local = pose_basis_to_local(basis, rest_q)
                    track.rotations.append(armature_to_engine_quat(local))

        anim.bone_tracks = list(bone_tracks.values())
        return anim

    def export_events(self) -> STOAnimation:
        """Export pose markers as STO events."""
        action = self.action
        fps = self._get_fps()

        sto = STOAnimation(
            filename=os.path.basename(action.name),
            version=1
        )

        for marker in action.pose_markers:
            time = marker.frame / fps if fps > 0 else 0.0
            sto.events.append(STOEvent(
                name=marker.name,
                time=time,
                data=(0, 0, 0, 0)
            ))

        return sto

    def _rest_quaternion(self, bone_name: str) -> tuple:
        """Armature-space rest rotation of a bone as (w, x, y, z)."""
        bone = self.armature.data.bones.get(bone_name)
        if bone is None:
            return (1.0, 0.0, 0.0, 0.0)
        q = bone.matrix_local.to_quaternion()
        return (q.w, q.x, q.y, q.z)

    def _get_fps(self) -> float:
        """Frames per second: the exact imported STG rate if known, else the scene rate."""
        stored = self.action.get('bes_stg_fps')
        if stored:
            return float(stored)
        return self.context.scene.render.fps / self.context.scene.render.fps_base

    def _get_bone_index(self, bone_name: str) -> Optional[int]:
        """Engine slot of a Blender bone ('bes_slot', else from the exact name)."""
        bone = self.armature.data.bones.get(bone_name)
        if bone is None:
            return None
        if 'bes_slot' in bone:
            return int(bone['bes_slot'])
        parent_slot = None
        if bone.parent is not None:
            parent_slot = slot_for_name(bone.parent.get('bes_name', bone.parent.name), None)
        slot = slot_for_name(bone.get('bes_name', bone.name), parent_slot)
        return None if slot == OTHER_SLOT else slot

    def _evaluate_fcurve(self, curves: List, index: int, frame: float) -> float:
        """Evaluate F-curve at frame."""
        for curve in curves:
            if curve.array_index == index:
                return curve.evaluate(frame)
        return 0.0


def register():
    """Register exporter."""
    pass


def unregister():
    """Unregister exporter."""
    pass
