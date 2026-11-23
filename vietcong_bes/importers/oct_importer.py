# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""Blender importer for Vietcong OCT collision meshes."""

from __future__ import annotations

import os

import bpy

from ..core.oct_format import OCTFile, read_oct_file


def import_oct(context, filepath: str, **options) -> set:
    try:
        oct_file = read_oct_file(filepath)
        OCTImporter(context, oct_file, options).import_scene()
        return {'FINISHED'}
    except Exception as exc:
        print(f"OCT Import Error: {exc}")
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


class OCTImporter:
    def __init__(self, context, oct_file: OCTFile, options: dict):
        self.context = context
        self.oct_file = oct_file
        self.options = options

    def import_scene(self) -> bpy.types.Object:
        vertices = []
        faces = []
        material_ids = []
        weld_vertices = self.options.get("weld_vertices", True)
        weld_precision = self.options.get("weld_precision", 4)
        vertex_map = {}

        for face in self.oct_file.faces:
            face_indices = []
            for vertex in face.vertices:
                if weld_vertices:
                    key = tuple(round(coord, weld_precision) for coord in vertex)
                    index = vertex_map.get(key)
                    if index is None:
                        index = len(vertices)
                        vertex_map[key] = index
                        vertices.append(vertex)
                else:
                    index = len(vertices)
                    vertices.append(vertex)
                face_indices.append(index)

            faces.append(tuple(face_indices))
            material_ids.append(face.material_id)

        name = os.path.splitext(os.path.basename(self.oct_file.filepath))[0] or "OCT Collision"
        mesh = bpy.data.meshes.new(f"{name}_mesh")
        mesh.from_pydata(vertices, [], faces)
        mesh.update()

        obj = bpy.data.objects.new(name, mesh)
        self.context.collection.objects.link(obj)
        self.context.view_layer.objects.active = obj
        obj.select_set(True)

        self._create_materials(obj, material_ids)
        self._store_metadata(obj)

        for polygon in mesh.polygons:
            polygon.use_smooth = False

        print(
            f"Imported OCT file: {self.oct_file.filepath} "
            f"({self.oct_file.face_count} faces, {len(vertices)} vertices, {self.oct_file.node_count} nodes)"
        )
        return obj

    def _create_materials(self, obj: bpy.types.Object, material_ids: list[int]) -> None:
        unique_ids = sorted(set(material_ids))
        material_index = {}

        for mat_id in unique_ids:
            mat = bpy.data.materials.new(f"OCT Mat {mat_id}")
            mat.diffuse_color = _material_color(mat_id)
            mat["oct_material_id"] = int(mat_id)
            material_index[mat_id] = len(obj.data.materials)
            obj.data.materials.append(mat)

        for polygon, mat_id in zip(obj.data.polygons, material_ids):
            polygon.material_index = material_index[mat_id]

    def _store_metadata(self, obj: bpy.types.Object) -> None:
        obj["oct_is_collision_mesh"] = True
        obj["oct_source_path"] = self.oct_file.filepath
        obj["oct_face_count"] = self.oct_file.face_count
        obj["oct_node_count"] = self.oct_file.node_count
        obj["oct_has_checksum2"] = bool(self.oct_file.include_checksum2)
        obj["oct_welded_vertices"] = bool(self.options.get("weld_vertices", True))
        obj["oct_weld_precision"] = int(self.options.get("weld_precision", 4))


def _material_color(mat_id: int) -> tuple[float, float, float, float]:
    value = (mat_id * 2654435761) & 0xFFFFFFFF
    r = 0.25 + ((value >> 0) & 0xFF) / 510.0
    g = 0.25 + ((value >> 8) & 0xFF) / 510.0
    b = 0.25 + ((value >> 16) & 0xFF) / 510.0
    return (r, g, b, 1.0)
