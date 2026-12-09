# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
BES Exporter

Main export function that converts Blender scene to BES format.
"""

import os
import bpy
import base64
import json
import struct
from mathutils import Vector
from typing import Dict, List, Optional, Set

from ..core.skeleton_format import (
    SkeletonBone, SkeletonTree, default_channels, encode_fvf_influences, fvf_skin_flags,
    parse_skeleton, rebuild_skin_records, skin_slot_for_group, slot_for_name,
)
from ..core.chunk_parser import skeletal_weight_count
from ..core.anim_math import DEFAULT_SKELETON_SCALE
from ..core.bes_writer import write_bes_file
from ..core.bes_types import (
    BESFile,
    BESHeader,
    BESPreview,
    BESInfo,
    BESNode,
    BESMesh,
    BESVertex,
    BESBoneVertex,
    BESFace,
    BESTransform,
    BESMaterial,
    BESPteroMat,
    BESPteroLayer,
    BESTexture,
    BESProperties,
    BESCollision,
    BESSkeleton,
    BESBonePart,
    calculate_name_hash,
)
from ..core.surface_codes import field_for_code, is_code_set, normalize_code
from ..core.constants import (
    BES_MAGIC,
    BES_VERSION_8,
    EXPORTER_BLENDER,
    TransparencyType,
    TRANSPARENCY_UI_VALUES,
    NO_MATERIAL,
    COLLISION_PREFIXES,
    SPECIAL_PREFIXES,
)
from ..utils.math_utils import (
    blender_to_bes_uv,
    calculate_bounding_sphere_radius,
)
from ..properties import read_properties_from_object, serialize_user_properties


def _panel_collision_code(mat) -> Optional[str]:
    """Collision code chosen in the material's Surface panel, or None.

    For an imported material the panel only counts when the user changed it
    from the imported value; otherwise the stored original bytes are written.
    For a material made in Blender any code other than '- None -' counts.
    """
    props = getattr(mat, 'bes', None)
    if props is None:
        return None
    try:
        ui = props.collision_material
    except (AttributeError, TypeError, ValueError):
        return None
    imported = mat.get('bes_collision_ui_imported')
    if imported is not None:
        return ui if ui != imported else None
    return ui if is_code_set(ui) else None


def _panel_value(mat, attr: str):
    """Value of a BES material panel property, or None if it is unavailable."""
    props = getattr(mat, 'bes', None)
    if props is None:
        return None
    try:
        return getattr(props, attr)
    except (AttributeError, TypeError, ValueError):
        return None


def _material_render_settings(mat) -> tuple:
    """(transparency_type, two_sided, faceted) for an exported material.

    The Rendering panel wins when the user set it: for an imported material
    when it differs from the value shown at import, for a material made in
    Blender when it is not the default. Otherwise the stored custom properties
    (or the Blender fallbacks) are written, so imported files roundtrip.
    """
    transparency = int(mat.get('bes_transparency_type', TransparencyType.OPAQUE))
    two_sided = bool(mat.get('bes_two_sided', not mat.use_backface_culling))
    faceted = bool(mat.get('bes_faceted', False))

    imported = mat.get('bes_render_ui_imported')  # [transparency, two_sided, faceted]
    ui_transparency = _panel_value(mat, 'transparency_type')
    ui_two_sided = _panel_value(mat, 'two_sided')
    ui_faceted = _panel_value(mat, 'faceted')

    if ui_transparency is not None:
        try:
            ui_value = int(TRANSPARENCY_UI_VALUES[int(ui_transparency)])
        except (ValueError, IndexError):
            ui_value = None
        if ui_value is not None:
            if imported is not None:
                if ui_transparency != imported[0]:
                    transparency = ui_value
            elif ui_value != TransparencyType.OPAQUE:
                transparency = ui_value

    if ui_two_sided is not None:
        if imported is not None:
            if bool(ui_two_sided) != bool(imported[1]):
                two_sided = bool(ui_two_sided)
        elif ui_two_sided:
            two_sided = True

    if ui_faceted is not None:
        if imported is not None:
            if bool(ui_faceted) != bool(imported[2]):
                faceted = bool(ui_faceted)
        elif ui_faceted:
            faceted = True

    return transparency, two_sided, faceted


def export_bes(context, filepath: str, **options) -> set:
    """Export Blender scene to BES file.

    Args:
        context: Blender context
        filepath: Output file path
        **options: Export options
            - export_selected: Export only selected objects
            - generate_preview: Generate preview image

    Returns:
        {'FINISHED'} on success, {'CANCELLED'} on failure
    """
    try:
        exporter = BESExporter(context, filepath, options)
        exporter.export()
        return {'FINISHED'}

    except Exception as e:
        print(f"BES Export Error: {e}")
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


class BESExporter:
    """Blender to BES exporter."""

    def __init__(self, context, filepath: str, options: dict):
        """Initialize exporter.

        Args:
            context: Blender context
            filepath: Output file path
            options: Export options
        """
        self.context = context
        self.filepath = filepath
        self.options = options

        # Material mapping: Blender material -> BES index
        self._material_indices: Dict[bpy.types.Material, int] = {}
        self._material_indices_by_name: Dict[str, int] = {}  # Fallback for object identity issues
        self._materials: List[BESMaterial] = []

        # Objects to export
        self._objects: List[bpy.types.Object] = []

    def export(self):
        """Export the scene to BES file."""
        # Gather objects to export
        self._gather_objects()

        # Collect and create materials
        self._collect_materials()

        # Build BES file structure
        bes_file = self._build_bes_file()

        # Write to file
        write_bes_file(self.filepath, bes_file)

        print(f"Exported BES file: {self.filepath}")

    def _gather_objects(self):
        """Gather objects to export, preserving original import order."""
        if self.options.get('export_selected', False):
            all_objects = [obj for obj in self.context.selected_objects
                           if obj.type == 'MESH' or obj.type == 'EMPTY']
        else:
            all_objects = [obj for obj in self.context.scene.objects
                           if obj.type == 'MESH' or obj.type == 'EMPTY']

        # Filter to root objects (no parent or parent not in list)
        root_objects = []
        for obj in all_objects:
            if obj.parent is None or obj.parent not in all_objects:
                root_objects.append(obj)

        # Sort by import order if available (preserves original BES order)
        def get_order(obj):
            return obj.get('bes_import_order', float('inf'))

        self._objects = sorted(root_objects, key=get_order)

    def _collect_materials(self):
        """Collect all materials preserving original order.

        If materials have 'bes_index' property (from BES import), we use that
        to reconstruct the original order. This preserves all materials including
        unused ones (like collision materials C---, D---, etc.).

        If no bes_index properties exist, falls back to collecting from mesh objects.
        """
        # First, check if we have imported BES materials with indices
        indexed_materials: Dict[int, bpy.types.Material] = {}
        used_materials: Set[bpy.types.Material] = set()

        # Collect materials from objects (to know which ones are used)
        for obj in self._objects:
            self._collect_materials_recursive(obj, used_materials)

        # Check all materials in the blend file for bes_index
        for mat in bpy.data.materials:
            if 'bes_index' in mat:
                idx = mat['bes_index']
                indexed_materials[idx] = mat

        # If we have indexed materials, use them in order
        if indexed_materials:
            max_index = max(indexed_materials.keys()) + 1

            # Create materials in original index order
            for i in range(max_index):
                if i in indexed_materials:
                    mat = indexed_materials[i]
                    bes_mat = self._create_bes_material(mat)
                    idx = len(self._materials)
                    self._material_indices[mat] = idx
                    self._material_indices_by_name[mat.name] = idx
                    self._materials.append(bes_mat)
        else:
            # Fallback: collect only from used materials (sorted by name for consistency)
            for mat in sorted(used_materials, key=lambda m: m.name):
                bes_mat = self._create_bes_material(mat)
                idx = len(self._materials)
                self._material_indices[mat] = idx
                self._material_indices_by_name[mat.name] = idx
                self._materials.append(bes_mat)

    def _collect_materials_recursive(self, obj: bpy.types.Object, materials_set: Set):
        """Recursively collect materials from object hierarchy."""
        if obj.type == 'MESH' and obj.data:
            for mat in obj.data.materials:
                if mat:
                    materials_set.add(mat)

        # Every child, empties included: _convert_object exports all descendants
        # of an exported object, so a mesh under an empty under an empty is
        # written too and its materials must be in the list (otherwise its
        # faces end up without a material)
        for child in obj.children:
            self._collect_materials_recursive(child, materials_set)

    def _create_bes_material(self, mat: bpy.types.Material) -> BESMaterial:
        """Create BES material from Blender material.

        Args:
            mat: Blender material

        Returns:
            BES material

        Properties exported from IDA analysis of BesExport.dlu:
        - faceted: Flat shading (from bes_faceted custom property)
        - grow_type, grass_type: Vegetation types
        - Material colors: diffuse, ambient, specular, self-illumination
        - Material properties: opacity, glossiness, spec_level
        - Water properties: env_blend, alpha_angle, sharpness, shifting
        """
        # Check if this was originally a BES material
        mat_type = mat.get('bes_material_type', 'pteromat')
        ui_code = _panel_collision_code(mat)
        transparency, two_sided, faceted = _material_render_settings(mat)

        if mat_type == 'pterolayer':
            surface = mat.get('bes_surface', '')
            if ui_code is not None:
                surface = field_for_code(ui_code, surface.encode('latin-1')).split(b'\x00')[0].decode('latin-1')
            raw_hex = mat.get('bes_raw_chunk', '')
            return BESPteroLayer(
                name=mat.name,
                index=len(self._materials),
                surface=surface,
                raw_chunk=bytes.fromhex(raw_hex) if raw_hex else b'',
                two_sided=two_sided,
                faceted=faceted,
                transparency_type=transparency,
                grow_type=mat.get('bes_grow_type', ''),
                grass_type=mat.get('bes_grass_type', ''),
                shader_type=mat.get('bes_shader_type', ''),
                shader_filename=mat.get('bes_shader_filename', ''),
            )

        if mat_type == 'pteromat':
            collision = mat.get('bes_collision_material', '')
            if ui_code is not None:
                collision = normalize_code(ui_code) if is_code_set(ui_code) else ''
            bes_mat = BESPteroMat(
                name=mat.name,
                index=len(self._materials),
                two_sided=two_sided,
                faceted=faceted,
                collision_material=collision,
                surface=mat.get('bes_surface', ''),
                transparency_type=transparency,
                grow_type=mat.get('bes_grow_type', ''),
                grass_type=mat.get('bes_grass_type', ''),
            )

            # Material colors from Blender material or custom properties
            if mat.use_nodes:
                # Try to get colors from Principled BSDF node
                base_color = self._get_principled_color(mat, 'Base Color')
                if base_color:
                    bes_mat.mat_diffuse = base_color[:3]

            # Override with custom properties if present
            if 'bes_mat_diffuse' in mat:
                bes_mat.mat_diffuse = tuple(mat['bes_mat_diffuse'])
            if 'bes_mat_ambient' in mat:
                bes_mat.mat_ambient = tuple(mat['bes_mat_ambient'])
            if 'bes_mat_specular' in mat:
                bes_mat.mat_specular = tuple(mat['bes_mat_specular'])
            if 'bes_mat_self_illum' in mat:
                bes_mat.mat_self_illum = tuple(mat['bes_mat_self_illum'])

            # Material properties
            bes_mat.mat_opacity = mat.get('bes_mat_opacity', 100)
            bes_mat.mat_opacity_falloff = mat.get('bes_mat_opacity_falloff', 0.0)
            bes_mat.mat_glossiness = mat.get('bes_mat_glossiness', 0)
            bes_mat.mat_spec_level = mat.get('bes_mat_spec_level', 0)

            # Shader properties
            bes_mat.shader_type_name = mat.get('bes_shader_type_name', '')
            bes_mat.shader_filename = mat.get('bes_shader_filename', '')

            # Water/glass properties
            bes_mat.is_water = mat.get('bes_is_water', False)
            bes_mat.is_glass = mat.get('bes_is_glass', False)
            bes_mat.water_env_blend = mat.get('bes_water_env_blend', 0.0)
            bes_mat.water_alpha_angle = mat.get('bes_water_alpha_angle', 0.0)
            if 'bes_water_sharpness' in mat:
                bes_mat.water_sharpness = tuple(mat['bes_water_sharpness'])
            if 'bes_water_shifting_xy' in mat:
                bes_mat.water_shifting_xy = tuple(mat['bes_water_shifting_xy'])
            if 'bes_water_shifting_uv' in mat:
                bes_mat.water_shifting_uv = tuple(mat['bes_water_shifting_uv'])

            # Restore textures - first try stored texture info, then try to find in nodes
            if 'bes_texture_flags' in mat and 'bes_texture_names' in mat:
                # Use stored texture information from import
                bes_mat.texture_flags = mat['bes_texture_flags']
                try:
                    texture_names = json.loads(mat['bes_texture_names'])
                    for tex_slot, tex_filename in texture_names.items():
                        bes_mat.textures[tex_slot] = BESTexture(
                            filename=tex_filename,
                            u_tile=True,
                            v_tile=True,
                        )
                except (json.JSONDecodeError, ValueError):
                    pass
            elif mat.use_nodes:
                # Fallback: find diffuse texture from shader nodes
                diffuse_tex = self._find_diffuse_texture(mat)
                if diffuse_tex:
                    bes_mat.textures['diffuse_1'] = BESTexture(
                        filename=diffuse_tex,
                        u_tile=True,
                        v_tile=True,
                    )
                    bes_mat.texture_flags |= 0x010000  # DIFFUSE_1 flag

            return bes_mat

        else:
            # Standard material (for compatibility)
            from ..core.bes_types import BESStandardMaterial
            bes_mat = BESStandardMaterial(
                name=mat.name,
                index=len(self._materials),
            )

            # Restore material_id from custom property
            bes_mat.material_id = mat.get('bes_material_id', 0.0)

            # Restore unknown_field from custom property (stored as list of ints)
            # Note: Blender's IDProperty stores Python lists as int32 arrays,
            # so we need to extract just the lower byte of each element
            unknown_field_list = mat.get('bes_unknown_field')
            if unknown_field_list:
                # Extract lower bytes from each element (Blender stores as int32)
                bes_mat.unknown_field = bytes([x & 0xFF for x in unknown_field_list[:4]])
            else:
                bes_mat.unknown_field = b'\x00\x00\x00\x00'
            # This field is the face's collision material in the game (DK--,
            # K---). A code chosen in the Surface panel replaces it.
            if ui_code is not None:
                bes_mat.unknown_field = field_for_code(ui_code, bes_mat.unknown_field)

            # Restore map_flags from custom property
            bes_mat.map_flags = mat.get('bes_map_flags', 0)

            # Restore textures from stored custom properties
            # Check for each possible texture slot
            texture_slots = ['diffuse', 'opacity', 'bump', 'ambient', 'specular',
                            'specular_level', 'glossiness', 'self_illum',
                            'displacement', 'filter', 'reflection']

            for slot in texture_slots:
                filename = mat.get(f'bes_tex_{slot}_filename')
                if filename:
                    bes_mat.textures[slot] = BESTexture(
                        filename=filename,
                        flags=mat.get(f'bes_tex_{slot}_flags', 0),
                        u_tile=mat.get(f'bes_tex_{slot}_u_tile', True),
                        v_tile=mat.get(f'bes_tex_{slot}_v_tile', True),
                        u_mirror=mat.get(f'bes_tex_{slot}_u_mirror', False),
                        v_mirror=mat.get(f'bes_tex_{slot}_v_mirror', False),
                    )

            # If no stored textures, try to find from nodes (for newly created materials)
            if not bes_mat.textures and mat.use_nodes:
                diffuse_tex = self._find_diffuse_texture(mat)
                if diffuse_tex:
                    bes_mat.textures['diffuse'] = BESTexture(
                        filename=diffuse_tex,
                        u_tile=True,
                        v_tile=True,
                    )
                    # Only add DIFFUSE flag if not already set
                    if not (bes_mat.map_flags & 0x001):
                        bes_mat.map_flags |= 0x001

            return bes_mat

    def _find_diffuse_texture(self, mat: bpy.types.Material) -> Optional[str]:
        """Find diffuse texture filename from material nodes.

        Args:
            mat: Blender material

        Returns:
            Texture filename or None
        """
        if not mat.use_nodes:
            return None

        for node in mat.node_tree.nodes:
            if node.type == 'TEX_IMAGE' and node.image:
                # Get filename from image path
                filepath = node.image.filepath
                if filepath:
                    return os.path.basename(filepath)
                elif node.image.name:
                    return node.image.name

        return None

    def _get_principled_color(self, mat: bpy.types.Material, input_name: str) -> Optional[tuple]:
        """Get color value from Principled BSDF node input.

        Args:
            mat: Blender material
            input_name: Name of the input (e.g., 'Base Color', 'Emission')

        Returns:
            Color as tuple (R, G, B, A) or None
        """
        if not mat.use_nodes:
            return None

        for node in mat.node_tree.nodes:
            if node.type == 'BSDF_PRINCIPLED':
                if input_name in node.inputs:
                    input_socket = node.inputs[input_name]
                    if hasattr(input_socket, 'default_value'):
                        return tuple(input_socket.default_value)
        return None

    def _build_bes_file(self) -> BESFile:
        """Build complete BES file structure.

        Returns:
            BESFile ready for writing
        """
        bes_file = BESFile(filepath=self.filepath)

        # Detect if this is a skeletal model (has bone parts)
        bone_part_objects = self._find_bone_part_objects()
        is_skeletal = len(bone_part_objects) > 0

        # Create header - use version 0005 for skeletal models
        version = '0005' if is_skeletal else '0008'
        bes_file.header = BESHeader(
            signature=BES_MAGIC,
            version=version,
            exporter=EXPORTER_BLENDER,
            reserved=0,
        )
        bes_file.is_skeletal = is_skeletal

        # Note: Preview image only exists for version 0006 (rare)
        # For all other versions (0004, 0005, 0007, 0008, 0010), there is no preview
        # Preview will be None, and writer will skip it

        # Add materials
        bes_file.materials = self._materials

        # Check if this is a skeletal model (has bone parts)
        bone_part_objects = self._find_bone_part_objects()
        if bone_part_objects:
            # Build as skeletal model
            self._build_skeletal_model(bes_file, bone_part_objects)
        else:
            # Build as regular model
            self._build_regular_model(bes_file)

        # Calculate statistics
        bes_file.total_faces = self._count_faces(bes_file.root_node)

        # Create info
        bes_file.info = BESInfo(
            author='Blender Export',
            comment=f'Exported from Blender {bpy.app.version_string}',
            total_faces=bes_file.total_faces,
        )

        return bes_file

    def _find_bone_part_objects(self) -> List[bpy.types.Object]:
        """Find all objects that are bone parts.

        Returns:
            List of bone part objects
        """
        bone_parts = []
        for obj in self.context.scene.objects:
            if obj.get('bes_is_bone_part', False):
                bone_parts.append(obj)
        return bone_parts

    def _build_skeletal_model(self, bes_file: BESFile, bone_part_objects: List[bpy.types.Object]):
        """Build BES file structure for skeletal model.

        For BES version 0005 skeletal models, bone parts are stored as OBJECT
        children inside the skeleton container node.

        Args:
            bes_file: BES file to populate
            bone_part_objects: List of bone part mesh objects
        """
        # Mark as skeletal
        bes_file.is_skeletal = True

        # Find armature (parent of bone parts)
        armature_obj = None
        for obj in bone_part_objects:
            if obj.parent and obj.parent.type == 'ARMATURE':
                armature_obj = obj.parent
                break

        # Use stored original skeleton name (Blender may have added .001 suffix)
        if armature_obj:
            skeleton_name = armature_obj.get('bes_skeleton_name', armature_obj.name)
        else:
            skeleton_name = "Skeleton Object"

        # Create skeleton for metadata
        skeleton = BESSkeleton(name=skeleton_name)
        bes_file.skeleton = skeleton

        # Skeleton tree (0x51): the imported one as template for the data the
        # Blender armature does not hold (collision chunks, matrix1, channel
        # keys), updated from the armature; or a new one built from it.
        tree, holder_of_group = self._build_skeleton_tree(armature_obj)
        skeleton.tree = tree

        # Create root node
        bes_file.root_node = BESNode(
            name="Scene Root",
            name_hash=calculate_name_hash("Scene Root"),
        )

        # Create skeleton container node
        skeleton_node = BESNode(
            name=skeleton_name,
            name_hash=calculate_name_hash(skeleton_name),
        )
        skeleton_node.parent = bes_file.root_node
        bes_file.root_node.children.append(skeleton_node)

        # Keep the 0x50 child order of the import (it is the skin record
        # "ordinal"); new objects go last
        sorted_parts = sorted(bone_part_objects,
                              key=lambda o: (o.get('bes_object_index', float('inf')),
                                             o.get('bes_import_order', float('inf'))))

        # Convert each bone part object to BESNode and add as child; collect
        # the vertex weights of the written vertices for the skin records
        influences = []
        for obj in sorted_parts:
            bone_node, mesh_weights = self._convert_bone_part_to_node(obj, holder_of_group)
            if bone_node:
                ordinal = len(skeleton_node.children)
                bone_node.parent = skeleton_node
                skeleton_node.children.append(bone_node)

                for part, (vertex_weights, hardware) in enumerate(mesh_weights):
                    for index, weights in enumerate(vertex_weights):
                        for holder, weight in weights:
                            influences.append((ordinal, part, index, holder, weight, hardware))

                # Also track as BESBonePart for metadata
                bone_part = BESBonePart.parse_name(bone_node.name)
                bone_part.meshes = bone_node.meshes
                bone_part.transform = bone_node.transform
                bone_part.ordinal = ordinal
                skeleton.add_bone_part(bone_part)

        if tree is not None:
            rebuild_skin_records(tree, influences)

    def _build_skeleton_tree(self, armature_obj):
        """Skeleton tree for export and {Blender bone name: record holder bone}.

        Bone heads come from the armature rest pose (offset = parent delta /
        scale, matrix2 translation = head). Unedited bones keep their original
        values bit for bit.
        """
        if armature_obj is None or armature_obj.type != 'ARMATURE':
            print("BES Export: skeletal model without armature, no skeleton written")
            return None, {}

        bones = armature_obj.data.bones
        tree = None
        names = []
        raw = armature_obj.get('bes_raw_iske_mesh_data')
        if raw:
            import base64
            try:
                tree = parse_skeleton(base64.b64decode(raw.encode('ascii')))
                names = json.loads(armature_obj.get('bes_bone_order', '[]'))
            except (ValueError, KeyError, struct.error) as e:
                print(f"BES Export: stored skeleton unusable ({e}), building a new one")
                tree = None
        template_bones = list(tree.bones()) if tree is not None else []
        if tree is not None and (len(names) != len(template_bones)
                                 or any(n not in bones for n in names)
                                 or len(names) != len(bones)):
            print("BES Export: armature bones differ from the imported skeleton, building a new one")
            tree = None

        if tree is None:
            tree, names = self._new_skeleton_tree(armature_obj)
            template_bones = list(tree.bones())

        scale = tree.scale if tree.scale else DEFAULT_SKELETON_SCALE
        heads = {}
        for ske_bone, name in zip(template_bones, names):
            head = tuple(bones[name].head_local)
            heads[id(ske_bone)] = head
            if max(abs(h - o) for h, o in zip(head, ske_bone.head)) > 1e-6:
                parent_head = heads.get(id(ske_bone.parent), (0.0, 0.0, 0.0))
                ske_bone.offset = tuple((h - p) / scale for h, p in zip(head, parent_head))
                ske_bone.matrix2 = list(ske_bone.matrix2[:12]) + [head[0], head[1], head[2], ske_bone.matrix2[15]]

        holder_of_group = {}
        for ske_bone, name in zip(template_bones, names):
            holder = skin_slot_for_group(ske_bone)
            if holder is not None:
                holder_of_group[name] = holder
        return tree, holder_of_group

    def _new_skeleton_tree(self, armature_obj):
        """Skeleton tree for an armature that was not imported from a BES file."""
        bones = armature_obj.data.bones
        scale = float(armature_obj.get('bes_skeleton_scale', DEFAULT_SKELETON_SCALE))
        tree = SkeletonTree(name=armature_obj.get('bes_skeleton_file', 'skeleton.bvh'),
                            name_raw=b'', scale=scale, channel_word=0)
        names = []
        identity = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]

        def add(bone, parent):
            name = bone.get('bes_name', bone.name.split('.')[0])
            head = tuple(bone.head_local)
            parent_head = tuple(bone.parent.head_local) if bone.parent else (0.0, 0.0, 0.0)
            ske = SkeletonBone(
                name=name, name_raw=b'',
                slot=slot_for_name(name, parent.slot if parent else None),
                offset=tuple((h - p) / scale for h, p in zip(head, parent_head)),
                channels=[0] * 6, matrix1=list(identity),
                matrix2=identity[:12] + [head[0], head[1], head[2], 1.0],
                parent=parent,
            )
            (parent.children if parent else tree.children).append(ske)
            names.append(bone.name)
            for child in bone.children:
                add(child, ske)

        for bone in bones:
            if bone.parent is None:
                add(bone, None)
        ordered = list(tree.bones())
        # tree.bones() is depth-first like add(), so names line up
        default_channels(ordered)
        tree.channel_word = sum(1 for b in ordered for c in b.channels if c)
        print(f"BES Export: built a new skeleton with {len(ordered)} bones "
              f"(no collision data, default channel numbering)")
        return tree, names

    def _convert_bone_part_to_node(self, obj: bpy.types.Object, holder_of_group=None):
        """Convert a Blender bone part object to BESNode.

        This uses the regular node conversion but preserves bone part naming
        and uses stored original transform for roundtrip accuracy.
        For bone parts, creates BESBoneVertex to preserve bone weights.

        Args:
            obj: Blender mesh object with bes_is_bone_part property

        Returns:
            (BESNode or None, [(per-vertex [(holder bone, weight)], hardware) per mesh])
        """
        if obj.type != 'MESH':
            return None, []

        # Get the original bone name (not Blender object name which may have .001 suffix)
        bone_name = obj.get('bes_bone_name', obj.name)

        node = BESNode(
            name=bone_name,
            name_hash=calculate_name_hash(bone_name),
        )

        # Use original transform if available for roundtrip accuracy
        if 'bes_original_matrix' in obj:
            try:
                bes_matrix = json.loads(obj['bes_original_matrix'])
                translation = tuple(obj.get('bes_original_translation', [0, 0, 0]))
                rotation = tuple(obj.get('bes_original_rotation', [0, 0, 0]))
                scale = tuple(obj.get('bes_original_scale', [1, 1, 1]))

                node.transform = BESTransform(
                    translation=translation,
                    rotation=rotation,
                    scale=scale,
                    matrix=bes_matrix,
                )
            except (json.JSONDecodeError, ValueError):
                node.transform = self._convert_transform(obj)
        else:
            node.transform = self._convert_transform(obj)

        # Convert mesh data with the skin weights taken from the vertex groups
        mesh_weights = []
        if obj.data:
            meshes, mesh_weights = self._convert_bone_meshes(obj, holder_of_group or {})
            node.meshes.extend(meshes)

        # Restore properties if present
        if 'bes_user_properties' in obj:
            props_text = obj['bes_user_properties']
            node.properties = BESProperties(raw_text=props_text)

        return node, mesh_weights

    def _convert_transform(self, obj: bpy.types.Object) -> BESTransform:
        """Convert Blender object transform to BES transform.

        Args:
            obj: Blender object

        Returns:
            BESTransform with matrix and location/rotation/scale
        """
        # Use original BES matrix if available (for roundtrip), otherwise compute from Blender
        if 'bes_original_matrix' in obj:
            try:
                bes_matrix = json.loads(obj['bes_original_matrix'])
            except (json.JSONDecodeError, ValueError):
                bes_matrix = [[obj.matrix_local[col][row] for col in range(4)] for row in range(4)]
        else:
            # BES stores matrices column-major (translation in column 3)
            # Blender Matrix is indexed [row][col] but stores column-major internally
            # We need to transpose to get the correct layout for BES
            bes_matrix = [[obj.matrix_local[col][row] for col in range(4)] for row in range(4)]

        return BESTransform(
            translation=tuple(obj.location),
            rotation=tuple(obj.rotation_euler),
            scale=tuple(obj.scale),
            matrix=bes_matrix,
        )

    def _build_regular_model(self, bes_file: BESFile):
        """Build BES file structure for regular (non-skeletal) model.

        Args:
            bes_file: BES file to populate
        """
        # Create root node - always named "Scene Root" to match original BES format
        # If there's exactly one top-level object named "Scene Root", use its children directly
        root_candidates = [obj for obj in self._objects if obj.name == "Scene Root"]

        if len(root_candidates) == 1 and len(self._objects) == 1:
            # Re-imported scene: "Scene Root" is the only top-level object
            # Use it as root and export its children
            scene_root_obj = root_candidates[0]
            bes_file.root_node = BESNode(
                name="Scene Root",
                name_hash=calculate_name_hash("Scene Root"),
            )
            # Add Scene Root's children directly (sorted by import order)
            sorted_children = sorted(scene_root_obj.children,
                                     key=lambda c: c.get('bes_import_order', float('inf')))
            for child_obj in sorted_children:
                child_node = self._convert_object(child_obj)
                if child_node:
                    child_node.parent = bes_file.root_node
                    bes_file.root_node.children.append(child_node)
        else:
            # New scene or multiple top-level objects
            bes_file.root_node = BESNode(
                name="Scene Root",
                name_hash=calculate_name_hash("Scene Root"),
            )
            # Add objects as children of root
            for obj in self._objects:
                child_node = self._convert_object(obj)
                if child_node:
                    child_node.parent = bes_file.root_node
                    bes_file.root_node.children.append(child_node)

    def _get_export_name(self, obj: bpy.types.Object) -> str:
        """Get the proper export name with prefix restored.

        Args:
            obj: Blender object

        Returns:
            Object name with proper prefix for BES export
        """
        name = obj.name

        # Check if we have stored prefix from import
        original_prefix = obj.get('bes_original_prefix', '')
        if original_prefix and not name.startswith(original_prefix):
            return original_prefix + name

        # Check collision type and reconstruct prefix
        obj_type = obj.get('bes_object_type', 'normal')

        if obj_type == 'player' and not name.startswith('^K'):
            return '^K' + name
        elif obj_type == 'bullets' and not name.startswith('^SF'):
            return '^SF' + name
        elif obj_type == 'sphere' and not name.startswith('^SK'):
            return '^SK' + name
        elif obj_type == 'auxiliary' and not name.startswith('!'):
            return '!' + name
        elif obj_type == 'effect':
            # Reconstruct effect sphere name
            if not name.startswith('@'):
                mat = obj.get('bes_effect_material', '')
                slowdown = obj.get('bes_effect_slowdown', 0)
                if mat:
                    return f'@{mat}{slowdown}-{name}'
                return '@' + name
        elif obj_type == 'lod_hidden':
            # Reconstruct LOD prefix
            lod_level = obj.get('bes_lod_level', 1)
            prefix = '>' * lod_level
            if not name.startswith('>'):
                return prefix + name

        return name

    def _convert_object(self, obj: bpy.types.Object) -> Optional[BESNode]:
        """Convert Blender object to BES node.

        Args:
            obj: Blender object

        Returns:
            BES node or None
        """
        # Get proper export name with prefix
        export_name = self._get_export_name(obj)

        node = BESNode(
            name=export_name,
            name_hash=calculate_name_hash(export_name),
        )

        # Set transform
        # NOTE: Use raw coordinates without conversion to match importer behavior
        # The importer uses raw BES coords for location/rotation/scale

        # Use original BES matrix if available (for roundtrip), otherwise compute from Blender
        if 'bes_original_matrix' in obj:
            try:
                bes_matrix = json.loads(obj['bes_original_matrix'])
            except (json.JSONDecodeError, ValueError):
                bes_matrix = [[obj.matrix_local[col][row] for col in range(4)] for row in range(4)]
        else:
            # BES stores matrices column-major (translation in column 3)
            # Blender Matrix is indexed [row][col] but stores column-major internally
            # We need to transpose to get the correct layout for BES
            bes_matrix = [[obj.matrix_local[col][row] for col in range(4)] for row in range(4)]

        node.transform = BESTransform(
            translation=tuple(obj.location),
            rotation=tuple(obj.rotation_euler),
            scale=tuple(obj.scale),
            matrix=bes_matrix,
        )

        # Convert mesh data - one mesh per material
        if obj.type == 'MESH' and obj.data:
            meshes = self._convert_meshes(obj)
            node.meshes.extend(meshes)

            # Calculate bounding box from all meshes
            if meshes:
                all_verts = []
                for mesh in meshes:
                    all_verts.extend([v.position for v in mesh.vertices])
                radius = calculate_bounding_sphere_radius(all_verts)
                node.bbox = (radius, radius, radius)

        # Convert custom properties
        # Check if original had properties (even empty ones)
        if 'bes_user_properties' in obj:
            props_text = obj['bes_user_properties']
            node.properties = BESProperties(raw_text=props_text)
        else:
            # For new objects, generate from custom properties
            props_text = self._convert_properties(obj)
            if props_text:
                node.properties = BESProperties(raw_text=props_text)

        # Restore collision chunk data if present
        if 'bes_collision_chunk' in obj:
            try:
                collision_data = json.loads(obj['bes_collision_chunk'])
                node.collision = BESCollision(
                    name=node.name,
                    collision_type=collision_data.get('collision_type', 2),
                    center=tuple(collision_data.get('center', [0.0, 0.0, 0.0])),
                    raw_vertex_data=base64.b64decode(collision_data.get('raw_vertex_data', '')) if collision_data.get('raw_vertex_data') else b'',
                    raw_face_data=base64.b64decode(collision_data.get('raw_face_data', '')) if collision_data.get('raw_face_data') else b'',
                    raw_bone_data=base64.b64decode(collision_data.get('raw_bone_data', '')) if collision_data.get('raw_bone_data') else b'',
                    raw_trailing=base64.b64decode(collision_data.get('raw_trailing', '')) if collision_data.get('raw_trailing') else b'',
                )
            except (json.JSONDecodeError, KeyError, ValueError):
                pass  # Skip if collision data is corrupted

        # Convert children (sorted by import order for consistency)
        sorted_children = sorted(obj.children, key=lambda c: c.get('bes_import_order', float('inf')))
        for child in sorted_children:
            child_node = self._convert_object(child)
            if child_node:
                child_node.parent = node
                node.children.append(child_node)

        return node

    def _convert_bone_meshes(self, obj: bpy.types.Object, holder_of_group: dict):
        """Convert a body part mesh to BES meshes and its skin weights.

        Weights come from the vertex groups (group name = Blender bone that
        deforms the vertex). Each group is written to the records/palette slot
        of a child of that bone (holder_of_group), as the engine deforms a slot
        with its parent's pose (0x10092320). Meshes that were FVF-skinned keep
        FVF blend weights (up to 4 influences); plain meshes (0x112 heads) are
        written static and skinned through the records only.

        Args:
            obj: Blender mesh object (rest mesh, modifiers are not applied)
            holder_of_group: {bone name: SkeletonBone holding its records}

        Returns:
            (meshes, [(per-vertex [(holder, weight)], hardware) per mesh])
        """
        vertex_flags = int(obj.get('bes_vertex_flags', 0))
        skinned = bool(vertex_flags & 0x1000) or not vertex_flags
        base_flags = vertex_flags if vertex_flags & 0x1000 else 0x1118
        explicit_wanted = skeletal_weight_count(base_flags) or 1

        # Rest mesh without the armature modifier
        mesh_data = obj.to_mesh()
        if not mesh_data:
            return [], []

        # Triangulate (keeps vertex indices)
        import bmesh
        bm = bmesh.new()
        bm.from_mesh(mesh_data)
        bmesh.ops.triangulate(bm, faces=bm.faces)
        bm.to_mesh(mesh_data)
        bm.free()

        uv_layer = mesh_data.uv_layers.active
        mesh_data.calc_loop_triangles()

        # Per Blender vertex: [(holder, weight)], normalised, largest first
        group_names = {g.index: g.name for g in obj.vertex_groups}
        warned = set()
        vertex_influences = []
        for vert in obj.data.vertices:
            weights = {}
            for g in vert.groups:
                name = group_names.get(g.group)
                if g.weight <= 0.0 or name is None:
                    continue
                holder = holder_of_group.get(name)
                if holder is None:
                    if name not in warned:
                        warned.add(name)
                        print(f"BES Export: vertex group '{name}' of '{obj.name}' has no skin slot "
                              f"(not a bone with child bones), ignored")
                    continue
                weights[id(holder)] = (holder, weights.get(id(holder), (holder, 0.0))[1] + g.weight)
            items = sorted(weights.values(), key=lambda hw: -hw[1])
            if skinned:
                items = items[:4]
            total = sum(w for _h, w in items)
            if items and abs(total - 1.0) > 1e-6:
                items = [(h, w / total) for h, w in items]
            vertex_influences.append(items)

        tris_by_material: Dict[int, list] = {}
        for tri in mesh_data.loop_triangles:
            tris_by_material.setdefault(tri.material_index, []).append(tri)

        result = []
        result_weights = []
        for blender_mat_idx in sorted(tris_by_material.keys()):
            tris = tris_by_material[blender_mat_idx]

            bes_mat_index = NO_MATERIAL
            if blender_mat_idx < len(mesh_data.materials) and mesh_data.materials[blender_mat_idx]:
                mat = mesh_data.materials[blender_mat_idx]
                bes_mat_index = self._material_indices.get(mat, None)
                if bes_mat_index is None:
                    bes_mat_index = self._material_indices_by_name.get(mat.name, NO_MATERIAL)

            bes_mesh = BESMesh(material_index=bes_mat_index)
            mesh_weights = []
            vertex_map: Dict[tuple, int] = {}
            explicit = explicit_wanted
            if skinned:
                needed = max((len(vertex_influences[v]) for t in tris for v in t.vertices), default=1)
                explicit = min(max(explicit_wanted, needed - 1), 4)
            flags = fvf_skin_flags(base_flags, explicit)

            for tri in tris:
                face_indices = []
                for i, orig_vert_idx in enumerate(tri.vertices):
                    loop_idx = tri.loops[i]
                    vert = mesh_data.vertices[orig_vert_idx]
                    pos = tuple(vert.co)
                    normal = tuple(vert.normal)

                    if uv_layer:
                        uv = uv_layer.data[loop_idx].uv
                        bes_uv = blender_to_bes_uv(tuple(uv))
                        uv_key = (round(bes_uv[0], 6), round(bes_uv[1], 6))
                    else:
                        bes_uv = (0.0, 0.0)
                        uv_key = None

                    vertex_key = (orig_vert_idx, uv_key)
                    if vertex_key in vertex_map:
                        new_vert_idx = vertex_map[vertex_key]
                    else:
                        new_vert_idx = len(bes_mesh.vertices)
                        influences = vertex_influences[orig_vert_idx]
                        if skinned:
                            slots = [(h.slot, w) for h, w in influences] or [(0, 1.0)]
                            weights, indices = encode_fvf_influences(slots, explicit)
                            bes_vert = BESBoneVertex(
                                position=pos, weights=weights, normal=normal,
                                uv=bes_uv, bone_indices=indices, flags=flags,
                            )
                        else:
                            bes_vert = BESVertex(position=pos, normal=normal,
                                                 uvs=[bes_uv], flags=vertex_flags)
                        bes_mesh.vertices.append(bes_vert)
                        mesh_weights.append(influences)
                        vertex_map[vertex_key] = new_vert_idx
                    face_indices.append(new_vert_idx)

                bes_mesh.faces.append(BESFace(a=face_indices[0], b=face_indices[1], c=face_indices[2]))

            if bes_mesh.vertices and bes_mesh.faces:
                result.append(bes_mesh)
                result_weights.append((mesh_weights, skinned))

        obj.to_mesh_clear()
        return result, result_weights

    def _convert_meshes(self, obj: bpy.types.Object) -> List[BESMesh]:
        """Convert Blender mesh to multiple BES meshes (one per material).

        BES format requires separate MESH chunks for each material.
        Blender stores UVs per-loop (per triangle corner), but BES format
        stores UVs per-vertex. When a vertex is shared by triangles with
        different UVs, we must duplicate the vertex.

        Args:
            obj: Blender mesh object

        Returns:
            List of BES meshes (one per material used)
        """
        # Get evaluated mesh (with modifiers applied)
        depsgraph = self.context.evaluated_depsgraph_get()
        eval_obj = obj.evaluated_get(depsgraph)
        mesh_data = eval_obj.to_mesh()

        if not mesh_data:
            return []

        # Triangulate
        import bmesh
        bm = bmesh.new()
        bm.from_mesh(mesh_data)
        bmesh.ops.triangulate(bm, faces=bm.faces)
        bm.to_mesh(mesh_data)
        bm.free()

        # Get UV layer
        uv_layer = mesh_data.uv_layers.active

        # Calculate loop triangles
        mesh_data.calc_loop_triangles()

        # Group triangles by material index
        tris_by_material: Dict[int, list] = {}
        for tri in mesh_data.loop_triangles:
            mat_idx = tri.material_index
            if mat_idx not in tris_by_material:
                tris_by_material[mat_idx] = []
            tris_by_material[mat_idx].append(tri)

        # Create one BESMesh per material
        result = []
        for blender_mat_idx in sorted(tris_by_material.keys()):
            tris = tris_by_material[blender_mat_idx]

            # Get BES material index
            bes_mat_index = NO_MATERIAL
            if blender_mat_idx < len(mesh_data.materials) and mesh_data.materials[blender_mat_idx]:
                mat = mesh_data.materials[blender_mat_idx]
                # Look up by object first, then by name (handle object identity issues)
                bes_mat_index = self._material_indices.get(mat, None)
                if bes_mat_index is None:
                    # Fallback: look up by name
                    bes_mat_index = self._material_indices_by_name.get(mat.name, NO_MATERIAL)

            bes_mesh = BESMesh(material_index=bes_mat_index)

            # Map: (original_vert_idx, uv_tuple) -> new_vert_idx for this mesh
            vertex_map: Dict[tuple, int] = {}

            for tri in tris:
                face_indices = []

                for i, orig_vert_idx in enumerate(tri.vertices):
                    loop_idx = tri.loops[i]

                    # Get vertex data (raw coordinates)
                    vert = mesh_data.vertices[orig_vert_idx]
                    pos = tuple(vert.co)
                    normal = tuple(vert.normal)

                    # Get UV (or empty if no UV layer)
                    if uv_layer:
                        uv = uv_layer.data[loop_idx].uv
                        bes_uv = blender_to_bes_uv(tuple(uv))
                        # Round UV for comparison (avoid floating point issues)
                        uv_key = (round(bes_uv[0], 6), round(bes_uv[1], 6))
                        uvs_list = [bes_uv]
                    else:
                        # No UV layer means no UVs in original mesh - preserve this
                        uv_key = None
                        uvs_list = []

                    vertex_key = (orig_vert_idx, uv_key)

                    if vertex_key in vertex_map:
                        new_vert_idx = vertex_map[vertex_key]
                    else:
                        new_vert_idx = len(bes_mesh.vertices)
                        bes_vert = BESVertex(
                            position=pos,
                            normal=normal,
                            uvs=uvs_list,
                        )
                        bes_mesh.vertices.append(bes_vert)
                        vertex_map[vertex_key] = new_vert_idx

                    face_indices.append(new_vert_idx)

                bes_mesh.faces.append(BESFace(
                    a=face_indices[0],
                    b=face_indices[1],
                    c=face_indices[2],
                ))

            if bes_mesh.vertices and bes_mesh.faces:
                result.append(bes_mesh)

        # Clean up
        eval_obj.to_mesh_clear()

        return result

    def _convert_properties(self, obj: bpy.types.Object) -> str:
        """Convert object custom properties to INI format.

        Syncs UI PropertyGroup values to raw text format before export.
        This ensures any changes made in the UI panels are exported.

        Args:
            obj: Blender object

        Returns:
            INI format string
        """
        # Sync from UI PropertyGroup if available
        if hasattr(obj, 'bes'):
            try:
                props = read_properties_from_object(obj)
                if props:
                    return serialize_user_properties(props)
            except Exception:
                pass  # Fall back to stored raw text

        # Fall back to stored raw property text from import
        if 'bes_user_properties' in obj:
            return obj['bes_user_properties']

        # Internal properties that shouldn't be exported to BES
        INTERNAL_PROPS = {
            'bes_object_type',
            'bes_original_prefix',
            'bes_is_collision',
            'bes_collision_type',
            'bes_collision_name',
            'bes_is_effect_sphere',
            'bes_effect_material',
            'bes_effect_slowdown',
            'bes_is_auxiliary',
            'bes_is_lod',
            'bes_lod_level',
            'bes_user_properties',
            'bes_lod_distance',
            'bes_import_order',
            'bes_original_matrix',
            'bes_collision_chunk',
            # Bone part related
            'bes_is_bone_part',
            'bes_bone_name',
            'bes_damage_state',
            'bes_body_part',
            'bes_part_index',
            'bes_original_translation',
            'bes_original_rotation',
            'bes_original_scale',
            # Bone weight data (stored as JSON)
            'bes_bone_weights',
            'bes_bone_indices',
            'bes_vertex_flags',
            # Skeleton related
            'bes_skeleton_name',
        }

        lines = []

        for key, value in obj.items():
            if key.startswith('bes_') and key not in INTERNAL_PROPS:
                prop_name = key[4:]  # Remove 'bes_' prefix

                # Format value appropriately
                if isinstance(value, bool):
                    lines.append(f'{prop_name}={int(value)}')
                elif isinstance(value, float):
                    lines.append(f'{prop_name}={value:.6f}')
                else:
                    lines.append(f'{prop_name}={value}')

        return '\n'.join(lines)

    def _count_faces(self, node: BESNode) -> int:
        """Count total faces in node hierarchy.

        Args:
            node: Root node

        Returns:
            Total face count
        """
        count = sum(len(mesh.faces) for mesh in node.meshes)

        for child in node.children:
            count += self._count_faces(child)

        return count
