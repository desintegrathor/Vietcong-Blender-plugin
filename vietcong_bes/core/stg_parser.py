# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Parser

Parses Vietcong STG animation files (Ptero-Engine-II Animation data).

Two on-disk formats exist; the magic word selects the parser:

NEW format — magic `b"STG\\xFF"` (u32 0xFF490693), shipped VC characters:
  +0   u32   magic
  +4   u32   version (<=1)
  +8   f32   **fps** (frames per second, directly) — engine copies to stream[+8]
  +12  u32   frame_count
  +16  u32   spec_bytes — byte length of per-track spec table (3 bytes/entry)
  +20  u32   bind_bytes — byte length of bind-pose section
  body: bind[bind_bytes] then spec[spec_bytes] then frame_count × specs_per_frame × 12 B

OLD format — magic `b"STGI"` (u32 0x49475453), stgExp.dle Max plugin + some
legacy assets (e.g. buffalo):
  +0   u32   magic
  +4   u32   version (<=1)
  +8   u32   frame_count
  +12  u32   channel_count (stream width; rigid layout = 3 + 3·num_rot_bones)
  +16  f32   sec_per_frame — engine stores fps = 1/sec_per_frame at stream[+8]
  body: frame_count × channel_count × 4 B floats — per frame: 3 root-trans
        (X,Y,Z), then for each rot-bone slot 3 Euler degrees in file order
        [Y+, X_neg, Z_neg] (see `euler_to_quaternion` below).

Playback in both formats uses the fps stored at stream[+8]. For Blender
parity with the Anim editor, set `scene.render.fps = round(fps)` and place
keyframes at integer indices 0..frame_count-1.

Rotation conversion: YXZ Euler order. Slot 0 = Y (positive), slot 1 = X
(NEGATED in use), slot 2 = Z (NEGATED in use). Composition: q = qZ * qX * qY
(Hamilton). See `SKE_FileEulerToQuat_YXZ` @ logs.dll:0x1008D2A0 and
HANDOFF_pteroengine_animation.md §1, §7, §17.5 for full reference.
"""

import struct
import math
from dataclasses import dataclass, field
from typing import List, Tuple, Optional
from ..utils.binary_utils import BinaryReader


@dataclass
class STGBoneTrack:
    """Animation track for a single bone."""
    bone_index: int
    has_position: bool = False
    has_rotation: bool = False
    positions: List[Tuple[float, float, float]] = field(default_factory=list)
    rotations: List[Tuple[float, float, float, float]] = field(default_factory=list)  # Quaternions
    raw_eulers: List[Tuple[float, float, float]] = field(default_factory=list)  # Debug: raw euler degrees (rx, ry, rz)


@dataclass
class STGAnimation:
    """Parsed STG animation data."""
    filename: str = ''
    version: int = 1
    duration: float = 0.0  # In seconds
    frame_count: int = 0
    fps: float = 30.0  # Assumed FPS
    bone_tracks: List[STGBoneTrack] = field(default_factory=list)

    # Raw data for roundtrip
    raw_bone_indices: bytes = b''
    raw_bone_types: bytes = b''


def euler_to_quaternion(slot0: float, slot1: float, slot2: float) -> Tuple[float, float, float, float]:
    """Convert .stg rotation-track file triplet to a bone-local quaternion.

    Verified against `SKE_FileEulerToQuat_YXZ` @ logs.dll:0x1008D2A0.

    File slot layout is (deg_y, deg_x_neg, deg_z_neg) — slot0 is applied
    positive as the Y half-angle, slot1 is NEGATED for the X half-angle,
    slot2 is NEGATED for the Z half-angle.

    Composition: q = qZ * qX * qY (Hamilton) → YXZ Euler application order.
    Output basis: engine (Z-up). Importer is responsible for Blender axis swap.

    Returns:
        Quaternion as (W, X, Y, Z).
    """
    K = math.pi / 360.0  # deg→rad × 0.5 (half-angle for quaternions)

    half_y = +slot0 * K
    half_x = -slot1 * K
    half_z = -slot2 * K

    cy, sy = math.cos(half_y), math.sin(half_y)
    cx, sx = math.cos(half_x), math.sin(half_x)
    cz, sz = math.cos(half_z), math.sin(half_z)

    qY = (cy, 0.0,  sy, 0.0)
    qX = (cx,  sx, 0.0, 0.0)
    qZ = (cz, 0.0, 0.0,  sz)

    def quat_mul(a, b):
        # Standard Hamilton product (a * b) with (W, X, Y, Z) layout.
        # Matches stg_parser_validator.py and handoff §15.
        w = a[0]*b[0] - a[1]*b[1] - a[2]*b[2] - a[3]*b[3]
        x = a[0]*b[1] + a[1]*b[0] + a[2]*b[3] - a[3]*b[2]
        y = a[0]*b[2] - a[1]*b[3] + a[2]*b[0] + a[3]*b[1]
        z = a[0]*b[3] + a[1]*b[2] - a[2]*b[1] + a[3]*b[0]
        return (w, x, y, z)

    # qZ * (qX * qY) — rightmost applied first → Y, then X, then Z
    result = quat_mul(qZ, quat_mul(qX, qY))

    def clean(v):
        return 0.0 if abs(v) < 1e-4 else v

    return (clean(result[0]), clean(result[1]), clean(result[2]), clean(result[3]))


class STGParser:
    """Parser for STG animation files."""

    MAGIC_NEW = b'STG\xFF'  # 0xFF475453 little-endian
    MAGIC_OLD = b'STGI'     # 0x49475453 little-endian

    def __init__(self, filepath: str):
        self.filepath = filepath
        self._reader: Optional[BinaryReader] = None

    def parse(self) -> STGAnimation:
        """Parse STG file and return animation data."""
        self._reader = BinaryReader(self.filepath)

        try:
            anim = STGAnimation(filename=self.filepath)

            # Read and check magic
            magic = self._reader.read(4)

            if magic == self.MAGIC_OLD:
                return self._parse_old_format(anim)
            elif magic == self.MAGIC_NEW:
                return self._parse_new_format(anim)
            else:
                raise ValueError(f"Unknown STG magic: {magic.hex()}")

        finally:
            self._reader.close()

    def _parse_new_format(self, anim: STGAnimation) -> STGAnimation:
        """Parse NEW STG format (magic b"STG\\xFF" = 0xFF490693).

        Per engine parser `SKE_ConvertFile_Impl` @ logs.dll:0x10107AE0 the
        header word at +8 is a float **fps** (not "duration in ticks" — the
        previous ENGINE_TICKRATE=10 heuristic was wrong). Verified empirically
        against shipped VC animations: A000 M-16 idle=15 fps, A010 idle=12 fps,
        A039 jump=25 fps, A040 turn=30 fps; each matches the expected cycle
        length `(frame_count-1)/fps` in seconds.
        """
        anim.version = self._reader.read_uint32()
        if anim.version > 1:
            raise ValueError(f"Unsupported STG version: {anim.version}")

        # +8 f32 fps, +12 u32 frame_count, +16 u32 spec_bytes, +20 u32 bind_bytes
        anim.fps = self._reader.read_float()
        anim.frame_count = self._reader.read_uint32()
        num_components = self._reader.read_uint32()
        bone_indices_size = self._reader.read_uint32()

        if anim.fps > 0 and anim.frame_count > 1:
            anim.duration = (anim.frame_count - 1) / anim.fps

        # Read bone indices
        anim.raw_bone_indices = self._reader.read(bone_indices_size)
        bone_indices = list(anim.raw_bone_indices)

        # Read ALL type bytes (num_components of them)
        anim.raw_bone_types = self._reader.read(num_components)
        bone_types = list(anim.raw_bone_types)

        # Calculate number of animation tracks (triplets)
        num_tracks = num_components // 3

        # Create bone tracks
        # Track mapping: first track with position goes to bone 0,
        # then rotation tracks map to bone_indices in order
        bone_track_map = {}  # bone_index -> STGBoneTrack
        track_to_bone = []  # track_index -> bone_index

        bone_idx_ptr = 0
        for track_idx in range(num_tracks):
            type_offset = track_idx * 3
            t0 = bone_types[type_offset]

            if t0 in (0, 1, 2):
                # Position track - always for bone 0 (root)
                bone_idx = 0
            else:
                # Rotation track - get bone from bone_indices
                if bone_idx_ptr < len(bone_indices):
                    bone_idx = bone_indices[bone_idx_ptr]
                    bone_idx_ptr += 1
                else:
                    bone_idx = 0  # Fallback

            track_to_bone.append(bone_idx)

            if bone_idx not in bone_track_map:
                bone_track_map[bone_idx] = STGBoneTrack(bone_index=bone_idx)

            track = bone_track_map[bone_idx]
            if t0 in (0, 1, 2):
                track.has_position = True
            elif t0 in (3, 4, 5):
                track.has_rotation = True

        # Read frame data
        for frame in range(anim.frame_count):
            for track_idx in range(num_tracks):
                type_offset = track_idx * 3
                t0 = bone_types[type_offset]
                bone_idx = track_to_bone[track_idx]
                track = bone_track_map[bone_idx]

                if t0 in (0, 1, 2):
                    # Position data (3 floats)
                    x = self._reader.read_float()
                    y = self._reader.read_float()
                    z = self._reader.read_float()
                    track.positions.append((x, y, z))
                elif t0 in (3, 4, 5):
                    # Rotation data (3 floats - euler degrees)
                    rx = self._reader.read_float()
                    ry = self._reader.read_float()
                    rz = self._reader.read_float()
                    # Convert to quaternion
                    quat = euler_to_quaternion(rx, ry, rz)
                    track.rotations.append(quat)
                    track.raw_eulers.append((rx, ry, rz))

        anim.bone_tracks = list(bone_track_map.values())
        return anim

    def _parse_old_format(self, anim: STGAnimation) -> STGAnimation:
        """Parse OLD STG format (magic b"STGI" = 0x49475453).

        Produced by the Pterodon 3ds Max plugin stgExp.dle and by some
        legacy/animal assets. Engine path:
        `SKE_BadVersion_Impl_OldSTGFormat` @ logs.dll:0x101078D0.

        Header layout (writer stgExp.dle `StgExp_WriteFile` @ 0x2F61F00):
          +4  u32  version (<=1)
          +8  u32  frame_count
          +12 u32  channel_count   — stream width; rigid `3 + 3·N`
          +16 f32  sec_per_frame   — engine stores `1/sec_per_frame` (= fps)
                                     at runtime `c_ske_stream[+8]`

        Frame data: `frame_count × channel_count` floats. The legacy parser
        ignores the writer's per-bone mask and assumes a fixed layout:
          - first 3 floats/frame = root translation (X, Y, Z) in engine frame
          - remaining `3·N` floats = N bones × 3 Euler degrees in file order
            [slot0 = Y+, slot1 = X_neg, slot2 = Z_neg]
          - bone mapping is IDENTITY: rot-slot i → skeleton bone index i.
        See HANDOFF_pteroengine_animation.md §7, §17.6.
        """
        anim.version = self._reader.read_uint32()
        if anim.version > 1:
            raise ValueError(f"Unsupported STG (OLD) version: {anim.version}")

        anim.frame_count = self._reader.read_uint32()
        channel_count = self._reader.read_uint32()
        sec_per_frame = self._reader.read_float()

        if sec_per_frame <= 0.0:
            raise ValueError(f"Invalid sec_per_frame: {sec_per_frame}")
        anim.fps = 1.0 / sec_per_frame
        if anim.frame_count > 1:
            anim.duration = (anim.frame_count - 1) * sec_per_frame

        # Rigid layout — root XYZ trans + N × 3 Euler per frame.
        if channel_count < 3 or (channel_count - 3) % 3 != 0:
            raise ValueError(
                f"Invalid OLD STG channel_count={channel_count}; "
                f"expected 3 + 3*N (root trans + N rot-bones)"
            )
        num_rot_bones = (channel_count - 3) // 3

        # Bone 0 is the root; it carries the position track AND its own rotation
        # (per engine: rot-slot 0 → bone 0). Additional rot-slots map 1:1 to bones 1..N-1.
        tracks: Dict[int, STGBoneTrack] = {}
        root = STGBoneTrack(bone_index=0, has_position=True)
        tracks[0] = root
        for i in range(num_rot_bones):
            tracks.setdefault(i, STGBoneTrack(bone_index=i)).has_rotation = True

        for _ in range(anim.frame_count):
            # Root translation
            x = self._reader.read_float()
            y = self._reader.read_float()
            z = self._reader.read_float()
            root.positions.append((x, y, z))

            # Per-bone Euler triplets; file order is (Y+, X_neg, Z_neg) —
            # passed directly as (slot0, slot1, slot2) to euler_to_quaternion.
            for i in range(num_rot_bones):
                s0 = self._reader.read_float()
                s1 = self._reader.read_float()
                s2 = self._reader.read_float()
                quat = euler_to_quaternion(s0, s1, s2)
                track = tracks[i]
                track.rotations.append(quat)
                track.raw_eulers.append((s0, s1, s2))

        anim.bone_tracks = list(tracks.values())
        # OLD format has no bind/spec sections — leave roundtrip buffers empty.
        anim.raw_bone_indices = b''
        anim.raw_bone_types = b''
        return anim


def read_stg_file(filepath: str) -> STGAnimation:
    """Read and parse an STG animation file.

    Args:
        filepath: Path to STG file

    Returns:
        Parsed STGAnimation object
    """
    parser = STGParser(filepath)
    return parser.parse()
