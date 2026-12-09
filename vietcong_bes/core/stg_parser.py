# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STG Animation Parser

Parses Vietcong STG animation files (Ptero-Engine-II Animation data).

STG Format Structure (verified from IDA analysis of logs.dll):
- Header (24 bytes):
  - Magic: "STG\xFF" (4 bytes)
  - Version: uint32 (0 or 1)
  - Frames per second: float (logs.dll c_ske_stream::Load 0x10107ae0 stores it
    unchanged; the sampler 0x101057b0 computes frame = fps * time and game.dll
    0x10084f80 computes the length as frames / fps)
  - Frame count: uint32 (actual count)
  - Num components: uint32 (number of type bytes = triplets * 3)
  - Bone indices size: uint32 (number of bone index bytes)

- Bone indices: uint8[bone_indices_size] - which skeleton bones are animated
- Bone types: uint8[num_components] - component types (0,1,2=position, 3,4,5=rotation)
  - Processed in triplets of 3 bytes
  - Each triplet = one animation track

- Frame data:
  - For each frame, for each type triplet:
    - Position (types 0,1,2): 3 floats (X, Y, Z)
    - Rotation (types 3,4,5): 3 floats (degrees) - Euler angles

Data size formula: bone_indices_size + num_components * (4 * frame_count + 1)

Euler angles are converted to quaternions in-engine by EulerQuaternion
(logs.dll 0x1008d2a0), see core/anim_math.py.

Old format (magic "STGI", logs.dll 0x101078d0; the first-person weapon
animations of the hands, the animals and the claymore trap):
- Header (20 bytes): magic "STGI", version uint32 (0 or 1), frame count
  uint32, values per frame uint32, SECONDS per frame float (the stream keeps
  1.0 / value as its rate).
- Frame data: per frame the values of one BVH frame: the root position
  triplet, then one Euler triplet (degrees, same order as above) per animated
  bone. The engine numbers the entries 0, 1, 2, ... (the root takes the
  position and the first rotation); they are the bones in the order of their
  BVH channel numbers in the BES skeleton (chunk 0x52), which is how the
  game's own skeletons and the files line up (HANDS_US.BES: 39 animated bones,
  120 values = 3 + 39 * 3).
"""

import struct
import math
from dataclasses import dataclass, field
from typing import Dict, List, Tuple, Optional
from ..utils.binary_utils import BinaryReader
from .anim_math import engine_euler_to_quat


@dataclass
class STGBoneTrack:
    """One entry of the STG index table (an engine bone slot) and its data.

    The same slot may appear in several entries; the engine blends them in
    file order (WeightedBlendSampler::Blend 0x101057b0).
    """
    bone_index: int  # engine slot
    has_position: bool = False
    has_rotation: bool = False
    positions: List[Tuple[float, float, float]] = field(default_factory=list)  # raw stream triplets
    rotations: List[Tuple[float, float, float, float]] = field(default_factory=list)  # Quaternions
    position_first: bool = True  # triplet order inside the entry
    # Euler triplets as read (degrees); the writer uses them when they still
    # match `rotations`, so an unedited file is written back byte for byte
    eulers: List[Tuple[float, float, float]] = field(default_factory=list)


@dataclass
class STGAnimation:
    """Parsed STG animation data."""
    filename: str = ''
    format: str = 'STG'  # 'STG' (magic STG\xFF) or 'STGI' (old format)
    version: int = 1
    fps: float = 25.0  # Header +0x08 (frames per second; STGI stores 1 / fps)
    frame_count: int = 0
    bone_tracks: List[STGBoneTrack] = field(default_factory=list)

    # Raw data for roundtrip
    raw_bone_indices: bytes = b''
    raw_bone_types: bytes = b''

    @property
    def duration(self) -> float:
        """Playback length in seconds (game.dll 0x10084f80: frames / fps)."""
        return self.frame_count / self.fps if self.fps > 0 else 0.0


def triplet_kind(type_byte: int) -> str:
    """Kind of an STG triplet by its first type byte (c_ske_stream::Load):
    0..2 position, 3..5 Euler rotation, anything else is skipped."""
    if type_byte <= 2:
        return 'pos'
    if type_byte <= 5:
        return 'rot'
    return 'skip'


def euler_to_quaternion(a0: float, a1: float, a2: float) -> Tuple[float, float, float, float]:
    """Convert an STG Euler triplet (degrees) to the engine quaternion (w, x, y, z).

    Exactly logs.dll EulerQuaternion 0x1008d2a0: q = Qz(-a2) * Qx(-a1) * Qy(+a0)
    (Hamilton product). With the BES channel order the triplet is the BVH
    (Zrotation, Xrotation, Yrotation) of the bone.
    """
    return engine_euler_to_quat(a0, a1, a2)


class STGParser:
    """Parser for STG animation files."""

    MAGIC_NEW = b'STG\xFF'  # 0xFF475453 little-endian
    MAGIC_OLD = b'STGI'     # 0x49475453 little-endian

    def __init__(self, filepath: str, node_layouts: Optional[Dict[int, List[int]]] = None):
        """
        Args:
            filepath: STG file
            node_layouts: optional {slot: channel types} from the BES skeleton
                (0/1/2 = position channel, 6 = rotation), which decides how many
                triplets each index entry consumes, as in the engine.
        """
        self.filepath = filepath
        self.node_layouts = node_layouts or {}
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
        """Parse new STG format (STG\xFF magic)."""
        # Version
        anim.version = self._reader.read_uint32()
        if anim.version > 1:
            raise ValueError(f"Unsupported STG version: {anim.version}")

        # Header structure (verified from IDA analysis):
        # 0x08: fps (float) - frames per second
        # 0x0C: frame_count (uint32) - actual frame count
        # 0x10: num_components (uint32) - number of type bytes (triplets * 3)
        # 0x14: bone_indices_size (uint32) - number of bone index bytes

        anim.fps = self._reader.read_float()
        anim.frame_count = self._reader.read_uint32()  # Actual count (not minus 1!)
        num_components = self._reader.read_uint32()
        bone_indices_size = self._reader.read_uint32()

        # Read bone indices
        anim.raw_bone_indices = self._reader.read(bone_indices_size)
        bone_indices = list(anim.raw_bone_indices)

        # Read ALL type bytes (num_components of them)
        anim.raw_bone_types = self._reader.read(num_components)
        bone_types = list(anim.raw_bone_types)

        # Number of triplets per frame
        num_triplets = num_components // 3
        kinds = [triplet_kind(bone_types[t * 3]) for t in range(num_triplets)]

        # Each index entry consumes the channels of its bone in the BES
        # skeleton (Blend 0x101057b0 uses the node channel count); without the
        # skeleton a position triplet is followed by the rotation of the same
        # bone (all shipped files).
        entries = []  # (track, [triplet indices])
        cursor = 0
        for slot in bone_indices:
            if cursor >= num_triplets:
                break
            layout = self.node_layouts.get(slot)
            if layout is not None:
                want = sum(1 for t in layout if t == 6) + (1 if any(t < 3 for t in layout) else 0)
            elif kinds[cursor] == 'pos' and cursor + 1 < num_triplets and kinds[cursor + 1] == 'rot':
                want = 2
            else:
                want = 1
            used = list(range(cursor, min(cursor + want, num_triplets)))
            cursor += len(used)
            track = STGBoneTrack(bone_index=slot)
            track.has_position = any(kinds[t] == 'pos' for t in used)
            track.has_rotation = any(kinds[t] == 'rot' for t in used)
            track.position_first = not used or kinds[used[0]] != 'rot'
            entries.append((track, used))
        if cursor < num_triplets:
            print(f"Warning: {num_triplets - cursor} STG triplets without index entry in {self.filepath}")

        # Read frame data
        owner = {}
        for track, used in entries:
            for t in used:
                owner[t] = track
        for frame in range(anim.frame_count):
            values = struct.unpack('<%df' % num_components, self._reader.read(4 * num_components))
            for t in range(num_triplets):
                triplet = tuple(values[t * 3:t * 3 + 3])
                track = owner.get(t)
                if track is None or kinds[t] == 'skip':
                    continue
                if kinds[t] == 'pos':
                    track.positions.append(triplet)
                else:
                    track.eulers.append(triplet)
                    track.rotations.append(euler_to_quaternion(*triplet))

        anim.bone_tracks = [track for track, _used in entries]
        return anim

    def _parse_old_format(self, anim: STGAnimation) -> STGAnimation:
        """Parse the old STG format (STGI magic), as logs.dll 0x101078d0.

        Track i is engine entry i: the root (position and rotation) first,
        then one rotation per animated bone in BVH channel order; bone_index
        holds that entry number, not a named slot.
        """
        anim.format = 'STGI'
        anim.version = self._reader.read_uint32()
        if anim.version > 1:
            raise ValueError(f"Unsupported STGI version: {anim.version}")
        anim.frame_count = self._reader.read_uint32()
        values = self._reader.read_uint32()
        seconds_per_frame = self._reader.read_float()
        anim.fps = 1.0 / seconds_per_frame if seconds_per_frame > 0 else 25.0
        if values < 3:
            raise ValueError(f"STGI frame with {values} values, the root position needs 3")
        rotations = (values - 3) // 3
        if (values - 3) % 3:
            print(f"Warning: {(values - 3) % 3} values per frame left over in {self.filepath}")

        tracks = [STGBoneTrack(bone_index=i, has_rotation=True) for i in range(rotations)]
        if tracks:
            tracks[0].has_position = True

        data = self._reader.read(4 * values * anim.frame_count)
        if len(data) < 4 * values * anim.frame_count:
            raise ValueError(f"STGI file ends early: {len(data)} bytes of frame data, "
                             f"{4 * values * anim.frame_count} expected")
        frame_format = '<%df' % values
        for frame in range(anim.frame_count):
            row = struct.unpack_from(frame_format, data, 4 * values * frame)
            if tracks:
                tracks[0].positions.append(tuple(row[0:3]))
            for i, track in enumerate(tracks):
                triplet = tuple(row[3 + 3 * i:6 + 3 * i])
                track.eulers.append(triplet)
                track.rotations.append(euler_to_quaternion(*triplet))

        anim.bone_tracks = tracks
        return anim


def read_stg_file(filepath: str, node_layouts: Optional[Dict[int, List[int]]] = None) -> STGAnimation:
    """Read and parse an STG animation file.

    Args:
        filepath: Path to STG file
        node_layouts: optional {slot: channel types} from the BES skeleton

    Returns:
        Parsed STGAnimation object
    """
    parser = STGParser(filepath, node_layouts)
    return parser.parse()
