# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
MANM Animation Parser

Parses Vietcong MANM (Manual Animation) files used for FPV weapon part
animations (trigger, magazine, bolt, etc.).

Format (reverse-engineered 2026-04-16):
  - Magic: b'MANM' (4 bytes)
  - Header: 11 x uint32 (44 bytes) — version, bone counts, keyframe counts
  - Per bone:
    - Name (null-terminated ASCII string)
    - Keyframe entries: type(u32) + keyframe_index(u32) + data
      - Type 1: Position (3 floats = 12 bytes)
      - Type 2: Rotation quaternion (4 floats = 16 bytes)
      - Type 3: Scale (3 floats = 12 bytes)
    - Between bones: inter-bone header (8 x uint32 = 32 bytes)
"""

import struct
from dataclasses import dataclass, field
from typing import List, Tuple, Optional


@dataclass
class MANMKeyframe:
    """Single keyframe entry."""
    frame: int = 0
    type: int = 0  # 1=position, 2=rotation, 3=scale
    position: Optional[Tuple[float, float, float]] = None
    rotation: Optional[Tuple[float, float, float, float]] = None  # quaternion (x,y,z,w)
    scale: Optional[Tuple[float, float, float]] = None


@dataclass
class MANMBoneTrack:
    """Animation track for one bone/weapon part."""
    name: str = ''
    positions: List[Tuple[int, Tuple[float, float, float]]] = field(default_factory=list)
    rotations: List[Tuple[int, Tuple[float, float, float, float]]] = field(default_factory=list)
    scales: List[Tuple[int, Tuple[float, float, float]]] = field(default_factory=list)

    @property
    def max_frame(self) -> int:
        frames = []
        if self.positions:
            frames.append(max(f for f, _ in self.positions))
        if self.rotations:
            frames.append(max(f for f, _ in self.rotations))
        if self.scales:
            frames.append(max(f for f, _ in self.scales))
        return max(frames) if frames else 0


@dataclass
class MANMAnimation:
    """Parsed MANM animation file."""
    filename: str = ''
    version: int = 0
    num_sections: int = 0
    bone_tracks: List[MANMBoneTrack] = field(default_factory=list)

    @property
    def frame_count(self) -> int:
        if not self.bone_tracks:
            return 0
        return max(t.max_frame for t in self.bone_tracks) + 1


MAGIC = b'MANM'
ENTRY_TYPE_POS = 1
ENTRY_TYPE_ROT = 2
ENTRY_TYPE_SCL = 3


def read_manm_file(filepath: str) -> MANMAnimation:
    """Read and parse a MANM animation file.

    Args:
        filepath: Path to MANM file

    Returns:
        Parsed MANMAnimation object

    Raises:
        ValueError: If file format is invalid
    """
    with open(filepath, 'rb') as f:
        raw = f.read()

    if len(raw) < 48:
        raise ValueError(f"MANM file too small: {len(raw)} bytes")

    # Validate magic
    magic = raw[0:4]
    if magic != MAGIC:
        raise ValueError(f"Invalid MANM magic: {magic.hex()} (expected {MAGIC.hex()})")

    # Parse header (12 x uint32, 48 bytes total including magic)
    header = struct.unpack_from('<12I', raw, 0)
    anim = MANMAnimation()
    anim.filename = filepath
    anim.version = header[1]
    anim.num_sections = header[2]

    print(f"[MANM] File: {filepath}")
    print(f"[MANM] Version: {anim.version}, Sections: {anim.num_sections}")
    print(f"[MANM] Header: {header[3:]}")

    # Parse bone tracks
    # Structure: main_header(36 bytes) + per_bone_header(12 bytes) + name + entries
    # Per-bone header: uint32(0) + uint32(?) + uint32(25=const)
    # First bone header is at offset 36, name at 48.
    # Subsequent bone headers appear between bones (12 bytes before next name).
    off = 36  # Start of first per-bone header
    bone_idx = 0

    while off + 12 < len(raw):
        # Skip per-bone header (3 x uint32 = 12 bytes)
        off += 12

        # Read bone name (null-terminated)
        name_end = raw.find(b'\x00', off, off + 50)
        if name_end < 0 or name_end == off:
            break
        name_bytes = raw[off:name_end]
        if not all(32 <= b < 127 for b in name_bytes):
            break
        bone_name = name_bytes.decode('ascii')
        off = name_end + 1

        track = MANMBoneTrack(name=bone_name)

        # Parse keyframe entries
        while off + 8 <= len(raw):
            entry_type, kf_index = struct.unpack_from('<II', raw, off)

            if entry_type == ENTRY_TYPE_POS:
                if off + 20 > len(raw):
                    break
                vals = struct.unpack_from('<3f', raw, off + 8)
                track.positions.append((kf_index, vals))
                off += 20

            elif entry_type == ENTRY_TYPE_ROT:
                if off + 24 > len(raw):
                    break
                vals = struct.unpack_from('<4f', raw, off + 8)
                track.rotations.append((kf_index, vals))
                off += 24

            elif entry_type == ENTRY_TYPE_SCL:
                if off + 20 > len(raw):
                    break
                vals = struct.unpack_from('<3f', raw, off + 8)
                track.scales.append((kf_index, vals))
                off += 20

            else:
                # Not a keyframe type — next bone's per-bone header starts here
                break

        anim.bone_tracks.append(track)
        print(f"[MANM] Bone '{bone_name}': {len(track.positions)} pos, "
              f"{len(track.rotations)} rot, {len(track.scales)} scl, "
              f"max_frame={track.max_frame}")
        bone_idx += 1

    print(f"[MANM] Parsed {len(anim.bone_tracks)} bones, "
          f"{anim.frame_count} frames")
    return anim
