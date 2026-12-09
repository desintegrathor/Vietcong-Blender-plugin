# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
BES skeleton chunks 0x51 / 0x52 (character models).

Layout from the byte-matched logs.dll skeletal chunk reader Fn1008f8d0
(0x1008f8d0); chunk size includes the 8-byte header.

0x51 skeleton root (inside the 0x50 "Skeleton Object" node, after its children):
    u32 kids, u32 name_len, name[name_len] (1 byte if name_len <= 1),
    f32 scale (multiplies every bone offset), u32 channel word (low 16 bits
    used; the stream scalar count, 0x3F for the shipped characters),
    kids child chunks (0x52 bones, 0x53 collision), then trailing chunks.

0x52 bone:
    u32 kids, u32 name_len, name, u32 record_count, f32 offset[3] (parent
    relative, unscaled), u32 channel[6] (posX, posY, posZ, rotX, rotY, rotZ;
    1-based scalar position in the BVH frame, 0 = not animated),
    f32 matrix1[16], f32 matrix2[16] (row-major D3D; matrix1 is the bone's
    local rotation in the bind pose, matrix2 the parent's world rotation in it
    with the bone's own world head as translation; identity rotations for the
    characters, a pose for the hands and the animals, see
    anim_math.engine_to_bind_relative), record_count skin records, kids child chunks
    (0x52 bones, 0x54 bone collision).

Skin record:
    u32 ordinal (child index in the 0x50 node), u32 part (mesh index,
    0xFFFFFFFF = none), u32 count (bit 31 = hardware palette data exists),
    u32 index[n], f32 weight[n].
    The records of bone C are expressed relative to the parent of C and are
    deformed by the parent pose (COM_MSHDEF_SetMatricesPointers 0x10092320).

Bone slots: the engine assigns a fixed slot to each bone by exact
(case-sensitive) name; STG index tables and vertex palette indices use it.
"""

import struct
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Tuple, Union

CHUNK_SKELETON = 0x51
CHUNK_BONE = 0x52
CHUNK_SKELETON_COLLISION = 0x53
CHUNK_BONE_COLLISION = 0x54
CHUNK_RECORD_TABLE = 0x55

HARDWARE_FLAG = 0x80000000
NO_PART = 0xFFFFFFFF

# Name -> slot (Fn1008f8d0; names read from logs.dll 0x101778a4)
NAMED_SLOTS: Dict[str, int] = {
    'Hips': 0x00, 'LeftHip': 0x01, 'LeftKnee': 0x02, 'LeftAnkle': 0x03, 'LFoot': 0x04,
    'RightHip': 0x06, 'RightKnee': 0x07, 'RightAnkle': 0x08, 'RFoot': 0x09,
    'Chest': 0x0B, 'LeftCollar': 0x0C, 'LeftShoulder': 0x0D, 'LeftElbow': 0x0E,
    'LeftWrist': 0x0F, 'RightCollar': 0x11, 'RightShoulder': 0x12, 'RightElbow': 0x13,
    'RightWrist': 0x14, 'Neck': 0x16, 'Head': 0x17, 'Weapon': 0x19,
}
# Unnamed child of these slots gets slot + 1
END_SLOT_PARENTS = {0x04: 0x05, 0x09: 0x0A, 0x0F: 0x10, 0x14: 0x15, 0x17: 0x18, 0x19: 0x1A}
OTHER_SLOT = 0x1B
SLOT_NAMES: Dict[int, str] = {v: k for k, v in NAMED_SLOTS.items()}


def slot_for_name(name: str, parent_slot: Optional[int]) -> int:
    """Slot index exactly as the engine assigns it (Fn1008f8d0)."""
    if name in NAMED_SLOTS:
        return NAMED_SLOTS[name]
    if parent_slot is not None:
        return END_SLOT_PARENTS.get(parent_slot, OTHER_SLOT)
    return OTHER_SLOT


def channel_layout(channels: List[int]) -> Tuple[int, List[int]]:
    """(pose buffer offset, channel types) as SetName in Fn1008f8d0 derives them.

    Types: 0/1/2 = position x/y/z channel, 6 = rotation (one quaternion).
    """
    keys = [c & 0xFFFF for c in channels]
    types: List[int] = []
    previous = 0
    grouped = False
    for step in range(6):
        if not keys[step]:
            continue
        selected = 0
        minimum = 0xFFFF
        for probe in range(6):
            if keys[probe] and previous < keys[probe] < minimum:
                minimum = keys[probe]
                selected = probe
        previous = minimum
        if selected < 3:
            types.append(selected)
        elif not grouped:
            grouped = True
            types.append(6)
    nonzero = [k for k in keys if k]
    if not nonzero:
        return (0, [])
    code = min(nonzero) - 1
    offset = ((code - 3) // 3) * 16 + 12 if code >= 3 else code * 4
    return (offset, types)


@dataclass
class SkinRecord:
    ordinal: int
    part: int
    hardware: bool
    indices: List[int] = field(default_factory=list)
    weights: List[float] = field(default_factory=list)


@dataclass
class RawChunk:
    """Chunk kept byte-for-byte (0x53, 0x54, 0x55 and unknown types)."""
    type: int
    data: bytes  # complete chunk including the 8-byte header


@dataclass
class SkeletonBone:
    name: str
    name_raw: bytes
    slot: int
    offset: Tuple[float, float, float]
    channels: List[int]  # six u32 words as stored
    matrix1: List[float]
    matrix2: List[float]
    records: List[SkinRecord] = field(default_factory=list)
    children: List[Union['SkeletonBone', RawChunk]] = field(default_factory=list)
    trailing: bytes = b''
    parent: Optional['SkeletonBone'] = field(default=None, repr=False, compare=False)

    @property
    def bone_children(self) -> List['SkeletonBone']:
        return [c for c in self.children if isinstance(c, SkeletonBone)]

    @property
    def head(self) -> Tuple[float, float, float]:
        """World bind position (translation of matrix2)."""
        return (self.matrix2[12], self.matrix2[13], self.matrix2[14])

    def channel_layout(self) -> Tuple[int, List[int]]:
        """(pose buffer offset, channel types), see channel_layout()."""
        return channel_layout(self.channels)


@dataclass
class SkeletonTree:
    name: str
    name_raw: bytes
    scale: float
    channel_word: int
    children: List[Union[SkeletonBone, RawChunk]] = field(default_factory=list)
    trailing: bytes = b''

    @property
    def roots(self) -> List[SkeletonBone]:
        return [c for c in self.children if isinstance(c, SkeletonBone)]

    def bones(self) -> Iterator[SkeletonBone]:
        """All bones depth-first in file order."""
        stack = list(reversed(self.roots))
        while stack:
            bone = stack.pop()
            yield bone
            stack.extend(reversed(bone.bone_children))

    def bones_by_slot(self) -> Dict[int, SkeletonBone]:
        """First bone for each slot (slot 0x1B may repeat)."""
        result: Dict[int, SkeletonBone] = {}
        for bone in self.bones():
            result.setdefault(bone.slot, bone)
        return result


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _u32(data: bytes, pos: int) -> int:
    return struct.unpack_from('<I', data, pos)[0]


def _name(data: bytes, pos: int) -> Tuple[str, bytes, int]:
    length = _u32(data, pos)
    pos += 4
    used = length if length > 1 else 1
    raw = data[pos:pos + used]
    text = raw.split(b'\x00')[0].decode('latin-1') if length > 1 else ''
    return text, data[pos - 4:pos + used], pos + used


def _parse_child(data: bytes, pos: int, parent: Optional[SkeletonBone]):
    ctype, size = _u32(data, pos), _u32(data, pos + 4)
    if size < 8 or pos + size > len(data):
        raise ValueError(f'Bad skeleton chunk 0x{ctype:x} size {size} at {pos}')
    if ctype == CHUNK_BONE:
        return _parse_bone(data, pos, size, parent), pos + size
    return RawChunk(ctype, data[pos:pos + size]), pos + size


def _parse_bone(data: bytes, start: int, size: int, parent: Optional[SkeletonBone]) -> SkeletonBone:
    end = start + size
    pos = start + 8
    kids = _u32(data, pos)
    name, name_raw, pos = _name(data, pos + 4)
    record_count = _u32(data, pos)
    pos += 4
    offset = struct.unpack_from('<3f', data, pos)
    pos += 12
    channels = list(struct.unpack_from('<6I', data, pos))
    pos += 24
    matrix1 = list(struct.unpack_from('<16f', data, pos))
    pos += 64
    matrix2 = list(struct.unpack_from('<16f', data, pos))
    pos += 64
    bone = SkeletonBone(
        name=name, name_raw=name_raw,
        slot=slot_for_name(name, parent.slot if parent else None),
        offset=offset, channels=channels, matrix1=matrix1, matrix2=matrix2,
        parent=parent,
    )
    for _ in range(record_count):
        ordinal, part, count = struct.unpack_from('<3I', data, pos)
        pos += 12
        n = count & ~HARDWARE_FLAG
        indices = list(struct.unpack_from(f'<{n}I', data, pos))
        pos += 4 * n
        weights = list(struct.unpack_from(f'<{n}f', data, pos))
        pos += 4 * n
        bone.records.append(SkinRecord(ordinal, part, bool(count & HARDWARE_FLAG), indices, weights))
    for _ in range(kids):
        child, pos = _parse_child(data, pos, bone)
        bone.children.append(child)
    bone.trailing = data[pos:end]
    return bone


def parse_skeleton(body: bytes) -> SkeletonTree:
    """Parse the data of a 0x51 chunk (without its 8-byte header)."""
    data = struct.pack('<II', CHUNK_SKELETON, len(body) + 8) + body
    pos = 8
    kids = _u32(data, pos)
    name, name_raw, pos = _name(data, pos + 4)
    scale, channel_word = struct.unpack_from('<fI', data, pos)
    pos += 8
    tree = SkeletonTree(name=name, name_raw=name_raw, scale=scale, channel_word=channel_word)
    for _ in range(kids):
        child, pos = _parse_child(data, pos, None)
        tree.children.append(child)
    tree.trailing = data[pos:]
    return tree


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def _name_bytes(name: str, name_raw: bytes) -> bytes:
    if name_raw:
        return name_raw
    encoded = name.encode('latin-1') + b'\x00'
    return struct.pack('<I', len(encoded)) + encoded


def _child_bytes(child) -> bytes:
    if isinstance(child, SkeletonBone):
        return serialize_bone(child)
    return child.data


def serialize_bone(bone: SkeletonBone) -> bytes:
    parts = [struct.pack('<I', len(bone.children)), _name_bytes(bone.name, bone.name_raw),
             struct.pack('<I', len(bone.records)), struct.pack('<3f', *bone.offset),
             struct.pack('<6I', *bone.channels), struct.pack('<16f', *bone.matrix1),
             struct.pack('<16f', *bone.matrix2)]
    for rec in bone.records:
        n = len(rec.indices)
        count = n | (HARDWARE_FLAG if rec.hardware else 0)
        parts.append(struct.pack('<3I', rec.ordinal, rec.part, count))
        parts.append(struct.pack(f'<{n}I', *rec.indices))
        parts.append(struct.pack(f'<{n}f', *rec.weights))
    parts.extend(_child_bytes(c) for c in bone.children)
    parts.append(bone.trailing)
    body = b''.join(parts)
    return struct.pack('<II', CHUNK_BONE, len(body) + 8) + body


def serialize_skeleton(tree: SkeletonTree) -> bytes:
    """Data of a 0x51 chunk (without its 8-byte header)."""
    parts = [struct.pack('<I', len(tree.children)), _name_bytes(tree.name, tree.name_raw),
             struct.pack('<fI', tree.scale, tree.channel_word)]
    parts.extend(_child_bytes(c) for c in tree.children)
    parts.append(tree.trailing)
    return b''.join(parts)


# ---------------------------------------------------------------------------
# Skinning
# ---------------------------------------------------------------------------
#
# A vertex listed in the records of bone C (or carrying palette slot C in its
# FVF data) is deformed by the pose of the PARENT of C:
# COM_MSHDEF_SetMatricesPointers 0x10092320 builds palette[i] from
# bone_i.parent.matrix (the bone itself when it has no parent), and the
# reader pre-transforms the record vertices with the parent's inverse bind.
# In Blender terms the vertex group of a bone P collects the records stored
# in the children of P.

def deforming_bone(bone: SkeletonBone) -> SkeletonBone:
    """Bone whose pose deforms the records/palette slot of `bone`."""
    return bone.parent if bone.parent is not None else bone


def fvf_influences(weights: List[float], indices: List[int]) -> List[Tuple[int, float]]:
    """Per-vertex (palette slot, weight) pairs from D3D FVF blend data.

    The FVF stores len(weights) explicit betas plus packed UBYTE4 indices;
    the last influence carries the implicit weight 1 - sum(weights) (D3D
    rule, confirmed by the shipped characters). Zero weights are dropped,
    slot 0 (Hips) is a real bone, not padding.
    """
    full = list(weights) + [1.0 - sum(weights)]
    result = []
    for i, w in enumerate(full):
        if i < len(indices) and w > 1e-7:
            result.append((indices[i], w))
    return result


def encode_fvf_influences(influences: List[Tuple[int, float]], explicit: int) -> Tuple[List[float], List[int]]:
    """Inverse of fvf_influences: (explicit weights, 4 palette indices).

    `influences` must hold at most explicit + 1 entries (largest first).
    """
    influences = list(influences)[:explicit + 1]
    weights = [w for _slot, w in influences[:explicit]]
    weights += [0.0] * (explicit - len(weights))
    indices = [slot for slot, _w in influences] + [0] * 4
    return weights, indices[:4]


def object_vertex_weights(tree: SkeletonTree, ordinal: int) -> Dict[int, Dict[int, Dict[int, float]]]:
    """Weights of one 0x50 child from the skin records.

    Returns {part: {vertex index: {id(deforming bone): weight}}}; use
    `bones_by_id(tree)` to resolve the bone ids.
    """
    result: Dict[int, Dict[int, Dict[int, float]]] = {}
    for bone in tree.bones():
        target = id(deforming_bone(bone))
        for rec in bone.records:
            if rec.ordinal != ordinal or rec.part == NO_PART:
                continue
            verts = result.setdefault(rec.part, {})
            for index, weight in zip(rec.indices, rec.weights):
                groups = verts.setdefault(index & 0xFFFF, {})
                groups[target] = groups.get(target, 0.0) + weight
    return result


def bones_by_id(tree: SkeletonTree) -> Dict[int, SkeletonBone]:
    return {id(b): b for b in tree.bones()}


def skin_slot_for_group(bone: SkeletonBone) -> Optional[SkeletonBone]:
    """Child bone whose records/slot carry the vertex group of `bone`.

    The child that already holds the most records wins (the engine result is
    the same for every child, see deforming_bone); a bone without children
    (End_Site, Weapon) cannot own a vertex group except the root itself.
    """
    kids = bone.bone_children
    if not kids:
        return bone if bone.parent is None else None
    return max(kids, key=lambda c: (len(c.records), -kids.index(c)))


def fvf_skin_flags(base_flags: int, explicit: int) -> int:
    """FVF flags for skinned vertices with `explicit` blend weights (0..4)."""
    position = {0: 0x6, 1: 0x8, 2: 0xA, 3: 0xC, 4: 0xE}[explicit]
    return (base_flags & ~0xE) | position | 0x1000


def rebuild_skin_records(tree: SkeletonTree, influences) -> None:
    """Replace all skin records of the tree.

    `influences` yields (ordinal, part, vertex index, holder bone, weight,
    hardware): the holder is the bone whose records carry the vertex (the
    child of the deforming bone, see skin_slot_for_group), `hardware` says
    whether the mesh also has FVF palette data (record count bit 31).
    Records are ordered by (ordinal, part) with ascending vertex indices,
    as in the shipped files.
    """
    collected: Dict[int, Dict[Tuple[int, int], Dict[int, float]]] = {}
    hardware: Dict[Tuple[int, int], bool] = {}
    holders: Dict[int, SkeletonBone] = {}
    for ordinal, part, index, holder, weight, hw in influences:
        if weight <= 0.0:
            continue
        holders[id(holder)] = holder
        key = (ordinal, part)
        hardware[key] = bool(hw)
        verts = collected.setdefault(id(holder), {}).setdefault(key, {})
        verts[index] = verts.get(index, 0.0) + weight
    for bone in tree.bones():
        bone.records = []
        for key in sorted(collected.get(id(bone), {})):
            verts = collected[id(bone)][key]
            indices = sorted(verts)
            bone.records.append(SkinRecord(key[0], key[1], hardware[key], indices,
                                           [verts[i] for i in indices]))


def default_channels(bones: List[SkeletonBone]) -> None:
    """Number the BVH channels of a new skeleton like the shipped ones:
    the first root gets Xpos Ypos Zpos Zrot Xrot Yrot, every other bone with
    children Zrot Xrot Yrot; end bones (End_Site, Weapon, leaves) get none."""
    counter = 0
    for bone in bones:
        if bone.parent is None and counter == 0:
            bone.channels = [1, 2, 3, 5, 6, 4]
            counter = 6
        elif bone.bone_children and bone.name not in ('End_Site', 'Weapon'):
            bone.channels = [0, 0, 0, counter + 2, counter + 3, counter + 1]
            counter += 3
        else:
            bone.channels = [0] * 6
