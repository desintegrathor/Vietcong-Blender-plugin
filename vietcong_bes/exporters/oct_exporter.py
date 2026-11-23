# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""Blender exporter for Vietcong OCT collision meshes."""

from __future__ import annotations

import os
import shutil
from typing import Optional

import bmesh
import bpy

from ..core.oct_format import (
    OCTFace,
    clone_with_faces,
    faces_vertices_equal,
    make_face,
    read_oct_file,
    write_oct_file,
)


def export_oct(context, filepath: str, **options) -> set:
    try:
        OCTExporter(context, filepath, options).export()
        return {'FINISHED'}
    except Exception as exc:
        print(f"OCT Export Error: {exc}")
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


class OCTExporter:
    def __init__(self, context, filepath: str, options: dict):
        self.context = context
        self.filepath = filepath
        self.options = options

    def export(self) -> None:
        obj = self._find_export_object()
        if obj is None:
            raise ValueError("No OCT collision mesh object found")

        triangles, material_ids = self._extract_triangles(obj)
        template = self._load_template(obj)

        if template and self.options.get("preserve_unchanged", True):
            unchanged = (
                len(triangles) == template.face_count
                and faces_vertices_equal(template.faces, triangles, tolerance=0.0)
                and self._material_ids_equal(template.faces, material_ids)
            )
            if unchanged and template.filepath and os.path.isfile(template.filepath):
                os.makedirs(os.path.dirname(os.path.abspath(self.filepath)), exist_ok=True)
                shutil.copyfile(template.filepath, self.filepath)
                print(f"Exported OCT file unchanged: {self.filepath}")
                return

        faces = self._build_faces(triangles, material_ids, template.faces if template else [])
        if template:
            preserve_tree = (
                len(triangles) == template.face_count
                and faces_vertices_equal(template.faces, triangles, tolerance=0.0)
                and self._material_ids_equal(template.faces, material_ids)
            )
            output = clone_with_faces(template, faces, preserve_tree=preserve_tree)
        else:
            from ..core.oct_format import OCTFile
            output = OCTFile(faces=faces)

        write_oct_file(self.filepath, output, recompute_checksum1=not template)
        print(f"Exported OCT file: {self.filepath} ({len(faces)} faces)")

    def _find_export_object(self) -> Optional[bpy.types.Object]:
        if self.options.get("export_selected", False):
            candidates = [obj for obj in self.context.selected_objects if obj.type == 'MESH']
        else:
            candidates = [obj for obj in self.context.scene.objects if obj.type == 'MESH']

        oct_objects = [obj for obj in candidates if obj.get("oct_is_collision_mesh", False)]
        if oct_objects:
            return sorted(oct_objects, key=lambda obj: obj.name)[0]

        active = self.context.active_object
        if active and active.type == 'MESH' and active in candidates:
            return active

        return candidates[0] if candidates else None

    def _load_template(self, obj: bpy.types.Object):
        source_path = obj.get("oct_source_path", "")
        if source_path and os.path.isfile(source_path):
            return read_oct_file(source_path)
        return None

    def _extract_triangles(self, obj: bpy.types.Object) -> tuple[list[tuple], list[int]]:
        depsgraph = self.context.evaluated_depsgraph_get()
        eval_obj = obj.evaluated_get(depsgraph)
        mesh = eval_obj.to_mesh()
        if mesh is None:
            return [], []

        try:
            bm = bmesh.new()
            bm.from_mesh(mesh)
            bmesh.ops.triangulate(bm, faces=bm.faces)
            bm.to_mesh(mesh)
            bm.free()

            mesh.calc_loop_triangles()
            triangles = []
            material_ids = []
            matrix = obj.matrix_world

            for tri in mesh.loop_triangles:
                verts = []
                for vertex_index in tri.vertices:
                    co = matrix @ mesh.vertices[vertex_index].co
                    verts.append((co.x, co.y, co.z))

                triangles.append((verts[0], verts[1], verts[2]))
                material_ids.append(self._material_id_for_index(mesh, tri.material_index))

            return triangles, material_ids
        finally:
            eval_obj.to_mesh_clear()

    def _material_id_for_index(self, mesh: bpy.types.Mesh, material_index: int) -> int:
        if 0 <= material_index < len(mesh.materials):
            mat = mesh.materials[material_index]
            if mat and "oct_material_id" in mat:
                return int(mat["oct_material_id"])
        return 0

    def _build_faces(
        self,
        triangles: list[tuple],
        material_ids: list[int],
        templates: list[OCTFace],
    ) -> list[OCTFace]:
        template_by_material = {}
        for template in templates:
            template_by_material.setdefault(template.material_id, template)

        faces = []
        for index, (tri, material_id) in enumerate(zip(triangles, material_ids)):
            template = templates[index] if index < len(templates) else template_by_material.get(material_id)
            faces.append(make_face(tri, material_id=material_id, template=template))
        return faces

    def _material_ids_equal(self, faces: list[OCTFace], material_ids: list[int]) -> bool:
        if len(faces) != len(material_ids):
            return False
        return all(face.material_id == mat_id for face, mat_id in zip(faces, material_ids))
