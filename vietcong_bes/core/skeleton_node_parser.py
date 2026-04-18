# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""BES SKELETON_NODE (0x52) chunk parser.

Parses `raw_iske_mesh_data` (payload of chunk 0x51) into structured bone
entries. Each bone has:
  - name (e.g. 'Hips', 'LeftHip')
  - parent opcode (meaning not fully understood; 3 for root, 2/4 for others)
  - `pos` (3×f32) — bone's local LENGTH vector (head→tail), scaled by skeleton_scale
  - 6×u32 sort keys for animation track schema
  - M1, M2 (4×4 row-major) — rest matrices. `M_rest = M1 @ M2`.

Verified against `logs.dll` disassembly — see HANDOFF §11 and §13.

Rest rotation is IDENTITY for every observed bone in BES v0005 character files;
only the translation component of M_rest differs. Head position in world =
`M_rest[3][0..2]`. The `pos` length vector appears NOT to match Blender-style
tail offsets directly; prefer deriving tail from the next bone's head position
(cosmetic only — deform math uses matrix_local).

Layout of one 0x52 chunk PAYLOAD (after 8-byte chunk header):
    +0    u32  opcode
    +4    u32  name_len
    +8    name[name_len]  (no null terminator in file; sometimes includes \\0)
    +X    3×f32 pos                                              (12 B)
    +X+12 u32 unknown (non-zero for non-root; purpose unclear)    (4 B)
    +X+16 6×u32 sort_keys (low u16 is the value)                 (24 B)
    +X+40 4×4 f32 M1 row-major                                   (64 B)
    +X+104 4×4 f32 M2 row-major                                  (64 B)
    +X+168 nested 0x52 child chunks + other sibling chunks (0x54)
"""

import struct
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass
class BESBone:
    """One parsed SKELETON_NODE entry."""
    name: str
    depth: int
    opcode: int
    parent_name: Optional[str] = None
    pos: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    unknown_u32: int = 0
    sort_keys: List[int] = field(default_factory=list)
    m1: List[List[float]] = field(default_factory=list)   # 4×4 row-major
    m2: List[List[float]] = field(default_factory=list)   # 4×4 row-major

    @property
    def m_rest(self) -> List[List[float]]:
        """M_rest = M1 @ M2 (row-major, per handoff §13)."""
        return _matmul4(self.m1, self.m2)

    @property
    def head_world(self) -> Tuple[float, float, float]:
        """World head position = M_rest[3][0..2]."""
        m = self.m_rest
        return (m[3][0], m[3][1], m[3][2])


def _read_u32(data: bytes, off: int) -> int:
    return struct.unpack_from('<I', data, off)[0]


def _read_f32(data: bytes, off: int) -> float:
    return struct.unpack_from('<f', data, off)[0]


def _read_matrix4(data: bytes, off: int) -> List[List[float]]:
    vals = struct.unpack_from('<16f', data, off)
    return [list(vals[i * 4:(i + 1) * 4]) for i in range(4)]


def _matmul4(a, b):
    if not a or not b:
        return [[0.0] * 4 for _ in range(4)]
    return [
        [sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)]
        for i in range(4)
    ]


# The raw_iske_mesh_data blob (payload of chunk 0x51) begins with a small
# skeleton-level header before the first 0x52 chunk:
#   +0  u32 mesh_count
#   +4  u32 filename_len
#   +8  char[filename_len] skeleton filename (includes trailing \0)
#   +F  f32 scale            (e.g. 0.0096665705 ≈ 1/103.45)
#   +F+4..+F+20 4 × u32      (unknown — counts / flags)
#   +F+20 first 0x52 chunk header (u32 type=0x52, u32 size)
def parse_skeleton_from_raw(raw: bytes) -> Tuple[float, List[BESBone]]:
    """Parse bones out of a raw ISKE_MESH (0x51) payload.

    Returns (skeleton_scale, bones). `bones` is a flat list in depth-first order.
    """
    if len(raw) < 28:
        return (1.0, [])

    filename_len = _read_u32(raw, 4)
    after_name = 8 + filename_len
    if after_name + 20 > len(raw):
        return (1.0, [])

    skeleton_scale = _read_f32(raw, after_name)
    first_chunk_off = after_name + 20

    bones: List[BESBone] = []
    _walk_bone_chunks(raw, first_chunk_off, len(raw), depth=0,
                      parent_name=None, bones=bones)
    return (skeleton_scale, bones)


_KNOWN_CHUNK_TYPES = (0x52, 0x53, 0x54)


def _find_next_chunk(raw: bytes, start: int, end: int) -> int:
    """Scan forward from `start` to find the next plausible chunk header
    (0x52 / 0x53 / 0x54). Returns the offset, or `end` if none found.

    Each bone's 0x52 chunk may contain opaque metadata (up to ~2.5 KB of
    track-ID cascade / mesh data) between the 168 B body and its sibling 0x54 /
    nested 0x52. We can't parse that metadata's meaning but we can skip it by
    finding the next chunk boundary.
    """
    for off in range(start, max(start, end - 8) + 1):
        t = _read_u32(raw, off)
        if t not in _KNOWN_CHUNK_TYPES:
            continue
        s = _read_u32(raw, off + 4)
        if s < 8 or off + s > end:
            continue
        # Extra sanity for 0x52 bones: name must be short ASCII
        if t == 0x52 and off + 12 <= end:
            nlen = _read_u32(raw, off + 12)
            if nlen > 64:
                continue
        return off
    return end


def _walk_bone_chunks(raw: bytes, off: int, end: int, depth: int,
                      parent_name: Optional[str], bones: List[BESBone]) -> None:
    """Walk sibling chunks at this level. Appends each bone; recurses into children.

    Between chunks, skips opaque metadata by scanning for the next valid chunk header.
    """
    while off + 8 <= end:
        # If current offset isn't a known chunk, scan forward to find one
        chunk_type = _read_u32(raw, off)
        if chunk_type not in _KNOWN_CHUNK_TYPES:
            off = _find_next_chunk(raw, off, end)
            if off >= end:
                return
            chunk_type = _read_u32(raw, off)

        total_size = _read_u32(raw, off + 4)
        if total_size < 8 or off + total_size > end:
            return
        payload_off = off + 8
        payload_end = off + total_size

        if chunk_type == 0x52:
            bone, children_off = _parse_one_bone_header(
                raw, payload_off, total_size - 8, depth=depth, parent_name=parent_name
            )
            if bone is not None:
                bones.append(bone)
                _walk_bone_chunks(raw, children_off, payload_end, depth + 1,
                                  parent_name=bone.name, bones=bones)

        off += total_size


def _parse_one_bone_header(raw: bytes, off: int, size: int, depth: int,
                           parent_name: Optional[str]) -> Tuple[Optional[BESBone], int]:
    """Parse the fixed-size bone header. Returns (bone, offset_of_children_region)."""
    end = off + size
    c = off
    if c + 8 > end:
        return (None, c)

    opcode = _read_u32(raw, c); c += 4
    name_len = _read_u32(raw, c); c += 4
    if name_len > 64 or c + name_len > end:
        return (None, c)

    name = raw[c:c + name_len].decode('ascii', errors='replace').rstrip('\0')
    c += name_len

    if c + 168 > end:
        return (None, c)

    pos = struct.unpack_from('<3f', raw, c); c += 12
    unknown = _read_u32(raw, c); c += 4
    sort_keys = [_read_u32(raw, c + i * 4) & 0xFFFF for i in range(6)]; c += 24
    m1 = _read_matrix4(raw, c); c += 64
    m2 = _read_matrix4(raw, c); c += 64

    return (BESBone(
        name=name,
        depth=depth,
        opcode=opcode,
        parent_name=parent_name,
        pos=(pos[0], pos[1], pos[2]),
        unknown_u32=unknown,
        sort_keys=sort_keys,
        m1=m1,
        m2=m2,
    ), c)
