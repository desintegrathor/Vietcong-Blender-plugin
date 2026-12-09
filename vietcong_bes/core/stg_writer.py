# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Writer

Writes Vietcong STG animation files (Ptero-Engine-II Animation data).
"""

import struct
import math
from typing import List, Tuple
from .stg_parser import STGAnimation, STGBoneTrack, euler_to_quaternion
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
    MAGIC_OLD = b'STGI'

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
        if self.anim.format == 'STGI':
            self._write_old_format(f)
        else:
            self._write_new_format(f)

    def _write_old_format(self, f):
        """Old format (STGI, read by logs.dll 0x101078d0).

        The tracks are the engine entries 0, 1, 2, ... in order: the first one
        is the root and gives the position triplet, every track one Euler
        triplet. A missing key is written as the bind pose (zeros).
        """
        tracks = sorted(self.anim.bone_tracks, key=lambda t: t.bone_index)
        if [t.bone_index for t in tracks] != list(range(len(tracks))):
            raise ValueError("STGI entries must be numbered 0, 1, 2, ... without gaps")
        values = 3 + 3 * len(tracks)
        seconds_per_frame = 1.0 / self.anim.fps if self.anim.fps > 0 else 0.04

        f.write(self.MAGIC_OLD)
        f.write(struct.pack('<IIIf', self.anim.version, self.anim.frame_count, values,
                            seconds_per_frame))
        eulers = [self._track_eulers(t) for t in tracks]
        root = tracks[0] if tracks else None
        frame_format = '<%df' % values
        for frame_idx in range(self.anim.frame_count):
            row = []
            if root is not None and root.has_position and frame_idx < len(root.positions):
                row.extend(root.positions[frame_idx])
            else:
                row.extend((0.0, 0.0, 0.0))
            for values_of_track in eulers:
                if frame_idx < len(values_of_track):
                    row.extend(values_of_track[frame_idx])
                else:
                    row.extend((0.0, 0.0, 0.0))
            f.write(struct.pack(frame_format, *row))

    def _write_new_format(self, f):
        """Write animation data to file object.

        One index entry per track, in track order. Each entry writes its own
        triplets (position and/or rotation, in its stored order), which is
        how the engine consumes them: every index entry takes the channels of
        its bone (WeightedBlendSampler::Blend 0x101057b0).
        """
        entries = []  # (track, ['pos'/'rot' ...])
        for track in self.anim.bone_tracks:
            kinds = []
            if track.has_position:
                kinds.append('pos')
            if track.has_rotation:
                kinds.append('rot')
            if not track.position_first:
                kinds.reverse()
            if kinds:
                entries.append((track, kinds))

        bone_indices = bytes([t.bone_index for t, _kinds in entries])

        # Types per triplet: position 0, 1, 2 / rotation 3, 4, 5
        bone_types = bytearray()
        for _track, kinds in entries:
            for kind in kinds:
                bone_types.extend([0, 1, 2] if kind == 'pos' else [3, 4, 5])

        num_components = len(bone_types)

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

        # Euler triplets: reuse the ones read from the file while they still
        # describe the stored quaternions (exact round trip)
        eulers = {}
        for track, kinds in entries:
            if 'rot' in kinds:
                eulers[id(track)] = self._track_eulers(track)

        # Write frame data
        for frame_idx in range(self.anim.frame_count):
            for track, kinds in entries:
                for kind in kinds:
                    if kind == 'pos':
                        if frame_idx < len(track.positions):
                            pos = track.positions[frame_idx]
                        else:
                            pos = (0.0, 0.0, 0.0)
                        f.write(struct.pack('<fff', pos[0], pos[1], pos[2]))
                    else:
                        values = eulers[id(track)]
                        euler = values[frame_idx] if frame_idx < len(values) else (0.0, 0.0, 0.0)
                        f.write(struct.pack('<fff', euler[0], euler[1], euler[2]))

    @staticmethod
    def _track_eulers(track) -> list:
        result = []
        for i, quat in enumerate(track.rotations):
            if i < len(track.eulers):
                stored = track.eulers[i]
                if euler_to_quaternion(*stored) == tuple(quat):
                    result.append(stored)
                    continue
            result.append(quaternion_to_euler(quat[0], quat[1], quat[2], quat[3]))
        return result


def write_stg_file(filepath: str, anim: STGAnimation):
    """Write an STG animation file.

    Args:
        filepath: Output file path
        anim: Animation data to write
    """
    writer = STGWriter(anim)
    writer.write(filepath)
