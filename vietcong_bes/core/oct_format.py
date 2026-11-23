# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
Vietcong OCT collision mesh reader/writer.

The OCT format is a serialized c_COM_FaceOctTree from logs.dll. The face table is
useful collision geometry; the following node stream is preserved so unmodified
files can roundtrip byte-for-byte.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
import struct
from typing import Iterable, Optional


OCT_MAGIC = 0xFF000004
OCT_FACE_SIZE = 0x4C


Vec3 = tuple[float, float, float]


@dataclass
class OCTFace:
    """One 76-byte c_cface record."""

    raw: bytearray

    @property
    def vertices(self) -> tuple[Vec3, Vec3, Vec3]:
        values = struct.unpack_from("<9f", self.raw, 0)
        return (
            (values[0], values[1], values[2]),
            (values[3], values[4], values[5]),
            (values[6], values[7], values[8]),
        )

    @vertices.setter
    def vertices(self, value: tuple[Vec3, Vec3, Vec3]) -> None:
        flat = (
            value[0][0], value[0][1], value[0][2],
            value[1][0], value[1][1], value[1][2],
            value[2][0], value[2][1], value[2][2],
        )
        struct.pack_into("<9f", self.raw, 0, *flat)
        normal, plane_dist = _face_plane(value)
        struct.pack_into("<4f", self.raw, 0x24, normal[0], normal[1], normal[2], plane_dist)

    @property
    def normal(self) -> Vec3:
        return struct.unpack_from("<3f", self.raw, 0x24)  # type: ignore[return-value]

    @property
    def plane_dist(self) -> float:
        return struct.unpack_from("<f", self.raw, 0x30)[0]

    @property
    def material_id(self) -> int:
        return struct.unpack_from("<I", self.raw, 0x34)[0]

    @material_id.setter
    def material_id(self, value: int) -> None:
        struct.pack_into("<I", self.raw, 0x34, value & 0xFFFFFFFF)

    def to_bytes(self) -> bytes:
        return bytes(self.raw)


@dataclass
class OCTNode:
    center: Vec3
    radius_bits: int
    face_indices: list[int] = field(default_factory=list)
    children: list["OCTNode"] = field(default_factory=list)


@dataclass
class OCTFile:
    filepath: str = ""
    include_checksum2: bool = True
    checksum1: bytes = b"\x00" * 16
    checksum2: Optional[bytes] = b"\x00" * 16
    bounds1: bytes = b"\x00" * 12
    bounds2: bytes = b"\x00" * 12
    bounds3: bytes = b"\x00" * 12
    faces: list[OCTFace] = field(default_factory=list)
    root: Optional[OCTNode] = None
    tail: bytes = b""

    @property
    def node_count(self) -> int:
        return _count_nodes(self.root)

    @property
    def face_count(self) -> int:
        return len(self.faces)


class OCTParseError(ValueError):
    """Raised when OCT data is malformed."""


def read_oct_file(filepath: str) -> OCTFile:
    with open(filepath, "rb") as f:
        data = f.read()

    errors = []
    for include_checksum2 in (True, False):
        try:
            oct_file = parse_oct_bytes(data, include_checksum2=include_checksum2)
            oct_file.filepath = filepath
            return oct_file
        except OCTParseError as exc:
            errors.append(str(exc))

    raise OCTParseError("; ".join(errors))


def parse_oct_bytes(data: bytes, include_checksum2: bool = True) -> OCTFile:
    if len(data) < 0x40:
        raise OCTParseError("File is too small to be an OCT file")

    offset = 0
    magic, node_count, face_count = struct.unpack_from("<III", data, offset)
    offset += 12
    if magic != OCT_MAGIC:
        raise OCTParseError(f"Invalid OCT magic 0x{magic:08X}")

    checksum1 = data[offset:offset + 16]
    offset += 16

    checksum2 = None
    if include_checksum2:
        checksum2 = data[offset:offset + 16]
        offset += 16

    bounds1 = data[offset:offset + 12]
    bounds2 = data[offset + 12:offset + 24]
    bounds3 = data[offset + 24:offset + 36]
    offset += 36

    face_bytes = face_count * OCT_FACE_SIZE
    if offset + face_bytes > len(data):
        raise OCTParseError("Face table extends past end of file")

    faces = [
        OCTFace(bytearray(data[pos:pos + OCT_FACE_SIZE]))
        for pos in range(offset, offset + face_bytes, OCT_FACE_SIZE)
    ]
    offset += face_bytes

    root = None
    parsed_nodes = 0
    if node_count:
        root, offset, parsed_nodes = _parse_node(data, offset, face_count)
        if parsed_nodes != node_count:
            raise OCTParseError(f"Parsed {parsed_nodes} nodes, header expected {node_count}")

    return OCTFile(
        include_checksum2=include_checksum2,
        checksum1=checksum1,
        checksum2=checksum2,
        bounds1=bounds1,
        bounds2=bounds2,
        bounds3=bounds3,
        faces=faces,
        root=root,
        tail=data[offset:],
    )


def write_oct_file(filepath: str, oct_file: OCTFile, recompute_checksum1: bool = True) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    with open(filepath, "wb") as f:
        f.write(build_oct_bytes(oct_file, recompute_checksum1=recompute_checksum1))


def build_oct_bytes(oct_file: OCTFile, recompute_checksum1: bool = True) -> bytes:
    checksum1 = _build_checksum1(oct_file.faces) if recompute_checksum1 else oct_file.checksum1

    parts = [
        struct.pack("<III", OCT_MAGIC, oct_file.node_count, oct_file.face_count),
        checksum1,
    ]
    if oct_file.include_checksum2:
        parts.append(oct_file.checksum2 or (b"\x00" * 16))

    parts.extend([oct_file.bounds1, oct_file.bounds2, oct_file.bounds3])
    parts.extend(face.to_bytes() for face in oct_file.faces)

    if oct_file.root is not None:
        parts.append(_build_node(oct_file.root))

    parts.append(oct_file.tail)
    return b"".join(parts)


def clone_with_faces(template: OCTFile, faces: list[OCTFace], preserve_tree: bool = True) -> OCTFile:
    """Clone file metadata and replace the face table."""
    use_template_tree = preserve_tree and _node_refs_fit(template.root, len(faces))
    result = OCTFile(
        filepath=template.filepath,
        include_checksum2=template.include_checksum2,
        checksum1=template.checksum1,
        checksum2=template.checksum2,
        bounds1=template.bounds1,
        bounds2=template.bounds2,
        bounds3=template.bounds3,
        faces=faces,
        root=template.root if use_template_tree else _build_spatial_tree(faces),
        tail=template.tail,
    )

    if not use_template_tree:
        _repair_face_material_aux(result.faces)
        _recompute_global_bounds(result)
        _recompute_face_quantized_bounds(result)

    return result


def make_face(vertices: tuple[Vec3, Vec3, Vec3], material_id: int = 0, template: Optional[OCTFace] = None) -> OCTFace:
    raw = bytearray(template.raw if template else b"\x00" * OCT_FACE_SIZE)
    face = OCTFace(raw)
    if template and template.vertices == vertices and template.material_id == material_id:
        return face
    face.vertices = vertices
    face.material_id = material_id
    return face


def faces_vertices_equal(faces: Iterable[OCTFace], vertices: Iterable[tuple[Vec3, Vec3, Vec3]], tolerance: float = 0.0) -> bool:
    for face, tri in zip(faces, vertices):
        original = face.vertices
        for a, b in zip(original, tri):
            if tolerance == 0.0:
                if a != b:
                    return False
            elif any(abs(a[i] - b[i]) > tolerance for i in range(3)):
                return False
    return True


def _parse_node(data: bytes, offset: int, face_count: int) -> tuple[OCTNode, int, int]:
    if offset + 24 > len(data):
        raise OCTParseError("Node header extends past end of file")

    x, y, z, radius_bits, child_count, face_ref_count = struct.unpack_from("<3fIII", data, offset)
    offset += 24

    if child_count > 8:
        raise OCTParseError(f"Invalid OCT child count {child_count}")

    face_indices = []
    for _ in range(face_ref_count):
        if offset + 4 > len(data):
            raise OCTParseError("Node face refs extend past end of file")
        face_index = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        if face_index >= face_count:
            raise OCTParseError(f"Face ref {face_index} is outside face table")
        face_indices.append(face_index)

    children = []
    parsed_nodes = 1
    for _ in range(child_count):
        child, offset, child_nodes = _parse_node(data, offset, face_count)
        children.append(child)
        parsed_nodes += child_nodes

    return OCTNode((x, y, z), radius_bits, face_indices, children), offset, parsed_nodes


def _build_node(node: OCTNode) -> bytes:
    parts = [
        struct.pack(
            "<3fIII",
            node.center[0], node.center[1], node.center[2],
            node.radius_bits & 0xFFFFFFFF,
            len(node.children),
            len(node.face_indices),
        ),
        struct.pack(f"<{len(node.face_indices)}I", *node.face_indices) if node.face_indices else b"",
    ]
    parts.extend(_build_node(child) for child in node.children)
    return b"".join(parts)


def _count_nodes(node: Optional[OCTNode]) -> int:
    if node is None:
        return 0
    return 1 + sum(_count_nodes(child) for child in node.children)


def _node_refs_fit(node: Optional[OCTNode], face_count: int) -> bool:
    if node is None:
        return True
    if any(index >= face_count for index in node.face_indices):
        return False
    return all(_node_refs_fit(child, face_count) for child in node.children)


def _build_spatial_tree(faces: list[OCTFace], max_faces_per_leaf: int = 64, max_depth: int = 24) -> Optional[OCTNode]:
    if not faces:
        return None

    face_centers = []
    face_bounds = []
    for face in faces:
        verts = face.vertices
        face_centers.append(tuple(sum(v[i] for v in verts) / 3.0 for i in range(3)))
        face_bounds.append((
            (min(v[0] for v in verts), min(v[1] for v in verts), min(v[2] for v in verts)),
            (max(v[0] for v in verts), max(v[1] for v in verts), max(v[2] for v in verts)),
        ))

    def build(indices: list[int], depth: int) -> OCTNode:
        mins = (
            min(face_bounds[i][0][0] for i in indices),
            min(face_bounds[i][0][1] for i in indices),
            min(face_bounds[i][0][2] for i in indices),
        )
        maxs = (
            max(face_bounds[i][1][0] for i in indices),
            max(face_bounds[i][1][1] for i in indices),
            max(face_bounds[i][1][2] for i in indices),
        )
        center = (
            (mins[0] + maxs[0]) * 0.5,
            (mins[1] + maxs[1]) * 0.5,
            (mins[2] + maxs[2]) * 0.5,
        )
        radius = 0.0
        for i in indices:
            for corner in (
                face_bounds[i][0],
                face_bounds[i][1],
                (face_bounds[i][0][0], face_bounds[i][0][1], face_bounds[i][1][2]),
                (face_bounds[i][0][0], face_bounds[i][1][1], face_bounds[i][0][2]),
                (face_bounds[i][1][0], face_bounds[i][0][1], face_bounds[i][0][2]),
                (face_bounds[i][0][0], face_bounds[i][1][1], face_bounds[i][1][2]),
                (face_bounds[i][1][0], face_bounds[i][0][1], face_bounds[i][1][2]),
                (face_bounds[i][1][0], face_bounds[i][1][1], face_bounds[i][0][2]),
            ):
                radius = max(radius, math.dist(center, corner))

        radius_bits = struct.unpack("<I", struct.pack("<f", max(radius, 0.001)))[0]

        if len(indices) <= max_faces_per_leaf or depth >= max_depth:
            return OCTNode(center=center, radius_bits=radius_bits, face_indices=indices)

        groups: dict[int, list[int]] = {}
        for i in indices:
            c = face_centers[i]
            octant = 0
            if c[0] >= center[0]:
                octant |= 1
            if c[1] >= center[1]:
                octant |= 2
            if c[2] >= center[2]:
                octant |= 4
            groups.setdefault(octant, []).append(i)

        child_groups = [group for _, group in sorted(groups.items())]
        if len(child_groups) == 1:
            axis_lengths = (maxs[0] - mins[0], maxs[1] - mins[1], maxs[2] - mins[2])
            axis = max(range(3), key=lambda idx: axis_lengths[idx])
            sorted_indices = sorted(indices, key=lambda idx: face_centers[idx][axis])
            mid = len(sorted_indices) // 2
            child_groups = [sorted_indices[:mid], sorted_indices[mid:]]

        child_groups = [group for group in child_groups if group]
        if len(child_groups) <= 1:
            return OCTNode(center=center, radius_bits=radius_bits, face_indices=indices)

        children = [build(group, depth + 1) for group in child_groups]
        return OCTNode(center=center, radius_bits=radius_bits, children=children)

    return build(list(range(len(faces))), 0)


def _recompute_global_bounds(oct_file: OCTFile) -> None:
    if not oct_file.faces:
        oct_file.bounds1 = struct.pack("<3f", 1.0, 1.0, 1.0)
        oct_file.bounds2 = struct.pack("<3f", 0.0, 0.0, 0.0)
        oct_file.bounds3 = struct.pack("<3f", 0.0, 0.0, 0.0)
        return

    vertices = [vertex for face in oct_file.faces for vertex in face.vertices]
    mins = tuple(min(vertex[i] for vertex in vertices) for i in range(3))
    maxs = tuple(max(vertex[i] for vertex in vertices) for i in range(3))
    scales = tuple(max((maxs[i] - mins[i]) / 65535.0, 1e-9) for i in range(3))

    oct_file.bounds1 = struct.pack("<3f", *scales)
    oct_file.bounds2 = struct.pack("<3f", *mins)
    oct_file.bounds3 = struct.pack("<3f", *maxs)


def _recompute_face_quantized_bounds(oct_file: OCTFile) -> None:
    scales = struct.unpack("<3f", oct_file.bounds1)
    base = struct.unpack("<3f", oct_file.bounds2)

    for face in oct_file.faces:
        mins = tuple(min(vertex[i] for vertex in face.vertices) for i in range(3))
        maxs = tuple(max(vertex[i] for vertex in face.vertices) for i in range(3))
        packed = []
        for i in range(3):
            scale = scales[i] if abs(scales[i]) > 1e-20 else 1.0
            q_min = math.floor((mins[i] - base[i]) / scale)
            q_max = math.ceil((maxs[i] - base[i]) / scale)
            packed.extend((_clamp_u16(q_min), _clamp_u16(q_max)))

        struct.pack_into("<6H", face.raw, 0x40, packed[0], packed[1], packed[2], packed[3], packed[4], packed[5])


def _repair_face_material_aux(faces: list[OCTFace]) -> None:
    aux_by_material = {}
    for face in faces:
        aux = bytes(face.raw[0x38:0x40])
        if aux != b"\x00" * 8:
            aux_by_material.setdefault(face.material_id, aux)

    for face in faces:
        if face.raw[0x38:0x40] == b"\x00" * 8:
            aux = aux_by_material.get(face.material_id)
            if aux:
                face.raw[0x38:0x40] = aux


def _clamp_u16(value: int) -> int:
    return max(0, min(0xFFFF, int(value)))


def _face_plane(vertices: tuple[Vec3, Vec3, Vec3]) -> tuple[Vec3, float]:
    v0, v1, v2 = vertices
    ax, ay, az = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
    bx, by, bz = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
    nx = ay * bz - az * by
    ny = az * bx - ax * bz
    nz = ax * by - ay * bx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length > 1e-20:
        nx, ny, nz = nx / length, ny / length, nz / length
    else:
        nx = ny = nz = 0.0
    return (nx, ny, nz), v0[0] * nx + v0[1] * ny + v0[2] * nz


def _build_checksum1(faces: list[OCTFace]) -> bytes:
    sum_x = 0.0
    sum_y = 0.0
    sum_z = 0.0
    sum_flags = 0

    for face in faces:
        mat = face.material_id
        for vertex in face.vertices:
            sum_x = _f32(sum_x + vertex[0])
            sum_y = _f32(sum_y + vertex[1])
            sum_z = _f32(sum_z + vertex[2])
            sum_flags = (sum_flags + mat) & 0xFFFFFFFF

    sum_flags = (sum_flags + 10) & 0xFFFFFFFF
    return struct.pack("<3fI", sum_x, sum_y, sum_z, sum_flags)


def _f32(value: float) -> float:
    return struct.unpack("<f", struct.pack("<f", value))[0]
