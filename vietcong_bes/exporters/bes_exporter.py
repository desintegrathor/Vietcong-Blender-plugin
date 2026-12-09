# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
BES Exporter

Main export function that converts Blender scene to BES format.
"""

import os
import zlib
import bpy
import base64
import json
import struct
from mathutils import Matrix, Vector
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
from ..core.surface_codes import NO_CODE, field_for_code, is_code_set, normalize_code
from ..core.uv_sets import (
    MAIN_UV, MULTI_UV, OVERLAY_UV, LIGHTMAP_UV, ENVIRONMENT_UV, pteromat_uv_names,
)
from ..core.constants import (
    BES_MAGIC,
    BES_VERSION_8,
    EXPORTER_BLENDER,
    TransparencyType,
    TRANSPARENCY_UI_VALUES,
    NO_MATERIAL,
    COLLISION_PREFIXES,
    SPECIAL_PREFIXES,
    PREFIX_FOR_TYPE,
    STDMAT_SLOT_NAMES,
    STDMAT_LEGACY_SLOT_NAMES,
    STDMAT_TWO_SIDED,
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
                if int(ui_transparency) != int(imported[0]):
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
        try:
            exporter.export()
        finally:
            # Non-fatal problems for the caller (the operator reports them)
            sink = options.get('warnings')
            if isinstance(sink, list):
                sink.extend(exporter.warnings)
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
        # 'Scene Root' object written as the file's root node (model origin)
        self._root_obj: Optional[bpy.types.Object] = None
        # Nested objects imported by an older plugin version (see _is_legacy_import)
        self._legacy_warned: Set[str] = set()
        # Non-fatal problems, printed and available to the operator
        self._warnings: List[str] = []
        # Material name -> UV map names of its UV sets, in vertex order
        self._material_uv_names: Dict[str, List[str]] = {}

    @property
    def warnings(self) -> List[str]:
        """Non-fatal problems found during export."""
        return list(self._warnings)

    def export(self):
        """Export the scene to BES file."""
        # Gather objects to export
        self._gather_objects()

        # Collect and create materials
        self._collect_materials()

        # Build BES file structure
        bes_file = self._build_bes_file()

        if self._legacy_warned:
            print("BES Export: objects imported by a plugin older than 1.3.0 were written with their "
                  "location/rotation/scale as the absolute (model-space) transform, as that importer set "
                  "them: " + ", ".join(sorted(self._legacy_warned)) + ". Re-import the BES file if they "
                  "were re-parented or their parents moved.")
        if self._legacy_warned:
            self._warnings.append(f"{len(self._legacy_warned)} nested object(s) imported by a plugin older than "
                                  f"1.3.0 were written from their location/rotation/scale (see console)")
        for message in self._warnings:
            print(f"BES Export warning: {message}")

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
            # Imported materials keep their stored field (even an empty one) so
            # they roundtrip; anything else without a code is written as '- ',
            # the only value the game reads as "no collision" (any other value,
            # zeros included, makes the object solid)
            collision = mat.get('bes_collision_material', NO_CODE)
            if ui_code is not None:
                collision = normalize_code(ui_code) if is_code_set(ui_code) else NO_CODE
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
                    coords = json.loads(mat.get('bes_texture_coords', '{}'))
                    for tex_slot, tex_filename in texture_names.items():
                        coord = int(coords.get(tex_slot, 0))
                        bes_mat.textures[tex_slot] = BESTexture(
                            filename=tex_filename,
                            u_tile=bool(coord & 0x01) if coord else True,
                            v_tile=bool(coord & 0x02) if coord else True,
                            flags=coord,
                        )
                except (json.JSONDecodeError, ValueError, TypeError):
                    pass
            elif mat.use_nodes:
                # Fallback: find diffuse texture from shader nodes
                diffuse_tex = self._find_diffuse_texture(mat)
                if diffuse_tex:
                    no_mipmap = bool(mat.get('bes_diffuse_no_mipmap', False))
                    bes_mat.textures['diffuse_1'] = BESTexture(
                        filename=diffuse_tex,
                        u_tile=True,
                        v_tile=True,
                        flags=self._coord_word('diffuse_1', 3, True) if no_mipmap else 0,
                    )
                    bes_mat.texture_flags |= 0x010000  # DIFFUSE_1 flag

            # Multitexture / Overlay / LightMap set in the BES panels (custom
            # properties). Only those change an imported material's textures.
            changed = self._add_layers(mat, bes_mat)
            changed = self._add_lightmap(mat, bes_mat) or changed
            if changed:
                if mat.get('bes_multi_lightmap') and 'diffuse_2' in bes_mat.textures:
                    self._key_lightmap(mat, bes_mat)
                self._order_textures(bes_mat)
            self._material_uv_names[mat.name] = self._uv_layout(mat, bes_mat, changed)
            return bes_mat

        else:
            # Standard material (for compatibility)
            from ..core.bes_types import BESStandardMaterial
            bes_mat = BESStandardMaterial(
                name=mat.name,
                index=len(self._materials),
            )

            # Flags dword (bit 0 = two-sided). Materials imported by older
            # versions stored it read as a float ('bes_material_id').
            if 'bes_std_flags' in mat:
                std_flags = int(mat['bes_std_flags']) & 0xFFFFFFFF
            else:
                std_flags = struct.unpack('<I', struct.pack('<f', float(mat.get('bes_material_id', 0.0))))[0]
            known_render = ('bes_two_sided' in mat or mat.get('bes_render_ui_imported') is not None
                            or ('bes_std_flags' not in mat and 'bes_material_id' not in mat))
            if known_render:
                bes_mat.flags = (std_flags & ~STDMAT_TWO_SIDED) | (STDMAT_TWO_SIDED if two_sided else 0)
            else:
                bes_mat.flags = std_flags  # imported by an older version: keep the file's bit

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
            # The game reads '#N' at the start of the field as the alpha mode
            # (same as a PteroMat's transparency); a transparency set in the
            # Rendering panel rewrites those two bytes (and so wins over the
            # collision code there)
            stdmat_current = 'bes_stdmat_layout' in mat or 'bes_map_flags' not in mat
            if stdmat_current and transparency != bes_mat.transparency_type:
                tag = int(transparency).to_bytes(4, 'little')[:2]
                if tag[0:1] != b'#':
                    tag = NO_CODE.encode('latin-1')[:2].ljust(2, b' ')
                bes_mat.unknown_field = tag + bytes(bes_mat.unknown_field[2:4]).ljust(2, b'\x00')

            # Restore map_flags from custom property
            bes_mat.map_flags = mat.get('bes_map_flags', 0)

            # Restore textures from stored custom properties. Materials
            # imported before 'bes_stdmat_layout' 2 used the 3ds Max slot
            # names for bits 0x002/0x200/0x400/0x800.
            legacy = int(mat.get('bes_stdmat_layout', 1)) < 2
            for flag, slot in STDMAT_SLOT_NAMES.items():
                stored = slot
                if legacy:
                    stored = next((old for old, new in STDMAT_LEGACY_SLOT_NAMES.items() if new == slot), slot)
                    if slot == 'opacity':
                        stored = None  # 0x100 was not read by older versions
                if stored is None:
                    continue
                filename = mat.get(f'bes_tex_{stored}_filename')
                if filename:
                    no_mipmap = mat.get(f'bes_tex_{stored}_no_mipmap')
                    flags = int(mat.get(f'bes_tex_{stored}_flags', 0))
                    if no_mipmap is not None:
                        flags = (flags & ~0x10) | (0x10 if no_mipmap else 0)
                    slot_key = stored
                    bes_mat.textures[slot] = BESTexture(
                        filename=filename,
                        flags=flags,
                        u_tile=mat.get(f'bes_tex_{slot_key}_u_tile', True),
                        v_tile=mat.get(f'bes_tex_{slot_key}_v_tile', True),
                        u_mirror=mat.get(f'bes_tex_{slot_key}_u_mirror', False),
                        v_mirror=mat.get(f'bes_tex_{slot_key}_v_mirror', False),
                    )

            # Layers named after their slot in the node tree, for materials
            # made in Blender ('structure', 'overlay', 'environment_1', ...)
            if 'bes_map_flags' not in mat:
                for slot in ('structure', 'overlay', 'environment_1', 'environment_2'):
                    file = self._node_texture(mat, slot)
                    if file and slot not in bes_mat.textures:
                        bes_mat.textures[slot] = BESTexture(filename=file, u_tile=True, v_tile=True, flags=0x03)

            # If no stored textures, try to find from nodes (for newly created materials)
            if 'diffuse' not in bes_mat.textures and 'bes_map_flags' not in mat and mat.use_nodes:
                diffuse_tex = self._node_texture(mat, 'diffuse') or self._find_diffuse_texture(mat)
                if diffuse_tex:
                    no_mipmap = bool(mat.get('bes_diffuse_no_mipmap', False))
                    bes_mat.textures['diffuse'] = BESTexture(
                        filename=diffuse_tex,
                        u_tile=True,
                        v_tile=True,
                        flags=0x13 if no_mipmap else 0x03,
                    )
            # The writer derives the map flags from the textures present
            for flag, slot in STDMAT_SLOT_NAMES.items():
                if slot in bes_mat.textures:
                    bes_mat.map_flags |= flag

            return bes_mat

    # PteroMat texture flags of the two LightMap slots
    _LIGHTMAP_FLAGS = {'lightmap': 0x080000, 'lightmap_engine': 0x400000}

    # A PteroMat's Multitexture, Overlay and environment maps: (custom
    # property, texture flag, default UV map). The record's coordinate word
    # carries the layer in its upper half (the flag >> 16 in bits 16-23).
    _LAYER_SLOTS = {'diffuse_2': ('bes_multi', 0x020000, MULTI_UV),
                    'diffuse_3': ('bes_overlay', 0x040000, OVERLAY_UV),
                    'environment_1': ('bes_env1', 0x100000, ENVIRONMENT_UV),
                    'environment_2': ('bes_env2', 0x200000, None)}
    _OVERLAY_MULTI_FLAG = 0x800000
    # Coordinate word layer of each PteroMat slot (bits 16-23)
    _SLOT_LAYER = {'diffuse_1': 0x01, 'diffuse_2': 0x02, 'diffuse_3': 0x04, 'lightmap': 0x08,
                   'environment_1': 0x10, 'environment_2': 0x20, 'lightmap_engine': 0x40,
                   'overlay_multi': 0x80}
    # The order the original exporter lists a PteroMat's textures in: their flag bits
    _TEXTURE_ORDER = ('diffuse_1', 'diffuse_2', 'diffuse_3', 'lightmap', 'environment_1', 'environment_2',
                      'lightmap_engine', 'overlay_multi')

    # Image Texture nodes of the extra layers (not the diffuse texture)
    _LAYER_NODE_NAMES = frozenset({'diffuse_2', 'diffuse_3', 'overlay_multi', 'environment_1', 'environment_2',
                                   'lightmap', 'lightmap_engine', 'structure', 'overlay', 'Opacity'})

    def _coord_word(self, slot: str, tile: int, no_mipmap: bool) -> int:
        """Coordinate word of a texture record: layer << 16, wrap u/v (bits
        0/1), no mipmaps (0x10)."""
        return (self._SLOT_LAYER.get(slot, 0) << 16) | (tile & 0x03) | (0x10 if no_mipmap else 0)

    def _node_texture(self, mat: bpy.types.Material, slot: str) -> str:
        """File of an Image Texture node named or labelled after a slot
        ('diffuse_2', 'environment_1', ...), for materials made in Blender."""
        if not mat.use_nodes or not mat.node_tree:
            return ''
        for node in mat.node_tree.nodes:
            if node.type == 'TEX_IMAGE' and node.image and slot in (node.name, node.label):
                return os.path.basename(node.image.filepath) if node.image.filepath else node.image.name
        return ''

    def _add_layers(self, mat: bpy.types.Material, bes_mat: BESPteroMat) -> bool:
        """The material's Multitexture, Overlay and environment maps from
        custom properties (the Texture Layers panel).

        'bes_multi' / 'bes_overlay' / 'bes_env1' / 'bes_env2': texture file
        ('' = none); for a material made in Blender an Image Texture node
        named after the slot ('diffuse_2', 'diffuse_3', 'environment_1',
        'environment_2') works too. '<key>_uv': UV map it uses ('Multi' /
        'Overlay' / 'Environment' if not given); '<key>_tile': bit 0 wraps
        along u, bit 1 along v (3 if not given); '<key>_no_mipmap': load
        without mipmaps. 'bes_overlay_multi' writes the Overlay as overlay
        multitexture (flag 0x800000, shader 66/67, needs the Multitexture).

        In the game, Diffuse #2 (Multitexture) is typically one large picture
        over the whole area and Diffuse #3 (Overlay) a picture with alpha laid
        over it; the environment maps are reflections (camera-space texgen).
        Only the combinations in core.shader_ids.SHIPPED_SHADER_IDS are drawn
        (the validation reports others). Returns True if anything was set.
        """
        changed = False
        new_material = 'bes_texture_names' not in mat
        overlay_multi = bool(mat.get('bes_overlay_multi', False))
        for slot, (key, flag, _uv_default) in self._LAYER_SLOTS.items():
            file = mat.get(key, '')
            if not file and new_material:
                file = self._node_texture(mat, slot)
                if slot == 'diffuse_3' and not file:
                    file = self._node_texture(mat, 'overlay_multi')
            if not file:
                continue
            target, target_flag = slot, flag
            if slot == 'diffuse_3' and overlay_multi:
                target, target_flag = 'overlay_multi', self._OVERLAY_MULTI_FLAG
            tile = int(mat.get(key + '_tile', 3))
            no_mipmap = bool(mat.get(key + '_no_mipmap', False))
            old = bes_mat.textures.get(target)
            if old is not None and old.filename == file and (bes_mat.texture_flags & target_flag):
                if old.flags == 0 or ((old.flags & 0x03) == (tile & 0x03)
                                      and bool(old.flags & 0x10) == no_mipmap):
                    continue  # unchanged imported texture: keep its coord word
            if slot == 'diffuse_3':
                # Overlay and overlay multitexture exclude each other
                other, other_flag = (('diffuse_3', flag) if overlay_multi
                                     else ('overlay_multi', self._OVERLAY_MULTI_FLAG))
                bes_mat.textures.pop(other, None)
                bes_mat.texture_flags &= ~other_flag
            bes_mat.textures[target] = BESTexture(filename=file, u_tile=bool(tile & 1), v_tile=bool(tile & 2),
                                                  flags=self._coord_word(target, tile, no_mipmap))
            bes_mat.texture_flags |= target_flag
            changed = True
        return changed

    def _order_textures(self, bes_mat: BESPteroMat):
        """List the textures in their flags' order, as the original exporter
        wrote them (the game's loader counts them from the flags)."""
        rank = {slot: k for k, slot in enumerate(self._TEXTURE_ORDER)}
        bes_mat.textures = dict(sorted(bes_mat.textures.items(), key=lambda kv: rank.get(kv[0], len(rank))))

    def _add_lightmap(self, mat: bpy.types.Material, bes_mat: BESPteroMat) -> bool:
        """The material's LightMap from the LightMap panel (custom property
        'bes_lightmap', UV map 'bes_lightmap_uv').

        'Apply Engine Lights' (default) writes the 'LightMap Engine Lights'
        slot (0x400000), which the game draws multiplied with its vertex
        light; plain 'LightMap' (0x080000) is read but not drawn by the game.
        The loader counts a PteroMat's textures from these flags, so they
        must match the list. Returns True if the material's textures changed.
        """
        lm_file = mat.get('bes_lightmap', '')
        if not lm_file:
            return False
        slot = 'lightmap_engine' if mat.get('bes_lightmap_engine_lights', True) else 'lightmap'
        old = bes_mat.textures.get(slot)
        if old is not None and old.filename == lm_file and all(
                other == slot or other not in bes_mat.textures for other in self._LIGHTMAP_FLAGS):
            return False  # the imported lightmap, unchanged
        for other, flag in self._LIGHTMAP_FLAGS.items():
            bes_mat.textures.pop(other, None)
            bes_mat.texture_flags &= ~flag
        no_mipmap = bool(mat.get('bes_lightmap_no_mipmap', False))
        bes_mat.textures[slot] = BESTexture(filename=lm_file, u_tile=True, v_tile=True,
                                            flags=self._coord_word(slot, 3, no_mipmap) if no_mipmap else 0)
        bes_mat.texture_flags |= self._LIGHTMAP_FLAGS[slot]
        self._key_lightmap(mat, bes_mat)
        return True

    def _key_lightmap(self, mat: bpy.types.Material, bes_mat: BESPteroMat):
        """Keep materials with different lightmaps apart in the game.

        The renderer shares one material between all PteroMats it finds equal
        (pd3d8.dll material list lookup): it compares flags, collision,
        transparency, vegetation, the texture names and the diffuse texture's
        coord word, but not the lightmap. Bits 8-15 of the diffuse coord word
        are unused by the game files and only read by that comparison, so
        they carry a number per lightmap: 'bes_lightmap_key' (1-255, set by
        the bake), else one derived from the lightmap's name. Only called for
        lightmaps set in Blender, never for unchanged imported materials.
        """
        diffuse = bes_mat.textures.get('diffuse_1')
        lm = bes_mat.textures.get('lightmap_engine') or bes_mat.textures.get('lightmap')
        if lm is None and mat.get('bes_multi_lightmap'):
            # lightmap in the Multitexture (lights the Overlay too)
            lm = bes_mat.textures.get('diffuse_2')
        if diffuse is None or lm is None:
            return
        key = int(mat.get('bes_lightmap_key', 0)) & 0xFF or zlib.crc32(lm.filename.lower().encode()) % 255 + 1
        coord = diffuse.flags or (0x01 << 16) | (0x01 if diffuse.u_tile else 0) | (0x02 if diffuse.v_tile else 0)
        diffuse.flags = (coord & ~0xFF00) | (key << 8)

    def _uv_layout(self, mat: bpy.types.Material, bes_mat: BESPteroMat, changed: bool) -> List[str]:
        """UV map names of the material's UV sets, in vertex order
        (PTEROMAT_UV_ORDER: Ground, Overlay, Multitexture, Environment,
        LightMap). An imported material keeps the sets it was read with
        unless its textures were changed in Blender."""
        stored = mat.get('bes_uv_layers')
        if stored and not changed:
            try:
                return list(json.loads(stored))
            except (json.JSONDecodeError, ValueError, TypeError):
                pass
        custom = {
            OVERLAY_UV: mat.get('bes_overlay_uv', OVERLAY_UV) if mat.get('bes_overlay') else OVERLAY_UV,
            MULTI_UV: mat.get('bes_multi_uv', MULTI_UV) if mat.get('bes_multi') else MULTI_UV,
            LIGHTMAP_UV: mat.get('bes_lightmap_uv', LIGHTMAP_UV) if mat.get('bes_lightmap') else LIGHTMAP_UV,
            ENVIRONMENT_UV: mat.get('bes_env1_uv', ENVIRONMENT_UV) if mat.get('bes_env1') else ENVIRONMENT_UV,
        }
        return [custom.get(name, name) for name in pteromat_uv_names(bes_mat.texture_flags)]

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
            if node.type == 'TEX_IMAGE' and node.image and node.name not in self._LAYER_NODE_NAMES \
                    and node.label not in self._LAYER_NODE_NAMES:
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

        # Preview image: the imported file's, when the exported objects come
        # from that file (the writer writes zeros for versions that need one
        # and skips it for 0004/0005 unless one is given)
        bes_file.preview = self._original_preview()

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

    def _original_preview(self) -> Optional[BESPreview]:
        """Preview stored at import ('bes_original_preview'), if an exported
        object was imported from the same file."""
        scene = self.context.scene
        data = scene.get('bes_original_preview')
        source = scene.get('bes_original_preview_source')
        if not data or not source:
            return None
        sources = {o.get('bes_source_file') for o in self.context.scene.objects}
        if source not in sources:
            return None
        try:
            return BESPreview(pixels=base64.b64decode(data))
        except (ValueError, TypeError):
            return None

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

    @staticmethod
    def _is_legacy_import(obj: bpy.types.Object) -> bool:
        """Imported by a plugin version before 1.3.0.

        Those set location/rotation/scale straight from the file and parented
        without compensation, so for BES 0007+ files the object's basis is the
        file's absolute transform while Blender shows nested children at
        parent * file. They have import markers but no
        'bes_original_transform'.
        """
        if 'bes_original_transform' in obj:
            return False
        return 'bes_import_order' in obj or 'bes_original_matrix' in obj

    def _model_matrix(self, obj: bpy.types.Object) -> Matrix:
        """Model-space matrix of an exported object (Blender layout).

        Computed from the parent chain and matrix_basis, not matrix_world:
        matrix_world is only evaluated for visible objects and the importer
        hides LOD levels and collision helpers. The 'Scene Root' object used
        as the file's root is the model origin.
        """
        if obj == self._root_obj:
            return Matrix.Identity(4)
        if self._is_legacy_import(obj):
            if obj.parent is not None and obj.parent != self._root_obj and obj.name not in self._legacy_warned:
                self._legacy_warned.add(obj.name)
            # The basis already is the file's model-space transform
            return obj.matrix_basis.copy()
        if obj.parent is None:
            return obj.matrix_basis.copy()
        return self._model_matrix(obj.parent) @ obj.matrix_parent_inverse @ obj.matrix_basis

    @staticmethod
    def _close(a, b, tol: float = 1e-4) -> bool:
        return all(abs(x - y) <= tol * max(1.0, abs(y)) for ra, rb in zip(a, b) for x, y in zip(ra, rb))

    @staticmethod
    def _is_regular(bes_matrix) -> bool:
        """False for singular (e.g. all-zero placeholder) matrices."""
        try:
            m = Matrix([[bes_matrix[col][row] for col in range(4)] for row in range(4)])
            return abs(m.to_3x3().determinant()) > 1e-12
        except (IndexError, TypeError, ValueError):
            return False

    def _node_transform(self, obj: bpy.types.Object) -> Optional[BESTransform]:
        """BES transform of a regular node: its model-space matrix (the game
        reads the matrix; BES 0007+ matrices are absolute) and the matching
        translation/rotation/scale.

        An imported node whose model matrix is unchanged gets its original
        file values back, so imported files roundtrip exactly.
        """
        model = self._model_matrix(obj)

        original = obj.get('bes_original_transform')
        if original:
            try:
                original = json.loads(original)
                if original.get('none'):
                    # The file had no transform for this node: keep it that
                    # way while the object is not moved from its parent
                    if self._close(obj.matrix_basis, Matrix.Identity(4), 1e-6):
                        return None
                    raise KeyError('moved')
                if self._close(model, original['blender_model']):
                    trs = [tuple(v) for v in original['trs']]
                    verbatim = original.get('absolute', True) or original.get('parent_identity', False)
                    if verbatim and original.get('matrix') and self._is_regular(original['matrix']):
                        return BESTransform(translation=trs[0], rotation=trs[1], scale=trs[2],
                                            matrix=original['matrix'])
                    # The file was local to the parent (0004-0006): write the
                    # model matrix it described
                    bes_matrix = original['model']
                    m = Matrix([[bes_matrix[col][row] for col in range(4)] for row in range(4)])
                    loc, quat, sca = m.decompose()
                    return BESTransform(translation=tuple(loc), rotation=tuple(quat.to_euler('XYZ')),
                                        scale=tuple(sca), matrix=bes_matrix)
            except (json.JSONDecodeError, ValueError, KeyError, TypeError, IndexError):
                pass
        elif self._is_legacy_import(obj) and 'bes_original_matrix' in obj:
            try:
                bes_matrix = json.loads(obj['bes_original_matrix'])
                m = Matrix([[bes_matrix[col][row] for col in range(4)] for row in range(4)])
                if self._close(model, m):
                    return BESTransform(translation=tuple(obj.location), rotation=tuple(obj.rotation_euler),
                                        scale=tuple(obj.scale), matrix=bes_matrix)
            except (json.JSONDecodeError, ValueError, TypeError, IndexError):
                pass

        # BES matrices have the translation in row 3: the transpose of Blender's layout
        bes_matrix = [[model[col][row] for col in range(4)] for row in range(4)]
        if obj.parent is None and obj.rotation_mode == 'XYZ' and self._close(model, obj.matrix_basis, 1e-6):
            translation, rotation, scale = tuple(obj.location), tuple(obj.rotation_euler), tuple(obj.scale)
        else:
            loc, quat, sca = model.decompose()
            translation, rotation, scale = tuple(loc), tuple(quat.to_euler('XYZ')), tuple(sca)
        return BESTransform(translation=translation, rotation=rotation, scale=scale, matrix=bes_matrix)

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
            self._root_obj = scene_root_obj
            bes_file.root_node = BESNode(
                name="Scene Root",
                name_hash=calculate_name_hash("Scene Root"),
            )
            # Add Scene Root's children directly (sorted by import order)
            sorted_children = sorted(scene_root_obj.children,
                                     key=lambda c: c.get('bes_import_order', float('inf')))
            self._plan_instances(sorted_children)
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
            self._plan_instances(self._objects)
            for obj in self._objects:
                child_node = self._convert_object(obj)
                if child_node:
                    child_node.parent = bes_file.root_node
                    bes_file.root_node.children.append(child_node)

    def _plan_instances(self, top_objects: List[bpy.types.Object]):
        """Give mesh objects that share their mesh data a mesh instance ID
        (chunk 0x36).

        The first object of a group (in export order; an imported group's
        geometry carrier, 'bes_instance_source', first) writes the geometry,
        the others an empty MODEL with the same ID: the game gives them the
        carrier's mesh after loading (logs.dll FUN_100072c0). Only objects
        drawn normally take part: collision ('^K', '^S'), shadow ('$') and
        auxiliary ('!') objects are built by other code that ignores the ID
        (unless imported with one, which is kept for the round trip).
        Objects with modifiers or object-linked materials are written with
        their own geometry, since their result differs from the shared mesh.
        """
        self._instance_ids: Dict[str, int] = {}
        self._instance_sources: Set[str] = set()

        ordered = []

        def walk(obj):
            ordered.append(obj)
            for child in sorted(obj.children, key=lambda c: c.get('bes_import_order', float('inf'))):
                walk(child)

        for obj in top_objects:
            walk(obj)

        groups: Dict[str, List[bpy.types.Object]] = {}
        for obj in ordered:
            if obj.type != 'MESH' or obj.data is None or obj.modifiers:
                continue
            if any(slot.link == 'OBJECT' for slot in obj.material_slots):
                continue
            # (imported members keep their ID: some game files give one to
            # '!' objects too)
            if self._get_export_name(obj).startswith(('$', '^K', '^S', '!')) \
                    and obj.get('bes_instance_id') is None:
                continue
            groups.setdefault(obj.data.name, []).append(obj)

        groups = [members for members in groups.values() if len(members) > 1]
        # Imported groups keep their IDs (the file's order) when they are
        # still unambiguous; the rest are numbered after them
        used: Set[int] = set()
        keep: Dict[int, int] = {}
        for index, members in enumerate(groups):
            stored = {m.get('bes_instance_id') for m in members}
            if len(stored) == 1 and None not in stored:
                value = int(next(iter(stored)))
                if value > 0 and value not in used:
                    used.add(value)
                    keep[index] = value
        next_id = max(used, default=0) + 1
        for index, members in enumerate(groups):
            instance_id = keep.get(index)
            if instance_id is None:
                instance_id = next_id
                next_id += 1
            source = next((m for m in members if m.get('bes_instance_source')), members[0])
            self._instance_sources.add(source.name)
            for member in members:
                self._instance_ids[member.name] = instance_id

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
        elif obj_type in ('shadow', 'flag80'):
            prefix = PREFIX_FOR_TYPE[obj_type]
            if not name.startswith(prefix):
                return prefix + name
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

        # Set transform: absolute (model-space) matrix, as BES 0008 stores it
        node.transform = self._node_transform(obj)

        instance_id = getattr(self, '_instance_ids', {}).get(obj.name)
        node.instance_id = instance_id
        is_instance = instance_id is not None and obj.name not in self._instance_sources

        # Node keyframes (chunk 0x37, ignored by the game) from the imported file
        keyframes = obj.get('bes_node_keyframes')
        if keyframes:
            try:
                node.keyframes_raw = bytes.fromhex(keyframes)
                node.has_model = True
            except (ValueError, TypeError):
                pass

        # Convert mesh data - one mesh per material (an instance takes the
        # geometry of its group's carrier in the game)
        if is_instance:
            node.has_model = True
        elif obj.type == 'MESH' and obj.data:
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

        # Main UV layer: the active one, unless that is one of the extra UV
        # sets (a bake makes the lightmap's active), then the first other one
        extra_names = {n for names in self._material_uv_names.values() for n in names[1:]}
        extra_names.update({LIGHTMAP_UV, MULTI_UV, OVERLAY_UV})
        uv_layer = mesh_data.uv_layers.active
        if uv_layer is not None and uv_layer.name in extra_names:
            uv_layer = next((l for l in mesh_data.uv_layers if l.name not in extra_names), uv_layer)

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

            # UV sets of this material, in vertex order: the main layer, then
            # the extra sets (Overlay, Multitexture, Environment, LightMap)
            mat_layers = self._uv_layers_for(obj, mesh_data, uv_layer, blender_mat_idx)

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
                    if mat_layers:
                        uvs_list = [blender_to_bes_uv(tuple(layer.data[loop_idx].uv)) for layer in mat_layers]
                        # Round UVs for comparison (avoid floating point issues)
                        uv_key = tuple(round(c, 6) for uv in uvs_list for c in uv)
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

    def _uv_layers_for(self, obj, mesh_data, main_layer, blender_mat_idx: int) -> list:
        """UV layers written for the faces of one material, in vertex order.

        A UV map the material needs but the mesh lacks is replaced by the main
        one, with a warning, so the vertex layout still matches the texture
        flags and the export does not fail.
        """
        if main_layer is None:
            return []
        mat = None
        if blender_mat_idx < len(mesh_data.materials):
            mat = mesh_data.materials[blender_mat_idx]
        names = None
        if mat is not None:
            names = self._material_uv_names.get(mat.name)
            if names is None and mat.get('bes_uv_layers') is not None:
                try:
                    names = list(json.loads(mat['bes_uv_layers']))
                except (json.JSONDecodeError, ValueError, TypeError):
                    names = None
        if not names:
            # New materials, and imported ones read without UVs: the main layer
            # (as earlier versions wrote) unless the import had none
            if mat is not None and mat.get('bes_uv_layers') is not None and names == []:
                return []
            return [main_layer]
        layers = [main_layer]
        for name in names[1:]:
            layer = mesh_data.uv_layers.get(name)
            if layer is None and name == ENVIRONMENT_UV:
                # The game generates environment coordinates (reflection
                # texgen); the set only keeps the vertex layout
                layer = main_layer
            elif layer is None:
                message = (f"{obj.name}: material '{mat.name}' needs UV map '{name}', which the mesh "
                           f"does not have; the main UV map was written in its place")
                if message not in self._warnings:
                    self._warnings.append(message)
                layer = main_layer
            layers.append(layer)
        return layers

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
            'bes_original_transform',
            'bes_source_file',
            'bes_collision_chunk',
            'bes_instance_id',
            'bes_instance_source',
            'bes_node_keyframes',
            'bes_is_shadow',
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
