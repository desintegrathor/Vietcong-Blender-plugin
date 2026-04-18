# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Importer

Imports Vietcong STG animation files into Blender.
"""

import bpy
import math
from fractions import Fraction
from mathutils import Quaternion, Vector, Euler
from typing import Optional, Dict, List, Tuple

from ..core.stg_parser import read_stg_file, STGAnimation, STGBoneTrack
from ..core.sto_parser import read_sto_file, STOAnimation
from ..core.bone_hierarchy import STG_TO_BES_BONE_INDEX, BES_BONE_INDEX_TO_NAME


def _rational_fps(fps: float) -> Tuple[int, float]:
    """Snap a float fps to Blender's (`render.fps`, `render.fps_base`) pair.

    Blender stores `fps` as an int and divides by `fps_base` (float) to get
    the playback rate. We limit the denominator to 1001 so NTSC-style rates
    (e.g. 30000/1001 ≈ 29.97) are representable exactly, while typical VC
    values (12, 15, 25, 30) collapse to `fps_base = 1.0`.
    """
    if fps <= 0.0:
        return 30, 1.0
    frac = Fraction(fps).limit_denominator(1001)
    return int(frac.numerator), float(frac.denominator)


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
    # Multiple aliases for different naming conventions
    # Format: index -> (primary_name, [alternative_names])
    # Fallback name lookup (primary, [aliases]). Canonical engine indices.
    # Used only if BES_BONE_INDEX_TO_NAME lookup fails to find a pose bone.
    BONE_INDEX_MAP = {
        0: ('Hips', ['pelvis', 'Root', 'Bip01']),
        1: ('LeftHip', ['L_thigh', 'Bip01 L Thigh']),
        2: ('LeftKnee', ['L_calf', 'Bip01 L Calf']),
        3: ('LeftAnkle', ['L_foot', 'Bip01 L Foot']),
        4: ('LFoot', ['L_toe0', 'Bip01 L Toe0']),
        5: ('LToeNub', ['L_toe0Nub', 'End_Site']),
        6: ('RightHip', ['R_thigh', 'Bip01 R Thigh']),
        7: ('RightKnee', ['R_calf', 'Bip01 R Calf']),
        8: ('RightAnkle', ['R_foot', 'Bip01 R Foot']),
        9: ('RFoot', ['R_toe0', 'Bip01 R Toe0']),
        10: ('RToeNub', ['R_toe0Nub', 'End_Site']),
        11: ('Chest', ['spine', 'Bip01 Spine']),
        12: ('LeftCollar', ['L_clavicle', 'Bip01 L Clavicle']),
        13: ('LeftShoulder', ['L_upper_arm', 'Bip01 L UpperArm']),
        14: ('LeftElbow', ['L_forearm', 'Bip01 L Forearm']),
        15: ('LeftWrist', ['L_hand', 'Bip01 L Hand']),
        16: ('LeftFingers', ['L_finger0', 'Bip01 L Finger0']),
        17: ('RightCollar', ['R_clavicle', 'Bip01 R Clavicle']),
        18: ('RightShoulder', ['R_upper_arm', 'Bip01 R UpperArm']),
        19: ('RightElbow', ['R_forearm', 'Bip01 R Forearm']),
        20: ('RightWrist', ['R_hand', 'Bip01 R Hand']),
        21: ('RightFingers', ['R_finger0', 'Bip01 R Finger0']),
        22: ('Neck', ['neck', 'Bip01 Neck']),
        23: ('Head', ['head', 'Bip01 Head']),
        24: ('HeadTop', ['headNub', 'HeadNub', 'End_Site']),
        25: ('Weapon', []),
    }

    def __init__(self, context, stg_anim: STGAnimation, armature: bpy.types.Object, options: dict):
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

        # Playback timing — use the file's native fps directly.
        #
        # Each .stg stores its own fps in the header (NEW: +8 float; OLD: fps =
        # 1 / sec_per_frame at +16). PteroEngine's Anim editor plays back at
        # that fps, so Blender must match it exactly or animations run at the
        # wrong speed. A previous heuristic remapped `fps < 24` anims to 30 fps
        # and computed fps from a broken duration field, producing ~7× too-fast
        # playback for 12 fps files (A010) and ~1.33× for 15 fps files (A000).
        #
        # Strategy: keys at integer frames 0..N-1, scene fps snapped to the
        # nearest rational `fps/fps_base` with a small denominator so even
        # non-integer fps (rare, but possible) round-trip without drift.
        native_fps = self.stg_anim.fps
        stg_fc = self.stg_anim.frame_count
        dur = self.stg_anim.duration

        scene_fps, fps_base = _rational_fps(native_fps)
        self._frame_map = list(range(stg_fc))

        self.context.scene.render.fps = scene_fps
        self.context.scene.render.fps_base = fps_base

        # Set frame range
        self.context.scene.frame_start = 0
        self.context.scene.frame_end = self._frame_map[-1] if self._frame_map else 0

        # Import each bone track
        print(f"\n{'='*70}")
        print(f"[STG] ══ STG ANIMATION IMPORT DIAGNOSTIC ══")
        print(f"[STG] Importing {len(self.stg_anim.bone_tracks)} tracks to armature '{self.armature.name}' ({len(self.armature.data.bones)} bones)")
        print(f"[STG] Armature bones: {[b.name for b in self.armature.data.bones]}")
        print(f"[STG] Raw bone_indices from file: {list(self.stg_anim.raw_bone_indices)}")
        print(f"[STG] Raw bone_types from file: {list(self.stg_anim.raw_bone_types)}")
        print(f"[STG] Duration: {dur:.3f}s, STG keys: {stg_fc}, native FPS: {native_fps:.1f}, scene FPS: {scene_fps}, Blender frames: {self._frame_map[-1] if self._frame_map else 0}")
        mapped_bones = []
        unmapped_indices = []

        # Map pose_bone_name -> engine local rotation quats per frame
        engine_local_by_bone = {}  # name -> list[Quaternion] of length frame_count
        position_tracks = []  # list of (pose_bone, positions)
        for track in self.stg_anim.bone_tracks:
            pose_bone = self._find_pose_bone_for_index(track.bone_index)
            if pose_bone is None:
                print(f"[STG] WARNING: No bone found for STG index {track.bone_index}")
                unmapped_indices.append(track.bone_index)
                continue
            mapped_bones.append((track.bone_index, pose_bone.name))
            bes_name = BES_BONE_INDEX_TO_NAME.get(track.bone_index, '?')
            print(f"[STG] Track BES[{track.bone_index}] '{bes_name}' -> bone '{pose_bone.name}' (pos={track.has_position}, rot={track.has_rotation})")
            if track.has_rotation and track.rotations:
                r = track.rotations[0]
                print(f"[STG]   Frame0 quat=({r[0]:.4f},{r[1]:.4f},{r[2]:.4f},{r[3]:.4f})")
                if track.raw_eulers:
                    e = track.raw_eulers[0]
                    print(f"[STG]   Frame0 raw euler deg: rx={e[0]:.2f} ry={e[1]:.2f} rz={e[2]:.2f}")
                engine_local_by_bone[pose_bone.name] = [Quaternion(q) for q in track.rotations]
            if track.has_position and track.positions:
                position_tracks.append((pose_bone, track.positions))

        # Armature rotation kept at IDENTITY (no yaw compensation).
        # 2026-04-18 (verified via Frida dev_editor.exe A000 frame 0 capture):
        # engine renders character with Hips frame-0 baseline yaw embedded in
        # the pose (engine Hips world yaw = -140°). To 1:1 match the engine,
        # Blender must NOT pre-rotate the armature object — the per-bone pose
        # basis already carries the full rotation. Re-enabling armature yaw
        # comp (briefly tried earlier today) double-cancelled the rotation
        # and rotated the entire character by +140° relative to engine,
        # producing a global pose-mismatch (was visible as "angularity" /
        # "doesn't stand correctly" across pelvis/armpit/belt).
        from mathutils import Quaternion as _Q
        self.armature.rotation_mode = 'QUATERNION'
        self.armature.rotation_quaternion = _Q((1.0, 0.0, 0.0, 0.0))
        hips_quats = engine_local_by_bone.get('Hips')
        if hips_quats and len(hips_quats) > 0:
            import math as _m
            baseline = hips_quats[0]
            W, X, Y, Z = baseline.w, baseline.x, baseline.y, baseline.z
            yaw = _m.atan2(2.0*(W*Z + X*Y), 1.0 - 2.0*(Y*Y + Z*Z))
            print(f"[STG] Hips frame0 Z-yaw (info only, NOT compensated): {_m.degrees(yaw):+.2f}°")

        # Position keyframes (only Hips in practice)
        for pose_bone, positions in position_tracks:
            self._import_position_track(pose_bone, positions, action)

        # Rotation keyframes — engine FK uses `world = local * parent` (Hamilton,
        # verified via Frida §15). Blender FK uses `matrix_world = parent @ matrix_local`
        # which is Hamilton-order opposite (parent * basis in quat terms). So we
        # conjugate each bone's local by parent world to produce Blender basis
        # that reproduces engine's world in Blender's parent-first FK.
        self._import_rotations_fk_aware(action, engine_local_by_bone)

        # Summary
        print(f"\n[STG] ── IMPORT SUMMARY ──")
        print(f"[STG] Mapped {len(mapped_bones)} tracks: {[(i, n) for i, n in mapped_bones]}")
        if unmapped_indices:
            print(f"[STG] ⚠ UNMAPPED indices: {unmapped_indices}")
        # Show which armature bones got NO animation
        animated_bones = set(n for _, n in mapped_bones)
        unanimated = [b.name for b in self.armature.data.bones if b.name not in animated_bones]
        if unanimated:
            print(f"[STG] Bones with NO animation: {unanimated}")
        print(f"{'='*70}\n")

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
        """Find pose bone by bone index from STG file.

        STG files use BES bone indices directly (same numbering as vertex weights).
        No remapping needed — index maps straight to BES_BONE_INDEX_TO_NAME.

        Args:
            bone_index: Bone index from STG file (= BES bone index)

        Returns:
            Pose bone or None
        """
        # Primary: STG files use BES bone indices directly
        bes_name = BES_BONE_INDEX_TO_NAME.get(bone_index)
        # Swap L↔R for arm bones (engine uses opposite L/R convention)
        if bes_name in self.ARM_BONE_SWAP:
            bes_name = self.ARM_BONE_SWAP[bes_name]
        if bes_name and bes_name in self.armature.pose.bones:
            return self.armature.pose.bones[bes_name]

        # Fallback: try all name aliases from BONE_INDEX_MAP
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

        return None

    def _import_position_track(self, pose_bone: bpy.types.PoseBone,
                               positions: List[tuple], action: bpy.types.Action):
        """Import position keyframes.

        Args:
            pose_bone: Target pose bone
            positions: List of (x, y, z) positions
            action: Blender action
        """
        data_path = f'pose.bones["{pose_bone.name}"].location'

        # Create F-curves for X, Y, Z
        for i in range(3):
            fcurve = action.fcurve_ensure_for_datablock(self.armature, data_path, index=i)

            for key_idx, pos in enumerate(positions):
                bl_frame = self._frame_map[key_idx] if key_idx < len(self._frame_map) else key_idx
                # LH-engine → RH-Blender chirality flip (HANDOFF §16.2):
                # B_x = E_x, B_y = -E_z, B_z = E_y. The negation on Y is the
                # reflection that converts LH→RH (must match BES mesh import).
                if i == 0:
                    value = pos[0]           # X stays X
                elif i == 1:
                    value = -pos[2]          # BES Z_fwd -> Blender -Y (chirality)
                else:
                    value = pos[1]           # BES Y_up -> Blender Z

                # Scale factor — MUST match BES mesh import (1.0/103.45), not 0.01,
                # otherwise Hips position height (~97cm) drifts ~3% from mesh rest.
                value = value * (1.0 / 103.45)

                keyframe = fcurve.keyframe_points.insert(bl_frame, value)
                keyframe.interpolation = 'LINEAR'

    # L/R arm swap — was compensation for OLD head-to-tail armature where arms
    # pointed in anatomically opposite local X directions. With identity-rest
    # armature (all bones +Z parallel), the swap is no longer needed and in
    # fact applies wrong-handed rotations to arms. Disabled 2026-04-13.
    ARM_BONE_SWAP = {}

    # Engine→Blender quaternion axis convention. Parser output is engine-basis.
    # BES positions import uses Y↔Z swap (no negation): Blender(x,y,z) = BES(x,z_fwd,y_up).
    # Quaternions should follow the SAME transform. Previous variants 0-7 all
    # swapped Y/Z with various sign combos (for Y-up handoff assumption);
    # variants 8-15 are no-swap (for Z-up Blender directly).
    # If the oscillation is about Z (vertical/yaw), try 8-11.
    # If it's about a horizontal axis, stick with 0-7.
    #
    #  Y↔Z swap (handoff style, for Blender Y-up target):
    #   0: (w,  x, -z,  y)     4: (w, -x, -z,  y)
    #   1: (w,  x,  z, -y)     5: (w, -x,  z, -y)
    #   2: (w,  x,  z,  y)     6: (w, -x,  z,  y)   ← old default before probe
    #   3: (w,  x, -z, -y)     7: (w, -x, -z, -y)
    #
    #  No swap (for Blender Z-up matching engine Z-up):
    #   8:  (w,  x,  y,  z)    12: (w, -x, -y,  z)
    #   9:  (w, -x,  y,  z)    13: (w, -x,  y, -z)
    #  10: (w,  x, -y,  z)    14: (w,  x, -y, -z)
    #  11: (w,  x,  y, -z)    15: (w, -x, -y, -z)
    # Variant 8 (identity passthrough). Empirical evidence: variant 5 per HANDOFF
    # §16.2 double-applies the Y↔Z swap because the parser's recipe ALREADY
    # converts engine Y-up to Blender Z-up internally (see stg_parser.py:66-101 —
    # qZ*qX*qY composition with slot2→half_z maps engine up-axis-rotation to
    # Blender Z rotation, and the -slot negations on X/Z provide the chirality
    # sign flip). Verified via Hips yaw = dominant -0.938 in Z slot (= Blender
    # yaw axis). So parser output is ALREADY in RH Blender basis.
    # Positions in bes_importer ARE still flipped to RH (§16.2) since they
    # lacked any internal chirality fix.
    AXIS_SWAP_VARIANT = 15

    # ─── Per-bone correction offsets (debugging tool) ────────────────────────
    # Applied as WORLD-FRAME rotation on top of engine_world per bone:
    #   engine_world_fixed = offset_quat @ engine_world_raw
    # Euler tuple (x_deg, y_deg, z_deg) interpreted as Blender world axes:
    #   X = lateral (right), Y = forward, Z = up
    # Common corrections:
    #   (0, 0, 180)  → flip bone yaw 180° (arm from back to front)
    #   (180, 0, 0)  → flip pitch (upside down correction)
    #   (0, 180, 0)  → flip roll (twist around forward axis)
    # Empty dict = no correction applied.
    # Children INHERIT the parent's correction via FK chain (world-frame offset
    # propagates down). If you only want to rotate THIS bone without affecting
    # children, use a child-local counter-rotation too — but usually you want
    # chain-inherited correction (rotating shoulder also rotates elbow/wrist).
    BONE_CORRECTION_OFFSETS = {
    }

    @staticmethod
    def _engine_quat_to_blender(rot: tuple) -> Quaternion:
        w, x, y, z = rot
        v = STGImporter.AXIS_SWAP_VARIANT
        # Y↔Z swap variants (0-7)
        if v == 0: return Quaternion((w,  x, -z,  y))
        if v == 1: return Quaternion((w,  x,  z, -y))
        if v == 2: return Quaternion((w,  x,  z,  y))
        if v == 3: return Quaternion((w,  x, -z, -y))
        if v == 4: return Quaternion((w, -x, -z,  y))
        if v == 5: return Quaternion((w, -x,  z, -y))
        if v == 6: return Quaternion((w, -x,  z,  y))
        if v == 7: return Quaternion((w, -x, -z, -y))
        # No-swap variants (8-15) — engine Z-up → Blender Z-up
        if v == 8:  return Quaternion((w,  x,  y,  z))
        if v == 9:  return Quaternion((w, -x,  y,  z))
        if v == 10: return Quaternion((w,  x, -y,  z))
        if v == 11: return Quaternion((w,  x,  y, -z))
        if v == 12: return Quaternion((w, -x, -y,  z))
        if v == 13: return Quaternion((w, -x,  y, -z))
        if v == 14: return Quaternion((w,  x, -y, -z))
        return Quaternion((w, -x, -y, -z))

    def _import_rotations_fk_aware(self, action: bpy.types.Action,
                                   engine_local_by_bone: Dict[str, List[Quaternion]]):
        """Preprocess engine-local rotations through engine FK + axis swap, emitting
        Blender-basis quaternions per bone per frame.

        WHY: engine and Blender use OPPOSITE Hamilton multiplication orders for FK:
          engine:  q_world = q_local * q_parent_world      (rightmost-first)
          Blender: q_world = q_parent_world * q_pose_basis (rightmost-first)
        For nontrivial parent rotations (e.g. Hips ~140° yaw + Chest pitch), naive
        passthrough produces wildly different world poses. Solution: compute engine
        world quats via engine FK, then derive Blender pose basis via:
          q_basis = parent_blender_world_inv @ blender_world

        Bones without rotation tracks contribute identity local but still inherit
        parent transform — their basis stays identity (Blender FK applies parent's
        world to them directly).
        """
        # Collect all bones in DFS order (parent before child)
        ordered = []
        visited = set()
        def dfs(pb):
            if pb.name in visited:
                return
            visited.add(pb.name)
            ordered.append(pb)
            for ch in pb.children:
                dfs(ch)
        for pb in self.armature.pose.bones:
            if pb.parent is None:
                dfs(pb)
        # Pick up any orphaned bones (shouldn't happen but be safe)
        for pb in self.armature.pose.bones:
            if pb.name not in visited:
                ordered.append(pb)
                visited.add(pb.name)

        frame_count = self.stg_anim.frame_count
        IDENTITY = Quaternion((1.0, 0.0, 0.0, 0.0))

        # Per-bone fcurves
        fcurves = {}
        for pb in ordered:
            data_path = f'pose.bones["{pb.name}"].rotation_quaternion'
            pb.rotation_mode = 'QUATERNION'
            fcurves[pb.name] = [
                action.fcurve_ensure_for_datablock(self.armature, data_path, index=i)
                for i in range(4)
            ]

        # Per-bone hemisphere continuity tracking
        prev_basis = {pb.name: None for pb in ordered}

        # Pre-compute per-bone rest-rotation-relative-to-parent (as quat).
        # For identity-rest bones this is identity (no-op). For bones whose tail
        # was retargeted (e.g. Ankle→Foot), this carries the rest rotation that
        # Blender's pose chain applies INSIDE: pose = parent_pose @ rest_rel @ basis.
        # To force pose to equal engine_world, basis must = rest_rel.inv @ parent_pose.inv @ engine_world.
        rest_rel = {}
        for pb in ordered:
            if pb.parent is None:
                mr = pb.bone.matrix_local.to_3x3()
            else:
                mr = pb.parent.bone.matrix_local.to_3x3().inverted() @ pb.bone.matrix_local.to_3x3()
            rest_rel[pb.name] = mr.to_quaternion()

        # Debug bones we want to trace on frame 0 (arm chain — user reports
        # gap between body and arms, so we inspect FK values for each link)
        DEBUG_BONES = {'Hips', 'Chest', 'LeftCollar', 'LeftShoulder',
                       'LeftElbow', 'RightCollar', 'RightShoulder',
                       'LeftAnkle', 'RightAnkle', 'LFoot', 'RFoot'}

        # FK multiplication order. Handoff §15.3 claims engine uses `world = local * parent`
        # (Hamilton, parent-first). If arms look wrong, try the standard order instead.
        #   0 = engine per handoff: world = local @ parent  (parent applied first)
        #   1 = standard FK:        world = parent @ local  (local applied first)
        FK_ORDER = 0

        def _q_str(q):
            return f"({q.w:+.4f},{q.x:+.4f},{q.y:+.4f},{q.z:+.4f})"

        # Option A per HANDOFF §16.6 (corrected):
        #   1. Apply chirality to engine_local PER BONE (before FK)
        #   2. Compose engine_world via FK on chirality-fixed quats:
        #        engine_world = local_chir @ parent_world_chir  (Hamilton, §15.3)
        #   3. Derive Blender basis via rest-compensated parent conjugation.
        #
        # Difference from previous version: chirality is now applied to each
        # bone's local quat BEFORE FK, not to the composed engine_world AFTER.
        # The two are equivalent only when chirality is a quat homomorphism
        # (which variant 5 is NOT — axis-swap + sign flips don't distribute
        # over Hamilton product). Per-bone chirality is the physically correct
        # "change of basis for one rotation" semantics.
        #
        # Currently AXIS_SWAP_VARIANT=8 (identity passthrough) because the
        # STG parser internally maps engine Y-up to Blender Z-up and embeds
        # chirality sign flips (verified via Hips yaw landing in the Z
        # component as expected for Blender). Kept the switchable variants so
        # we can experiment without restructuring the loop.
        for frame in range(frame_count):
            engine_world_by_bone = {}   # engine-convention world quat (pre-chirality)
            world_chir = {}   # bone_name -> engine world quat in Blender basis

            for pb in ordered:
                track = engine_local_by_bone.get(pb.name)
                if track and frame < len(track):
                    engine_local = track[frame]
                else:
                    engine_local = IDENTITY

                # Engine FK FIRST (§15.3): world = local * parent_world (Hamilton).
                # Chirality is applied AFTER composition because conjugation
                # does NOT distribute over Hamilton product
                # (conj(a) @ conj(b) = conj(b @ a) ≠ conj(a @ b)).
                if pb.parent is None:
                    ew = engine_local
                else:
                    pew = engine_world_by_bone.get(pb.parent.name, IDENTITY)
                    ew = engine_local @ pew
                engine_world_by_bone[pb.name] = ew

                # Chirality AFTER engine FK composition
                bw = self._engine_quat_to_blender((ew.w, ew.x, ew.y, ew.z))

                # Per-bone world-frame correction (debugging tool).
                # Applied AFTER FK composition so children see corrected world.
                offset_eul = self.BONE_CORRECTION_OFFSETS.get(pb.name)
                if offset_eul is not None:
                    import math as _m
                    from mathutils import Euler
                    offset_q = Euler(tuple(_m.radians(a) for a in offset_eul), 'XYZ').to_quaternion()
                    bw = offset_q @ bw

                world_chir[pb.name] = bw

                # Blender basis: rest_rel.inv @ parent_world.inv @ this_world
                # (for identity rest bones, rest_rel.inv = identity).
                rr_inv = rest_rel[pb.name].inverted()
                if pb.parent is None:
                    basis = rr_inv @ bw
                else:
                    pbw = world_chir[pb.parent.name]
                    basis = rr_inv @ pbw.inverted() @ bw

                # Hemisphere continuity
                pq = prev_basis[pb.name]
                if pq is not None and basis.dot(pq) < 0:
                    basis = -basis
                prev_basis[pb.name] = basis

                if frame == 0 and pb.name in DEBUG_BONES:
                    import math as _m
                    be = basis.to_euler('XYZ')
                    ew = bw.to_euler('XYZ')
                    print(f"[STG-FK] {pb.name:<15} "
                          f"local={_q_str(engine_local)} "
                          f"worldB={_q_str(bw)} "
                          f"basis={_q_str(basis)} | "
                          f"wB_eul=({_m.degrees(ew.x):+.1f},{_m.degrees(ew.y):+.1f},{_m.degrees(ew.z):+.1f}) "
                          f"basis_eul=({_m.degrees(be.x):+.1f},{_m.degrees(be.y):+.1f},{_m.degrees(be.z):+.1f})")

                fcs = fcurves[pb.name]
                vals = (basis.w, basis.x, basis.y, basis.z)
                bl_frame = self._frame_map[frame] if frame < len(self._frame_map) else frame
                for i in range(4):
                    kf = fcs[i].keyframe_points.insert(bl_frame, vals[i])
                    kf.interpolation = 'LINEAR'

    def _import_rotation_track(self, pose_bone: bpy.types.PoseBone,
                               rotations: List[tuple], action: bpy.types.Action,
                               bone_index: int = -1):
        """Import rotation keyframes as quaternions.

        File quaternions are bone-LOCAL in engine basis (verified via IDA —
        see HANDOFF_pteroengine_animation.md §2). No rest-pose conjugation —
        the engine does NOT apply one, so neither do we. Blender's pose_bone
        parent chain handles FK composition.

        Only transform needed: engine→Blender axis swap (`_engine_quat_to_blender`).
        """
        pose_bone.rotation_mode = 'QUATERNION'
        data_path = f'pose.bones["{pose_bone.name}"].rotation_quaternion'

        # Hemisphere continuity: q and -q represent the same rotation, but
        # Blender interpolates fcurve components linearly — sign flips between
        # adjacent frames make the linear path wander through W≈0, causing
        # rigid-body-like rocking.
        corrected = []
        prev_q = None
        for rot in rotations:
            q = self._engine_quat_to_blender(rot)
            if prev_q is not None and q.dot(prev_q) < 0:
                q = -q
            prev_q = q
            corrected.append((q.w, q.x, q.y, q.z))

        for i in range(4):
            fcurve = action.fcurve_ensure_for_datablock(self.armature, data_path, index=i)
            for key_idx, q in enumerate(corrected):
                bl_frame = self._frame_map[key_idx] if key_idx < len(self._frame_map) else key_idx
                keyframe = fcurve.keyframe_points.insert(bl_frame, q[i])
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
        playback_fps = self.context.scene.render.fps
        for event in sto_anim.events:
            # Calculate frame from time at playback FPS
            frame = int(round(event.time * playback_fps))

            # Create pose marker
            marker = action.pose_markers.new(event.name)
            marker.frame = frame


def register():
    """Register operator."""
    pass


def unregister():
    """Unregister operator."""
    pass
