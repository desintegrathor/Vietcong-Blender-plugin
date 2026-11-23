# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Writer

Writes Vietcong STG animation files (Ptero-Engine-II Animation data).
"""

import struct
import math
from typing import List, Tuple
from .stg_parser import STGAnimation, STGBoneTrack
from .anim_math import engine_quat_to_euler


def quaternion_to_euler(w: float, x: float, y: float, z: float) -> Tuple[float, float, float]:
    """Convert an engine quaternion back to the STG Euler triplet (degrees).

    Exact inverse of EulerQuaternion (logs.dll 0x1008d2a0), see
    core/anim_math.py engine_quat_to_euler.
    """
    return engine_quat_to_euler((w, x, y, z))


class STGWriter:
    """Writer for STG animation files."""

    MAGIC = b'STG\xFF'

    def __init__(self, anim: STGAnimation):
        """Initialize writer.

        Args:
            anim: Animation data to write
        """
        self.anim = anim

    def write(self, filepath: str):
        """Write animation to STG file.

        Args:
            filepath: Output file path
        """
        with open(filepath, 'wb') as f:
            self._write_to_file(f)

    def _write_to_file(self, f):
        """Write animation data to file object."""
        # Prepare track data
        position_tracks = []
        rotation_tracks = []

        for track in self.anim.bone_tracks:
            if track.has_position and track.positions:
                position_tracks.append(track)
            if track.has_rotation and track.rotations:
                rotation_tracks.append(track)

        # Build bone_indices (only for rotation tracks, position is always bone 0)
        bone_indices = bytes([t.bone_index for t in rotation_tracks])

        # Build bone_types (triplets)
        # Position tracks: 0, 1, 2
        # Rotation tracks: 3, 4, 5
        bone_types = bytearray()
        for _ in position_tracks:
            bone_types.extend([0, 1, 2])
        for _ in rotation_tracks:
            bone_types.extend([3, 4, 5])

        num_tracks = len(position_tracks) + len(rotation_tracks)
        num_components = num_tracks * 3

        # Write header
        f.write(self.MAGIC)
        f.write(struct.pack('<I', self.anim.version))
        f.write(struct.pack('<f', self.anim.fps))  # +0x08 frames per second
        f.write(struct.pack('<I', self.anim.frame_count))
        f.write(struct.pack('<I', num_components))
        f.write(struct.pack('<I', len(bone_indices)))

        # Write bone indices
        f.write(bone_indices)

        # Write bone types
        f.write(bytes(bone_types))

        # Write frame data
        for frame_idx in range(self.anim.frame_count):
            # Position tracks first
            for track in position_tracks:
                if frame_idx < len(track.positions):
                    pos = track.positions[frame_idx]
                else:
                    pos = (0.0, 0.0, 0.0)
                f.write(struct.pack('<fff', pos[0], pos[1], pos[2]))

            # Rotation tracks
            for track in rotation_tracks:
                if frame_idx < len(track.rotations):
                    quat = track.rotations[frame_idx]
                    # Convert quaternion back to Euler angles
                    euler = quaternion_to_euler(quat[0], quat[1], quat[2], quat[3])
                else:
                    euler = (0.0, 0.0, 0.0)
                f.write(struct.pack('<fff', euler[0], euler[1], euler[2]))


def write_stg_file(filepath: str, anim: STGAnimation):
    """Write an STG animation file.

    Args:
        filepath: Output file path
        anim: Animation data to write
    """
    writer = STGWriter(anim)
    writer.write(filepath)
