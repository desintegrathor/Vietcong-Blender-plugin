# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
BES Importer

Main import function that converts BES data to Blender objects.
"""

import os
import bpy
import bmesh
import base64
import json
from mathutils import Vector, Matrix, Euler
from typing import Dict, Optional, List

# Blender 4.3+ removed EEVEE Legacy material properties (blend_method, shadow_method, show_transparent_back).
# In EEVEE Next, transparency is handled automatically via the Principled BSDF Alpha input.
_LEGACY_EEVEE = bpy.app.version < (4, 3, 0)

from ..core.bes_reader import read_bes_file
from ..core.bes_types import (
    BESFile,
    BESNode,
    BESMesh,
    BESMaterial,
    BESStandardMaterial,
    BESPteroMat,
    BESPteroLayer,
    BESBoneVertex,
    BESBonePart,
    BESSkeleton,
)
from ..core.constants import (
    COLLISION_PREFIXES,
    SPECIAL_PREFIXES,
    ALL_PREFIXES,
    NodeType,
)
from ..utils.math_utils import bes_to_blender_uv, bes_to_blender_coords
from ..properties import parse_user_properties, apply_properties_to_object


def is_collision_object(name: str) -> bool:
    """Check if object is collision mesh (^K, ^SF, ^SK prefix).

    Args:
        name: Object name

    Returns:
        True if object is a collision mesh
    """
    for prefix in COLLISION_PREFIXES:
        if name.startswith(prefix):
            return True
    return False


def get_object_type(name: str) -> tuple:
    """Get object type and clean name from prefix.

    Detects collision prefixes (^K, ^SF, ^SK), effect spheres (@),
    auxiliary objects (!), and LOD objects (>).

    Note: _LOD suffix objects are NOT detected here - LOD is determined
    by User Defined Properties (Lod=N) from the BES file.

    Args:
        name: Object name with potential prefix

    Returns:
        Tuple of (object_type, clean_name, prefix)
        object_type: 'player', 'bullets', 'sphere', 'auxiliary', 'effect', 'lod_hidden', or 'normal'
        clean_name: Name without prefix
        prefix: The detected prefix or empty string
    """
    # Check collision prefixes first (longest first for proper matching)
    for prefix in sorted(COLLISION_PREFIXES.keys(), key=len, reverse=True):
        if name.startswith(prefix):
            return COLLISION_PREFIXES[prefix], name[len(prefix):], prefix

    # Check special prefixes
    for prefix in sorted(SPECIAL_PREFIXES.keys(), key=len, reverse=True):
        if name.startswith(prefix):
            return SPECIAL_PREFIXES[prefix], name[len(prefix):], prefix

    return 'normal', name, ''


def get_collision_name(name: str) -> str:
    """Get name without collision or special prefix.

    Args:
        name: Object name with potential prefix

    Returns:
        Name without prefix
    """
    _, clean_name, _ = get_object_type(name)
    return clean_name


def parse_effect_sphere(name: str) -> dict:
    """Parse effect sphere name to extract material and slowdown.

    Effect sphere format: @[material][slowdown]-name
    Example: @WATR5-pond -> material='WATR', slowdown=5, name='pond'

    Args:
        name: Object name starting with @

    Returns:
        Dict with 'material', 'slowdown', 'name' keys, or empty dict if invalid
    """
    if not name.startswith('@'):
        return {}

    # Remove @ prefix
    rest = name[1:]

    # Try to extract material (4 chars) and slowdown (1 digit)
    if len(rest) >= 5 and rest[4].isdigit():
        material = rest[:4]
        slowdown = int(rest[4])

        # Rest after - is the name
        if len(rest) > 5 and rest[5] == '-':
            obj_name = rest[6:]
        else:
            obj_name = rest[5:]

        return {
            'material': material,
            'slowdown': slowdown,
            'name': obj_name,
        }

    return {'material': '', 'slowdown': 0, 'name': rest}


def import_bes(context, filepath: str, **options) -> set:
    """Import a BES file into Blender.

    Args:
        context: Blender context
        filepath: Path to BES file
        **options: Import options

    Returns:
        {'FINISHED'} on success, {'CANCELLED'} on failure
    """
    try:
        # Read BES file
        bes_file = read_bes_file(filepath)

        # Create importer instance
        importer = BESImporter(context, bes_file, options)
        importer.import_scene()

        return {'FINISHED'}

    except Exception as e:
        print(f"BES Import Error: {e}")
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


class BESImporter:
    """BES to Blender importer."""

    def __init__(self, context, bes_file: BESFile, options: dict):
        """Initialize importer.

        Args:
            context: Blender context
            bes_file: Parsed BES file
            options: Import options
        """
        self.context = context
        self.bes_file = bes_file
        self.options = options

        # Texture search settings from options
        self._search_textures = options.get('search_textures', True)
        self._search_subfolders = options.get('search_subfolders', True)
        self._search_game_folders = options.get('search_game_folders', True)
        self._import_materials = options.get('import_materials', True)
        self._import_hierarchy = options.get('import_hierarchy', True)
        self._import_collision = options.get('import_collision', True)
        self._hide_collision = options.get('hide_collision', True)

        # Material cache: BES index -> Blender material
        self._materials: Dict[int, bpy.types.Material] = {}

        # Texture search directories
        self._texture_dirs: List[str] = []
        if bes_file.filepath:
            self._texture_dirs.append(os.path.dirname(bes_file.filepath))

    def import_scene(self):
        """Import the complete BES scene."""
        # Create materials first
        self._create_materials()

        # Track object order for roundtrip export
        self._object_order = 0

        # Import scene hierarchy
        if self.bes_file.root_node:
            self._import_node(self.bes_file.root_node, None)

        # Import skeletal bone parts if this is a skeletal model
        if self.bes_file.skeleton:
            self._import_skeleton(self.bes_file.skeleton)

    def _create_materials(self):
        """Create Blender materials from BES materials."""
        for i, bes_mat in enumerate(self.bes_file.materials):
            blender_mat = self._create_material(bes_mat, i)
            self._materials[i] = blender_mat

    def _create_material(self, bes_mat: BESMaterial, list_index: int) -> bpy.types.Material:
        """Create a Blender material from BES material.

        Args:
            bes_mat: BES material
            list_index: Position in the materials list (for roundtrip export)

        Returns:
            Blender material
        """
        mat = bpy.data.materials.new(name=bes_mat.name)
        mat.use_nodes = True
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links

        # Clear default nodes
        nodes.clear()

        # Create output node
        output = nodes.new('ShaderNodeOutputMaterial')
        output.location = (300, 0)

        # Create Principled BSDF
        principled = nodes.new('ShaderNodeBsdfPrincipled')
        principled.location = (0, 0)
        links.new(principled.outputs['BSDF'], output.inputs['Surface'])

        # Store BES properties as custom properties
        mat['bes_material_type'] = bes_mat.material_type
        # Use list_index for roundtrip (position in BES materials list)
        mat['bes_index'] = list_index

        # Determine if material needs transparency
        needs_alpha = False

        if isinstance(bes_mat, BESPteroMat):
            # Store all PteroMat properties for roundtrip export
            mat['bes_collision_material'] = bes_mat.collision_material
            mat['bes_surface'] = bes_mat.surface
            mat['bes_transparency_type'] = bes_mat.transparency_type
            mat['bes_two_sided'] = bes_mat.two_sided
            mat['bes_faceted'] = bes_mat.faceted
            mat['bes_grow_type'] = bes_mat.grow_type
            mat['bes_grass_type'] = bes_mat.grass_type

            # Store material colors
            mat['bes_mat_diffuse'] = list(bes_mat.mat_diffuse)
            mat['bes_mat_ambient'] = list(bes_mat.mat_ambient)
            mat['bes_mat_specular'] = list(bes_mat.mat_specular)
            mat['bes_mat_self_illum'] = list(bes_mat.mat_self_illum)

            # Store material properties
            mat['bes_mat_opacity'] = bes_mat.mat_opacity
            mat['bes_mat_opacity_falloff'] = bes_mat.mat_opacity_falloff
            mat['bes_mat_glossiness'] = bes_mat.mat_glossiness
            mat['bes_mat_spec_level'] = bes_mat.mat_spec_level

            # Store shader properties
            mat['bes_shader_type_name'] = bes_mat.shader_type_name
            mat['bes_shader_filename'] = bes_mat.shader_filename

            # Store water/glass flags
            mat['bes_is_water'] = bes_mat.is_water
            mat['bes_is_glass'] = bes_mat.is_glass

            # Store water properties if applicable
            if bes_mat.is_water or bes_mat.water_env_blend != 0.0:
                mat['bes_water_env_blend'] = bes_mat.water_env_blend
                mat['bes_water_alpha_angle'] = bes_mat.water_alpha_angle
                mat['bes_water_sharpness'] = list(bes_mat.water_sharpness)
                mat['bes_water_shifting_xy'] = list(bes_mat.water_shifting_xy)
                mat['bes_water_shifting_uv'] = list(bes_mat.water_shifting_uv)

            # Apply material colors to Principled BSDF
            principled.inputs['Base Color'].default_value = (*bes_mat.mat_diffuse, 1.0)

            # Specular settings (convert 0-100 to 0-1 range)
            if 'Specular IOR Level' in principled.inputs:
                principled.inputs['Specular IOR Level'].default_value = bes_mat.mat_spec_level / 100.0
            elif 'Specular' in principled.inputs:
                principled.inputs['Specular'].default_value = bes_mat.mat_spec_level / 100.0

            # Roughness (inverse of glossiness)
            principled.inputs['Roughness'].default_value = 1.0 - (bes_mat.mat_glossiness / 100.0)

            # Self-illumination as emission
            if any(v > 0 for v in bes_mat.mat_self_illum):
                if 'Emission Color' in principled.inputs:
                    principled.inputs['Emission Color'].default_value = (*bes_mat.mat_self_illum, 1.0)
                    principled.inputs['Emission Strength'].default_value = 1.0
                elif 'Emission' in principled.inputs:
                    principled.inputs['Emission'].default_value = (*bes_mat.mat_self_illum, 1.0)

            # Handle transparency
            if bes_mat.is_transparent or bes_mat.mat_opacity < 100:
                needs_alpha = True
                if _LEGACY_EEVEE:
                    mat.blend_method = 'BLEND'
                principled.inputs['Alpha'].default_value = bes_mat.mat_opacity / 100.0

            # Handle two-sided
            if bes_mat.two_sided:
                mat.use_backface_culling = False

            # Handle faceted (flat shading) - stored for mesh import
            # Note: Flat shading is applied per-mesh, not per-material in Blender

            # Store texture_flags and texture names for roundtrip export
            mat['bes_texture_flags'] = bes_mat.texture_flags
            texture_names = {}
            for tex_slot, tex in bes_mat.textures.items():
                texture_names[tex_slot] = tex.filename
            mat['bes_texture_names'] = json.dumps(texture_names)

            # Load diffuse texture (base layer)
            if 'diffuse_1' in bes_mat.textures:
                self._add_texture_node(mat, bes_mat.textures['diffuse_1'], principled, 'Base Color', needs_alpha)

            # Load overlay textures (diffuse_2 = multitexture, diffuse_3 = overlay)
            if 'diffuse_2' in bes_mat.textures:
                self._add_overlay_texture(mat, bes_mat.textures['diffuse_2'], principled, 'diffuse_2', 'MULTIPLY')

            if 'diffuse_3' in bes_mat.textures:
                self._add_overlay_texture(mat, bes_mat.textures['diffuse_3'], principled, 'diffuse_3', 'OVERLAY')

        elif isinstance(bes_mat, BESPteroLayer):
            # Store all PteroLayer properties for roundtrip export
            mat['bes_surface'] = bes_mat.surface
            mat['bes_transparency_type'] = bes_mat.transparency_type
            mat['bes_two_sided'] = bes_mat.two_sided
            mat['bes_faceted'] = bes_mat.faceted
            mat['bes_grow_type'] = bes_mat.grow_type
            mat['bes_grass_type'] = bes_mat.grass_type
            mat['bes_shader_type'] = bes_mat.shader_type
            mat['bes_shader_filename'] = bes_mat.shader_filename

            # Store material colors
            mat['bes_mat_diffuse'] = list(bes_mat.mat_diffuse)
            mat['bes_mat_ambient'] = list(bes_mat.mat_ambient)
            mat['bes_mat_specular'] = list(bes_mat.mat_specular)
            mat['bes_mat_self_illum'] = list(bes_mat.mat_self_illum)

            # Store material properties
            mat['bes_mat_opacity'] = bes_mat.mat_opacity
            mat['bes_mat_opacity_falloff'] = bes_mat.mat_opacity_falloff
            mat['bes_mat_glossiness'] = bes_mat.mat_glossiness
            mat['bes_mat_spec_level'] = bes_mat.mat_spec_level

            # Store water/glass flags
            mat['bes_is_water'] = bes_mat.is_water
            mat['bes_is_glass'] = bes_mat.is_glass

            # Apply material colors to Principled BSDF
            principled.inputs['Base Color'].default_value = (*bes_mat.mat_diffuse, 1.0)

            # Specular settings
            if 'Specular IOR Level' in principled.inputs:
                principled.inputs['Specular IOR Level'].default_value = bes_mat.mat_spec_level / 100.0
            elif 'Specular' in principled.inputs:
                principled.inputs['Specular'].default_value = bes_mat.mat_spec_level / 100.0

            principled.inputs['Roughness'].default_value = 1.0 - (bes_mat.mat_glossiness / 100.0)

            # Self-illumination as emission
            if any(v > 0 for v in bes_mat.mat_self_illum):
                if 'Emission Color' in principled.inputs:
                    principled.inputs['Emission Color'].default_value = (*bes_mat.mat_self_illum, 1.0)
                    principled.inputs['Emission Strength'].default_value = 1.0

            # Handle transparency
            if bes_mat.is_transparent or bes_mat.mat_opacity < 100:
                needs_alpha = True
                if _LEGACY_EEVEE:
                    mat.blend_method = 'BLEND'
                principled.inputs['Alpha'].default_value = bes_mat.mat_opacity / 100.0

            # Handle two-sided
            if bes_mat.two_sided:
                mat.use_backface_culling = False

            # Load texture layers
            if bes_mat.layers:
                from ..core.bes_types import BESTexture

                for layer_idx, layer in enumerate(bes_mat.layers):
                    if not layer.filename:
                        continue

                    tex = BESTexture(
                        filename=layer.filename,
                        u_tile=layer.tile_u,
                        v_tile=layer.tile_v,
                    )

                    if layer_idx == 0:
                        # First layer = base diffuse
                        self._add_texture_node(mat, tex, principled, 'Base Color', needs_alpha)
                    elif layer_idx == 1:
                        # Second layer = multitexture (multiply blend)
                        self._add_overlay_texture(mat, tex, principled, f'layer_{layer_idx}', 'MULTIPLY')
                    elif layer_idx == 2:
                        # Third layer = overlay
                        self._add_overlay_texture(mat, tex, principled, f'layer_{layer_idx}', 'OVERLAY')
                    else:
                        # Additional layers = mix
                        self._add_overlay_texture(mat, tex, principled, f'layer_{layer_idx}', 'MIX')

        elif isinstance(bes_mat, BESStandardMaterial):
            mat['bes_map_flags'] = bes_mat.map_flags
            mat['bes_material_id'] = bes_mat.material_id
            # Store unknown_field as bytes converted to list (Blender can't store raw bytes)
            if bes_mat.unknown_field:
                mat['bes_unknown_field'] = list(bes_mat.unknown_field)

            # Store all texture information for roundtrip export
            for slot_name, tex in bes_mat.textures.items():
                mat[f'bes_tex_{slot_name}_filename'] = tex.filename
                mat[f'bes_tex_{slot_name}_flags'] = tex.flags
                mat[f'bes_tex_{slot_name}_u_tile'] = tex.u_tile
                mat[f'bes_tex_{slot_name}_v_tile'] = tex.v_tile
                mat[f'bes_tex_{slot_name}_u_mirror'] = tex.u_mirror
                mat[f'bes_tex_{slot_name}_v_mirror'] = tex.v_mirror

            # Load diffuse texture - Standard materials can also have alpha
            if 'diffuse' in bes_mat.textures:
                self._add_texture_node(mat, bes_mat.textures['diffuse'], principled, 'Base Color', check_alpha=True)

            # Load opacity texture if present
            if 'opacity' in bes_mat.textures:
                # For opacity, we need to connect to alpha
                self._add_opacity_texture(mat, bes_mat.textures['opacity'], principled)

        return mat

    def _add_texture_node(self, mat, bes_tex, principled, input_name: str,
                          needs_alpha: bool = False, check_alpha: bool = False):
        """Add texture node to material.

        Args:
            mat: Blender material
            bes_tex: BES texture
            principled: Principled BSDF node
            input_name: Name of input to connect to
            needs_alpha: Material definitely needs alpha blending
            check_alpha: Check if image has alpha channel
        """
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links

        # Try to find texture file
        tex_path = self._find_texture(bes_tex.filename)

        if tex_path:
            try:
                image = self._load_image(tex_path)

                tex_node = nodes.new('ShaderNodeTexImage')
                tex_node.image = image
                tex_node.location = (-300, 0)

                links.new(tex_node.outputs['Color'], principled.inputs[input_name])

                # Check if image has alpha channel
                has_alpha = False
                if check_alpha and image.channels == 4:
                    has_alpha = True

                # Set up alpha blending if needed
                if needs_alpha or has_alpha:
                    if _LEGACY_EEVEE:
                        mat.blend_method = 'BLEND'
                        mat.shadow_method = 'CLIP'
                        mat.show_transparent_back = True

                    # Connect alpha
                    links.new(tex_node.outputs['Alpha'], principled.inputs['Alpha'])

            except Exception as e:
                print(f"Failed to load texture {tex_path}: {e}")

    def _add_overlay_texture(self, mat, bes_tex, principled, layer_name: str, blend_type: str = 'OVERLAY'):
        """Add overlay texture using MixRGB node to blend with base color.

        Args:
            mat: Blender material
            bes_tex: BES texture
            principled: Principled BSDF node
            layer_name: Name for the texture node
            blend_type: Blend mode (OVERLAY, MULTIPLY, MIX, etc.)
        """
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links

        # Try to find texture file
        tex_path = self._find_texture(bes_tex.filename)

        if not tex_path:
            return

        try:
            image = self._load_image(tex_path)

            # Create texture node
            tex_node = nodes.new('ShaderNodeTexImage')
            tex_node.image = image
            tex_node.name = layer_name
            tex_node.label = layer_name

            # Position texture node (stack vertically)
            existing_tex_nodes = [n for n in nodes if n.type == 'TEX_IMAGE']
            tex_node.location = (-500, -200 * len(existing_tex_nodes))

            # Find what's currently connected to Base Color
            base_color_input = principled.inputs['Base Color']

            # Create MixRGB node
            mix_node = nodes.new('ShaderNodeMixRGB')
            mix_node.blend_type = blend_type
            mix_node.inputs['Fac'].default_value = 1.0
            mix_node.name = f'Mix_{layer_name}'
            mix_node.label = f'{blend_type} {layer_name}'
            mix_node.location = (-200, -200 * (len(existing_tex_nodes) - 1))

            # If something is connected to Base Color, use it as Color1
            if base_color_input.links:
                # Get the existing connection
                existing_link = base_color_input.links[0]
                from_socket = existing_link.from_socket

                # Remove existing link
                links.remove(existing_link)

                # Connect: existing -> Mix Color1, new texture -> Mix Color2, Mix -> Base Color
                links.new(from_socket, mix_node.inputs['Color1'])
                links.new(tex_node.outputs['Color'], mix_node.inputs['Color2'])
                links.new(mix_node.outputs['Color'], base_color_input)
            else:
                # No existing connection, just connect overlay directly
                # (shouldn't happen normally, but handle it)
                links.new(tex_node.outputs['Color'], base_color_input)

        except Exception as e:
            print(f"Failed to load overlay texture {tex_path}: {e}")

    def _add_opacity_texture(self, mat, bes_tex, principled):
        """Add opacity texture to material.

        Args:
            mat: Blender material
            bes_tex: BES texture
            principled: Principled BSDF node
        """
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links

        tex_path = self._find_texture(bes_tex.filename)

        if tex_path:
            try:
                image = self._load_image(tex_path)

                tex_node = nodes.new('ShaderNodeTexImage')
                tex_node.image = image
                tex_node.name = 'Opacity'
                tex_node.label = 'Opacity'
                tex_node.location = (-300, -200)

                # Set up alpha blending
                if _LEGACY_EEVEE:
                    mat.blend_method = 'BLEND'
                    mat.shadow_method = 'CLIP'
                    mat.show_transparent_back = True

                # Connect alpha output to principled alpha input
                links.new(tex_node.outputs['Color'], principled.inputs['Alpha'])

            except Exception as e:
                if not tex_path.lower().endswith('.dds'):
                    print(f"Failed to load opacity texture {tex_path}: {e}")

    @staticmethod
    def _load_image(tex_path: str) -> bpy.types.Image:
        """Load a texture file and neutralise Blender's DDS enum warnings.

        Blender 4.x can decode DDS via OIIO but stores an internal file_format
        ID (29) that isn't exposed in the Python enum, so every UI property
        refresh spams `bpy.rna WARNING current value '29' matches no enum`.
        Overriding file_format to 'PNG' after load keeps the pixel data intact
        (image is already decoded in-memory) and silences the warnings.
        """
        image = bpy.data.images.load(tex_path)
        if tex_path.lower().endswith('.dds'):
            try:
                image.file_format = 'PNG'
            except (TypeError, AttributeError, RuntimeError):
                pass
        return image

    def _find_texture(self, filename: str) -> Optional[str]:
        """Find texture file with intelligent path resolution.

        Search priority (controlled by options):
        1. Same folder as model
        2. Subfolders of model's folder (recursive) - if search_subfolders
        3. Game structure (G folder) if in LEVELS or G folder - if search_game_folders

        Args:
            filename: Texture filename from BES

        Returns:
            Full path to texture file, or None if not found
        """
        # Check if texture search is disabled
        if not self._search_textures:
            return None

        base_name = os.path.splitext(filename)[0]
        # DDS first — Vietcong ships game assets as DXT-compressed DDS and Blender
        # 4.x loads them natively via OIIO (DXT1/3/5 supported). Falls through to
        # TGA/BMP/PNG/JPG if a user has converted assets or DDS load fails.
        extensions = ['.dds', '.DDS',
                      '.tga', '.TGA', '.bmp', '.BMP', '.png', '.PNG', '.jpg', '.JPG']

        model_dir = os.path.dirname(self.bes_file.filepath)

        # Phase 1: Same folder as model (always enabled if search_textures is True)
        result = self._search_in_directory(model_dir, base_name, extensions)
        if result:
            return result

        # Phase 2: Subfolders of model's folder (if enabled)
        if self._search_subfolders:
            result = self._search_recursive(model_dir, base_name, extensions)
            if result:
                return result

        # Phase 3: Game structure search (if enabled)
        if self._search_game_folders:
            g_folder = self._get_g_folder_path()
            if g_folder:
                # Search G folder excluding _FOR_ALL
                result = self._search_recursive(g_folder, base_name, extensions,
                                                exclude_dirs=['_FOR_ALL'])
                if result:
                    return result

                # Finally search G/TEXTURES/_FOR_ALL
                for_all = os.path.join(g_folder, 'TEXTURES', '_FOR_ALL')
                if os.path.isdir(for_all):
                    result = self._search_recursive(for_all, base_name, extensions)
                    if result:
                        return result

        return None

    def _search_in_directory(self, dir_path: str, base_name: str,
                             extensions: List[str]) -> Optional[str]:
        """Search for texture in a single directory.

        Args:
            dir_path: Directory to search in
            base_name: Texture base name (without extension)
            extensions: List of extensions to try

        Returns:
            Full path if found, None otherwise
        """
        if not os.path.isdir(dir_path):
            return None

        try:
            # Get list of files in directory (case-insensitive matching)
            files_lower = {}
            for entry in os.scandir(dir_path):
                if entry.is_file():
                    files_lower[entry.name.lower()] = entry.path

            # Try each extension
            for ext in extensions:
                test_name = (base_name + ext).lower()
                if test_name in files_lower:
                    return files_lower[test_name]

        except OSError:
            pass

        return None

    def _search_recursive(self, root_dir: str, base_name: str,
                          extensions: List[str],
                          exclude_dirs: List[str] = None) -> Optional[str]:
        """Search for texture recursively in directory tree.

        Args:
            root_dir: Root directory to start search
            base_name: Texture base name (without extension)
            extensions: List of extensions to try
            exclude_dirs: Directory names to skip (case-insensitive)

        Returns:
            Full path if found, None otherwise
        """
        if not os.path.isdir(root_dir):
            return None

        exclude_dirs = exclude_dirs or []
        exclude_lower = [d.lower() for d in exclude_dirs]

        try:
            for root, dirs, files in os.walk(root_dir):
                # Filter out excluded directories
                dirs[:] = [d for d in dirs if d.lower() not in exclude_lower]

                # Build case-insensitive file lookup
                files_lower = {f.lower(): f for f in files}

                # Try each extension
                for ext in extensions:
                    test_name = (base_name + ext).lower()
                    if test_name in files_lower:
                        return os.path.join(root, files_lower[test_name])

        except OSError:
            pass

        return None

    def _get_g_folder_path(self) -> Optional[str]:
        """Get G folder path based on model location.

        Detects if model is in LEVELS or G folder structure and returns
        the appropriate G folder path.

        Returns:
            Path to G folder, or None if not in game structure
        """
        if not self.bes_file.filepath:
            return None

        # Normalize path separators
        model_path = self.bes_file.filepath.replace('\\', '/')
        model_path_upper = model_path.upper()

        # Check if in LEVELS folder
        if '/LEVELS/' in model_path_upper:
            # Find position of LEVELS in path
            idx = model_path_upper.find('/LEVELS/')
            game_root = model_path[:idx]
            g_folder = os.path.join(game_root, 'G')
            if os.path.isdir(g_folder):
                return g_folder

        # Check if in G folder
        if '/G/' in model_path_upper:
            # Find position of G in path (get the root G folder)
            idx = model_path_upper.find('/G/')
            g_folder = model_path[:idx + 2]  # Include /G
            if os.path.isdir(g_folder):
                return g_folder

        return None

    def _import_node(self, bes_node: BESNode, parent_obj) -> Optional[bpy.types.Object]:
        """Import a BES node as Blender object.

        Args:
            bes_node: BES node to import
            parent_obj: Parent Blender object (or None)

        Returns:
            Created Blender object
        """
        # Get object type from prefix
        obj_type, clean_name, prefix = get_object_type(bes_node.name)

        # Check if this is a collision object
        is_collision = obj_type in ('player', 'bullets', 'sphere')

        # Skip collision objects if not importing them
        if is_collision and not self._import_collision:
            # Still import children
            for child_node in bes_node.children:
                self._import_node(child_node, parent_obj)
            return None

        obj = None

        if bes_node.meshes:
            # Create mesh object
            obj = self._create_mesh_object(bes_node)
        else:
            # Create empty for hierarchy node
            obj = bpy.data.objects.new(bes_node.get_visible_name(), None)
            self.context.collection.objects.link(obj)

        if obj:
            # Set parent FIRST
            if parent_obj:
                obj.parent = parent_obj

            # Apply transform (BES stores LOCAL coordinates relative to parent)
            # Use safe version to protect against zero scale (v0005 skeletal models)
            if bes_node.transform:
                self._apply_transform_safe(obj, bes_node.transform)

            # Store BES properties
            if bes_node.properties:
                props = bes_node.properties.properties
                for key, value in props.items():
                    obj[f'bes_{key}'] = value

                # Handle LOD objects based on User Defined Properties
                # Two property conventions exist in BES files:
                # - "Islod" = Boolean flag (1 = this IS an LOD object)
                # - "Lod" = Distance threshold (>0 = LOD distance, -1 = base object)

                # Check for Islod property (case-insensitive)
                # Islod=1 means this IS an LOD variant
                islod_value = props.get('Islod') or props.get('islod') or props.get('IsLod')
                if islod_value and islod_value != 0:
                    obj['bes_is_lod'] = True
                    obj.hide_viewport = True
                    obj.hide_render = True

                # Get LOD distance from lod_distances list (NOT properties dict!)
                # BES files can have multiple Lod= lines like "Lod=20\nLod=-1"
                # properties dict only keeps LAST value (-1), lod_distances keeps ALL [20, -1]
                if bes_node.properties.lod_distances:
                    for lod_dist in bes_node.properties.lod_distances:
                        if lod_dist > 0:
                            obj['bes_lod_distance'] = lod_dist
                            break  # Use first positive value

                # Store raw User Defined Properties text (like 3ds Max plugin)
                # Always store if properties exist (even if empty) for roundtrip
                obj['bes_user_properties'] = bes_node.properties.raw_text or ''

                # Auto-sync properties to UI PropertyGroup
                if bes_node.properties.raw_text:
                    try:
                        props = parse_user_properties(bes_node.properties.raw_text)
                        apply_properties_to_object(obj, props)
                    except Exception:
                        pass  # Silently ignore parse errors during import

            # Store object type info
            obj['bes_object_type'] = obj_type
            obj['bes_original_prefix'] = prefix
            obj['bes_source_file'] = os.path.splitext(os.path.basename(self.bes_file.filepath or ''))[0]

            # Store import order for roundtrip export
            obj['bes_import_order'] = self._object_order
            self._object_order += 1

            # Handle collision objects (^K, ^SF, ^SK)
            if is_collision:
                obj['bes_is_collision'] = True
                obj['bes_collision_type'] = obj_type  # 'player', 'bullets', 'sphere'
                obj['bes_collision_name'] = clean_name

                # Hide collision objects in viewport if option is enabled
                if self._hide_collision:
                    obj.hide_viewport = True
                    obj.hide_render = True

                # Set display type to wireframe for collision visualization
                obj.display_type = 'WIRE'

            # Handle effect spheres (@)
            elif obj_type == 'effect':
                obj['bes_is_effect_sphere'] = True
                effect_data = parse_effect_sphere(bes_node.name)
                if effect_data:
                    obj['bes_effect_material'] = effect_data.get('material', '')
                    obj['bes_effect_slowdown'] = effect_data.get('slowdown', 0)

                # Effect spheres should be visible but with special display
                obj.display_type = 'BOUNDS'
                obj.display_bounds_type = 'SPHERE'

            # Handle auxiliary objects (!)
            elif obj_type == 'auxiliary':
                obj['bes_is_auxiliary'] = True
                obj.hide_viewport = True
                obj.hide_render = True

            # Handle LOD objects (> prefix)
            elif obj_type == 'lod_hidden':
                obj['bes_is_lod'] = True
                # Count > prefixes to determine LOD level
                lod_level = 0
                for char in bes_node.name:
                    if char == '>':
                        lod_level += 1
                    else:
                        break
                obj['bes_lod_level'] = lod_level
                obj.hide_viewport = True
                obj.hide_render = True

            # Set hidden state (for objects marked as hidden in BES)
            elif bes_node.is_hidden:
                obj.hide_viewport = True
                obj.hide_render = True

            # Store collision chunk data for roundtrip export
            if bes_node.collision:
                collision = bes_node.collision
                collision_data = {
                    'collision_type': collision.collision_type,
                    'center': list(collision.center),
                    'raw_vertex_data': base64.b64encode(collision.raw_vertex_data).decode('ascii') if collision.raw_vertex_data else '',
                    'raw_face_data': base64.b64encode(collision.raw_face_data).decode('ascii') if collision.raw_face_data else '',
                    'raw_bone_data': base64.b64encode(collision.raw_bone_data).decode('ascii') if collision.raw_bone_data else '',
                    'raw_trailing': base64.b64encode(collision.raw_trailing).decode('ascii') if collision.raw_trailing else '',
                }
                obj['bes_collision_chunk'] = json.dumps(collision_data)

        # Import children
        for child_node in bes_node.children:
            self._import_node(child_node, obj)

        return obj

    def _create_mesh_object(self, bes_node: BESNode) -> bpy.types.Object:
        """Create Blender mesh object from BES node.

        Args:
            bes_node: BES node with mesh data

        Returns:
            Created Blender mesh object
        """
        # Create mesh data
        mesh = bpy.data.meshes.new(bes_node.get_visible_name())

        # Combine all meshes in node
        all_verts = []
        all_faces = []
        all_uvs = []
        face_materials = []
        vert_offset = 0
        has_original_uvs = False  # Track if any mesh actually has UV data

        for bes_mesh in bes_node.meshes:
            # Add vertices - use raw coordinates (no conversion needed)
            # The old Blender plugin also used raw coords without conversion
            for vert in bes_mesh.vertices:
                all_verts.append(vert.position)

            # Add faces with offset
            for face in bes_mesh.faces:
                all_faces.append((
                    face.a + vert_offset,
                    face.b + vert_offset,
                    face.c + vert_offset,
                ))
                face_materials.append(bes_mesh.material_index)

            # Store UV data - handle both BESVertex (.uvs) and BESBoneVertex (.uv)
            if bes_mesh.vertices:
                for vert in bes_mesh.vertices:
                    if isinstance(vert, BESBoneVertex):
                        # BESBoneVertex has single .uv tuple
                        all_uvs.append(bes_to_blender_uv(vert.uv))
                        has_original_uvs = True
                    elif hasattr(vert, 'uvs') and vert.uvs:
                        # BESVertex has .uvs list
                        all_uvs.append(bes_to_blender_uv(vert.uvs[0]))
                        has_original_uvs = True
                    else:
                        all_uvs.append((0.0, 0.0))

            vert_offset += len(bes_mesh.vertices)

        # Build mesh
        mesh.from_pydata(all_verts, [], all_faces)

        # Create UV layer only if original mesh had UV data
        if has_original_uvs and all_uvs:
            uv_layer = mesh.uv_layers.new(name='UVMap')
            for poly in mesh.polygons:
                for loop_idx in poly.loop_indices:
                    vert_idx = mesh.loops[loop_idx].vertex_index
                    if vert_idx < len(all_uvs):
                        uv_layer.data[loop_idx].uv = all_uvs[vert_idx]

        # Assign materials
        unique_mat_indices = list(set(face_materials))
        for mat_idx in unique_mat_indices:
            if mat_idx in self._materials:
                mesh.materials.append(self._materials[mat_idx])

        # Set material indices for faces
        if len(unique_mat_indices) > 1:
            for poly_idx, mat_idx in enumerate(face_materials):
                if mat_idx in unique_mat_indices:
                    mesh.polygons[poly_idx].material_index = unique_mat_indices.index(mat_idx)

        mesh.update()
        mesh.validate()

        # Create object
        obj = bpy.data.objects.new(bes_node.get_visible_name(), mesh)
        self.context.collection.objects.link(obj)

        return obj

    def _apply_transform(self, obj, transform):
        """Apply BES transform to Blender object.

        Args:
            obj: Blender object
            transform: BES transform data

        Note: The old Blender plugin applied transforms directly without
        coordinate system conversion, and it worked. We do the same here.
        """
        from ..core.bes_types import BESTransform

        if not isinstance(transform, BESTransform):
            return

        # Apply translation directly (no conversion)
        obj.location = transform.translation

        # Apply rotation directly (BES uses radians, XYZ order)
        obj.rotation_euler = Euler(transform.rotation, 'XYZ')

        # Apply scale directly
        obj.scale = transform.scale

        # Store original BES matrix for roundtrip export
        if transform.matrix:
            obj['bes_original_matrix'] = json.dumps(transform.matrix)

    def _apply_transform_safe(self, obj, transform):
        """Apply BES transform with protection against zero scale.

        Args:
            obj: Blender object
            transform: BES transform data
        """
        from ..core.bes_types import BESTransform

        if not isinstance(transform, BESTransform):
            return

        # Apply translation
        obj.location = transform.translation

        # Apply rotation (BES uses radians, XYZ order)
        obj.rotation_euler = Euler(transform.rotation, 'XYZ')

        # Apply scale with zero-protection
        # v0005 skeletal models have placeholder transforms with zero scale
        scale = transform.scale
        if scale[0] == 0 and scale[1] == 0 and scale[2] == 0:
            # All zeros - use identity scale (common in v0005 skeletal models)
            scale = (1.0, 1.0, 1.0)
        elif scale[0] == 0 or scale[1] == 0 or scale[2] == 0:
            # Some zeros - replace only zero components
            scale = (
                scale[0] if scale[0] != 0 else 1.0,
                scale[1] if scale[1] != 0 else 1.0,
                scale[2] if scale[2] != 0 else 1.0,
            )
        obj.scale = scale

    def _import_skeleton(self, skeleton: BESSkeleton):
        """Import skeletal data with proper bone hierarchy.

        For v0006+ (ISKE): Creates Blender armature with parent-child hierarchy.
        For v0005 (SKELETON_MARKER): Uses flat structure with bone parts.

        Args:
            skeleton: BES skeleton data
        """
        from ..core.bone_hierarchy import get_bone_parent, is_known_bone

        # PRIORITY 1: Use bone_parts if available
        # (populated from ISKE OBJECT children or v0005 SKELETON_MARKER)
        if skeleton.bone_parts:
            self._import_skeleton_flat(skeleton)
            return

        # PRIORITY 2: Fall back to ISKE scene tree traversal
        # (for v0006+ models where bone_parts wasn't populated)
        iske_bone_names = self._collect_iske_bone_names()
        iske_bone_transforms = self._collect_iske_bone_transforms()

        if iske_bone_names:
            # v0006+ with ISKE - create armature with hierarchy
            armature = bpy.data.armatures.new(skeleton.name)
            arm_obj = bpy.data.objects.new(skeleton.name, armature)
            self.context.collection.objects.link(arm_obj)
            self.context.view_layer.objects.active = arm_obj

            # Store original skeleton name for export (Blender may rename with .001 suffix)
            arm_obj['bes_skeleton_name'] = skeleton.name

            bpy.ops.object.mode_set(mode='EDIT')

            # Create bones with proper hierarchy
            created_bones = {}

            # First pass: create all bones
            for name in iske_bone_names:
                edit_bone = armature.edit_bones.new(name)

                # Set bone position from transform if available
                if name in iske_bone_transforms:
                    transform = iske_bone_transforms[name]
                    edit_bone.head = transform.translation
                    # Tail points up by default (will be adjusted by hierarchy)
                    edit_bone.tail = (
                        transform.translation[0],
                        transform.translation[1],
                        transform.translation[2] + 0.1
                    )
                else:
                    edit_bone.head = (0, 0, 0)
                    edit_bone.tail = (0, 0.1, 0)

                created_bones[name] = edit_bone

            # Second pass: set parent relationships
            for name in iske_bone_names:
                parent_name = get_bone_parent(name)
                if parent_name and parent_name in created_bones:
                    created_bones[name].parent = created_bones[parent_name]
                    # Connect to parent if same position
                    created_bones[name].use_connect = False

            bpy.ops.object.mode_set(mode='OBJECT')

            # Import ISKE meshes parented to armature
            self._import_iske_meshes(arm_obj)

        else:
            # v0005 fallback - flat structure with bone parts
            self._import_skeleton_flat(skeleton)

    def _import_skeleton_flat(self, skeleton: BESSkeleton):
        """Import skeletal bone parts with armature.

        Creates armature with bone joint positions parsed from BES binary data.
        The BES file embeds bone transforms as name + 12 floats at known offsets.
        Format per bone: name(null-term) + [0.0, X, Z, Y, 0,0,0,0, 0,0, 1.0, 0.0]
        where X,Z,Y are local offsets relative to parent in centimetres (Y-up).

        Args:
            skeleton: BES skeleton data
        """
        import struct
        from mathutils import Vector
        from ..core.bone_hierarchy import (
            BES_BONE_INDEX_TO_NAME, ISKE_BONE_PARENTS,
        )

        # Create armature
        armature = bpy.data.armatures.new(skeleton.name)
        arm_obj = bpy.data.objects.new(skeleton.name, armature)
        self.context.collection.objects.link(arm_obj)
        self.context.view_layer.objects.active = arm_obj
        arm_obj['bes_skeleton_name'] = skeleton.name

        # Parse bone transforms from BES binary data.
        # Search for engine bone names followed by 12 floats.
        ENGINE_BONES = [
            'Hips', 'LeftHip', 'LeftKnee', 'LeftAnkle', 'LFoot',
            'RightHip', 'RightKnee', 'RightAnkle', 'RFoot',
            'Chest', 'LeftCollar', 'LeftShoulder', 'LeftElbow', 'LeftWrist',
            'RightCollar', 'RightShoulder', 'RightElbow', 'RightWrist',
            'Neck', 'Head',
        ]

        # Engine hierarchy (no Chest2 in engine — arms/neck attach to Chest)
        ENGINE_PARENTS = {
            'Hips': None, 'LeftHip': 'Hips', 'LeftKnee': 'LeftHip',
            'LeftAnkle': 'LeftKnee', 'LFoot': 'LeftAnkle',
            'RightHip': 'Hips', 'RightKnee': 'RightHip',
            'RightAnkle': 'RightKnee', 'RFoot': 'RightAnkle',
            'Chest': 'Hips',
            'LeftCollar': 'Chest', 'LeftShoulder': 'LeftCollar',
            'LeftElbow': 'LeftShoulder', 'LeftWrist': 'LeftElbow',
            'RightCollar': 'Chest', 'RightShoulder': 'RightCollar',
            'RightElbow': 'RightShoulder', 'RightWrist': 'RightElbow',
            'Neck': 'Chest', 'Head': 'Neck',
        }

        # Remove mesh duplicates created by _import_node. For v0005 skeletal
        # models, _import_node creates tree-based copies of each bone_part
        # mesh (no vertex groups), then bone_parts recreate them with XYZB
        # weights — Blender then renames to "name.001" because the original
        # still exists. That pollutes the scene and confuses debugging
        # (weights appear only on .001, picking the non-suffixed mesh shows
        # an undeformed, weightless copy).
        bone_part_names = {bp.name for bp in skeleton.bone_parts}
        _removed = []
        for obj in list(self.context.scene.objects):
            if obj.type == 'MESH' and obj.name in bone_part_names:
                _removed.append(obj.name)
                mesh_data = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                if mesh_data and mesh_data.users == 0:
                    bpy.data.meshes.remove(mesh_data)
        if _removed:
            print(f"[BES] Removed {len(_removed)} mesh duplicates before bone_part import: {_removed[:5]}{'...' if len(_removed) > 5 else ''}")

        # Read raw BES file to find bone transforms
        print(f"[BES] _import_skeleton_flat called for '{skeleton.name}' from '{self.bes_file.filepath}'")
        bone_local_yup_cm = {}  # bone_name -> (X, Y_up, Z_fwd) in cm
        raw = None  # keep accessible outside the try block for tip-bone parsing below
        try:
            with open(self.bes_file.filepath, 'rb') as f:
                raw = f.read()

            for bone_name in ENGINE_BONES:
                pattern = bone_name.encode('ascii') + b'\x00'
                pos = raw.find(pattern)
                while pos >= 0:
                    after = pos + len(pattern)
                    if after + 48 <= len(raw):
                        floats = struct.unpack_from('<12f', raw, after)
                        # Validate: pattern is [0.0, ?, ?, ?, 0,0,0,0, 0,0, 1.0, 0.0]
                        if (abs(floats[0]) < 0.001 and
                            abs(floats[10] - 1.0) < 0.01 and
                            abs(floats[11]) < 0.01 and
                            all(abs(floats[i]) < 0.001 for i in (4, 5, 6, 7, 8, 9))):
                            # Format: [0.0, X, Z_fwd, Y_up, zeros..., 1.0, 0.0]
                            x_right = floats[1]
                            z_fwd = floats[2]
                            y_up = floats[3]
                            bone_local_yup_cm[bone_name] = (x_right, y_up, z_fwd)
                            break
                    pos = raw.find(pattern, pos + 1)
        except Exception as e:
            print(f"Warning: Could not parse bone transforms from BES: {e}")

        # Accumulate world positions in Y-up cm
        bone_world_yup_cm = {}

        def get_world(name):
            if name in bone_world_yup_cm:
                return bone_world_yup_cm[name]
            local = bone_local_yup_cm.get(name, (0, 0, 0))
            parent = ENGINE_PARENTS.get(name)
            if parent:
                pw = get_world(parent)
                bone_world_yup_cm[name] = (
                    pw[0] + local[0],
                    pw[1] + local[1],
                    pw[2] + local[2],
                )
            else:
                bone_world_yup_cm[name] = local
            return bone_world_yup_cm[name]

        for name in ENGINE_BONES:
            get_world(name)

        # Convert BES raw units to Blender meters via engine scale (1/103.45).
        BES_SCALE = 1.0 / 103.45
        # Engine is Z-up RH (verified via game.dll gravity + logs.dll FK trace).
        bone_blender_pos = {}
        for name, (x, y_up, z_fwd) in bone_world_yup_cm.items():
            bone_blender_pos[name] = Vector((x * BES_SCALE, z_fwd * BES_SCALE, y_up * BES_SCALE))

        # Derived bones (End_Site tip bones — engine identifies by index, no
        # dedicated rotation track). Chest2 REMOVED — engine has no such bone.
        #
        # PHASE 1 FIX (2026-04-17): parse REAL tip positions from BES
        # SKELETON_NODE chunks instead of hardcoded offsets. The hardcoded
        # values were approximations (e.g. HeadTop at +10cm when real is
        # +17.5cm), which caused visible gaps between 0A_head mesh and body
        # during animations — empirically verified via SKELETON_NODE descriptor
        # analysis showing head mesh verts are engine-weighted to HeadTop
        # (End_Site under Head), not Head.
        END_SITE_TO_CANONICAL = {
            'LFoot': 'LToeNub',
            'RFoot': 'RToeNub',
            'LeftWrist': 'LeftFingers',
            'RightWrist': 'RightFingers',
            'Head': 'HeadTop',
        }
        parsed_bone_positions = {}  # canonical_name -> Vector (world position)
        try:
            if raw is None:
                raise RuntimeError("raw BES data not loaded")
            from ..core.skeleton_node_parser import parse_skeleton_from_raw
            payload_bytes = self._extract_skeleton_payload(raw)
            if payload_bytes is not None:
                _, file_bones = parse_skeleton_from_raw(payload_bytes)
                # Walk in DFS order tracking parent canonical names to
                # disambiguate the 5 End_Site entries by their parent, and
                # capture non-standard bones (e.g. Weapon) that byte-search
                # doesn't find.
                canonical_at_depth = []
                for fb in file_bones:
                    canonical_at_depth = canonical_at_depth[:fb.depth]
                    parent_cname = canonical_at_depth[-1] if canonical_at_depth else None
                    if fb.name == 'End_Site':
                        cname = END_SITE_TO_CANONICAL.get(parent_cname)
                    else:
                        cname = fb.name
                    if cname is not None:
                        m = fb.m_rest
                        parsed_bone_positions[cname] = Vector((m[3][0], m[3][1], m[3][2]))
                        canonical_at_depth.append(cname)
                    else:
                        canonical_at_depth.append(fb.name)
        except Exception as e:
            print(f"[BES] WARN: SKELETON_NODE parse failed, tip positions will use hardcoded offsets: {e}")

        # Apply parsed positions for TIP bones (overrides hardcoded offsets).
        HARDCODED_TIPS = [
            ('LToeNub', 'LFoot', Vector((0, -0.05, 0))),
            ('RToeNub', 'RFoot', Vector((0, -0.05, 0))),
            ('LeftFingers', 'LeftWrist', Vector((0.08, 0, 0))),
            ('RightFingers', 'RightWrist', Vector((-0.08, 0, 0))),
            ('HeadTop', 'Head', Vector((0, 0, 0.1))),
        ]
        for child, parent, offset in HARDCODED_TIPS:
            if child in parsed_bone_positions:
                bone_blender_pos[child] = parsed_bone_positions[child]
                print(f"[BES]   {child}: parsed position {tuple(round(v, 4) for v in parsed_bone_positions[child])}")
            elif parent in bone_blender_pos:
                bone_blender_pos[child] = bone_blender_pos[parent] + offset
                print(f"[BES]   {child}: HARDCODED fallback at {tuple(round(v, 4) for v in bone_blender_pos[child])}")

        # Apply parsed Weapon position (byte-search doesn't include Weapon in
        # ENGINE_BONES list, so without this it defaults to origin).
        if 'Weapon' in parsed_bone_positions:
            bone_blender_pos['Weapon'] = parsed_bone_positions['Weapon']
            print(f"[BES]   Weapon: parsed position {tuple(round(v, 4) for v in parsed_bone_positions['Weapon'])}")

        # Enter edit mode to create bones
        bpy.ops.object.mode_set(mode='EDIT')
        created_bones = {}

        for bes_idx in sorted(BES_BONE_INDEX_TO_NAME.keys()):
            bone_name = BES_BONE_INDEX_TO_NAME[bes_idx]
            head = bone_blender_pos.get(bone_name, Vector((0, 0, 0)))

            edit_bone = armature.edit_bones.new(bone_name)
            edit_bone.head = head
            edit_bone.tail = Vector((head.x, head.y, head.z + 0.05))
            created_bones[bone_name] = edit_bone

        # Set parent relationships
        for bone_name, edit_bone in created_bones.items():
            parent_name = ISKE_BONE_PARENTS.get(bone_name)
            if parent_name and parent_name in created_bones:
                edit_bone.parent = created_bones[parent_name]
                edit_bone.use_connect = False

        # Bone tails all point +Y world with fixed length to force IDENTITY rest
        # rotation for every bone. Verified via IDA disassembly (logs.dll) + BES
        # SKELETON_NODE chunk probe: engine stores rest matrices with identity
        # rotation — only translation differs per bone. If we let tails point
        # toward child joints (the usual Blender convention), each bone's
        # matrix_local gains a head→tail rotation relative to its parent, and
        # applying the file-authored local quaternion on top produces a
        # different visible rotation per bone — visible as the "rigid board
        # rocking" in breathing animations. Identity rest makes the file quat's
        # local interpretation match what the engine expects.
        # See HANDOFF §2, §11, §13.
        # ALL bone tails +Y world with fixed length → IDENTITY rest rotation.
        # No per-bone tail targets (ankle→foot etc.) — those create non-identity
        # rest rotations that cause deformed feet during animation playback.
        # See HANDOFF §2, §11, §13.
        TAIL_LENGTH = 0.05
        for bone_name, edit_bone in created_bones.items():
            edit_bone.tail = edit_bone.head + Vector((0.0, TAIL_LENGTH, 0.0))

        print(f"[BES] Created {len(created_bones)} bones:")
        for bn, eb in created_bones.items():
            print(f"[BES]   {bn}: head=({eb.head.x:.4f},{eb.head.y:.4f},{eb.head.z:.4f}) tail=({eb.tail.x:.4f},{eb.tail.y:.4f},{eb.tail.z:.4f})")

        bpy.ops.object.mode_set(mode='OBJECT')

        # Import each bone part as a mesh, parented to armature
        for bone_part in skeleton.bone_parts:
            obj = self._import_bone_part(bone_part, arm_obj)
            if obj:
                # Parent to armature
                obj.parent = arm_obj
                obj.matrix_parent_inverse.identity()

                # Ensure valid scale after parenting
                # v0005 bone parts have zero-scale transforms (placeholder data)
                # Vertices are already in world space, so identity transform is correct
                if obj.scale[0] == 0 and obj.scale[1] == 0 and obj.scale[2] == 0:
                    obj.scale = (1.0, 1.0, 1.0)

                # Add Armature modifier
                mod = obj.modifiers.new(name="Armature", type='ARMATURE')
                mod.object = arm_obj

                # Vertex groups are already created per bone index
                # in _create_bone_mesh_object with proper weights.
                # No additional body-part-level assignment needed.

        # Post-import cleanup — replicate what Create Biped Armature did:

        # Remove old body-part bones (bodyback, bodyfront, head, leftarm, etc.)
        # These come from ISKE nodes and have vertex groups that conflict with
        # the canonical bone names (e.g. lowercase "head" vs "Head").
        old_bp_names = ['bodyback', 'bodyfront', 'head', 'leftarm', 'rightarm',
                        'leftleg', 'rightleg']
        bpy.ops.object.mode_set(mode='EDIT')
        for bp in old_bp_names:
            if bp in armature.edit_bones:
                armature.edit_bones.remove(armature.edit_bones[bp])
        bpy.ops.object.mode_set(mode='OBJECT')

        # Body-part fallback: meshes without per-vertex bone weights get
        # assigned entirely to one bone based on their name. Without this,
        # the head mesh (and others) have no vertex groups for any biped bone
        # and stay frozen in T-pose during animation.
        # Head mesh descriptor weights are parent-shifted to match the
        # engine palette formula (palette[slot] = parent_deform). The
        # descriptor skinning in _apply_descriptor_skinning_head applies
        # per-vertex parent-shift. This rigid fallback uses 'Head' which
        # is parent_shift(HeadTop) — most head verts follow HeadTop.
        BODYPART_TO_BONE = {
            'head': 'Head',
            '0a_head': 'Head', '0b_head': 'Head', '0c_head': 'Head',
            '1a_head': 'Head', '1b_head': 'Head', '1c_head': 'Head',
            '2a_head': 'Head', '2b_head': 'Head', '2c_head': 'Head',
            'bodyback': 'Chest', 'bodyfront': 'Chest',
            'leftleg': 'LeftHip', 'rightleg': 'RightHip',
            'leftarm': 'LeftShoulder', 'rightarm': 'RightShoulder',
        }
        bone_names = set(b.name for b in armature.bones)
        children = [o for o in self.context.scene.objects
                    if o.parent == arm_obj and o.type == 'MESH']
        for obj in children:
            # Check if mesh has any vertex groups matching biped bones
            has_biped_weights = any(vg.name in bone_names for vg in obj.vertex_groups)
            if not has_biped_weights:
                # Try body-part name mapping
                obj_lower = obj.name.lower()
                target_bone = None
                for bp_key, bp_bone in BODYPART_TO_BONE.items():
                    if bp_key in obj_lower:
                        target_bone = bp_bone
                        break
                if target_bone and target_bone not in bone_names:
                    print(f"[BES] {obj.name}: {target_bone} bone not in armature, skipping")
                    target_bone = None

                # PHASE 2: for head meshes, replace the rigid body-part fallback
                # with SKELETON_NODE descriptor-based per-vertex weights. Engine
                # stores head skinning as inverse-encoded (smk, mid, indices,
                # weights) descriptors that split the head mesh: ~92% of verts
                # follow HeadTop (End_Site<Head>), ~5% Head bone for jaw/chin,
                # ~3% Neck bone for the neck stump. This smooth blend is what
                # closes the gap at the throat during animations.
                applied_desc = False
                is_head_mesh = 'head' in obj_lower and 'bodyback' not in obj_lower and 'bodyfront' not in obj_lower
                if is_head_mesh and target_bone == 'Head':
                    try:
                        applied_desc = self._apply_descriptor_skinning_head(obj, arm_obj)
                    except Exception as e:
                        print(f"[BES] {obj.name}: descriptor skinning failed, using rigid Head: {e}")
                        applied_desc = False

                if not applied_desc and target_bone and target_bone in bone_names:
                    if target_bone not in obj.vertex_groups:
                        obj.vertex_groups.new(name=target_bone)
                    vg = obj.vertex_groups[target_bone]
                    all_verts = list(range(len(obj.data.vertices)))
                    vg.add(all_verts, 1.0, 'REPLACE')
                    print(f"[BES] Body-part fallback: {obj.name} -> {target_bone} ({len(all_verts)} verts)")

        # Remove orphan vertex groups (not matching any bone in armature)
        for obj in children:
            for vg in list(obj.vertex_groups):
                if vg.name not in bone_names:
                    obj.vertex_groups.remove(vg)

        # Hide duplicate meshes parented under EMPTY Skeleton Object
        for obj in self.context.scene.objects:
            if obj.type == 'MESH' and obj.parent and obj.parent.type == 'EMPTY':
                if 'Skeleton' in obj.parent.name:
                    obj.hide_viewport = True
                    obj.hide_render = True

        print(f"[BES] Skeleton imported — run Create Biped Armature to enable animations")

    def _collect_iske_bone_names(self) -> list:
        """Collect bone names from ISKE nodes in scene tree.

        Returns:
            List of bone names from ISKE nodes
        """
        names = []

        def traverse(node):
            if node.node_type == NodeType.ISKE:
                names.append(node.name)
            for child in node.children:
                traverse(child)

        if self.bes_file.root_node:
            traverse(self.bes_file.root_node)

        return names

    def _collect_iske_bone_transforms(self) -> dict:
        """Collect transforms from ISKE nodes.

        Returns:
            Dict mapping bone name to transform
        """
        transforms = {}

        def traverse(node):
            if node.node_type == NodeType.ISKE and node.transform:
                transforms[node.name] = node.transform
            for child in node.children:
                traverse(child)

        if self.bes_file.root_node:
            traverse(self.bes_file.root_node)

        return transforms

    def _apply_descriptor_skinning_head(self, mesh_obj, arm_obj) -> bool:
        """Apply SKELETON_NODE descriptor-based skinning to a head mesh.

        Returns True if descriptors matched and weights were applied, False if
        the caller should use the rigid HeadTop fallback instead.

        Algorithm:
          1. Parse raw BES to extract all per-bone descriptors.
          2. Aggregate by (sub_mesh_key, mesh_id).
          3. For each sub_mesh_key, COMBINE all its mid values (Blender merges
             BES sub-meshes into one mesh object in order, so target_vc may
             equal sum of per-mid vcs).
          4. Prefer smks whose dominant bone is HeadTop/Head/Neck (head-region
             bones) to disambiguate from other meshes with same total vc.
          5. Apply weights with per-mid offset: mid=0 verts at [0..vc0],
             mid=1 verts at [vc0..vc0+vc1], etc.
        """
        from collections import defaultdict

        try:
            with open(self.bes_file.filepath, 'rb') as f:
                raw = f.read()
        except Exception as e:
            print(f"[BES]   descriptor skin: can't re-read BES: {e}")
            return False

        payload = self._extract_skeleton_payload(raw)
        if payload is None:
            return False
        bones = self._parse_skeleton_node_descriptors(payload)
        if not bones:
            return False

        target_vc = len(mesh_obj.data.vertices)
        HEAD_BONES = {'HeadTop', 'Head', 'Neck'}
        arm_bone_names = set(b.name for b in arm_obj.data.bones)

        # Aggregate descriptors by (smk, mid).
        # Dedupe across repeated bone entries — the tree walker could
        # double-visit a chunk under some edge cases; guard against that.
        agg = defaultdict(lambda: {
            'max_idx': -1,
            'bone_weight_totals': defaultdict(float),
            'contribs': [],   # list of (bone_canonical, indices, weights)
            'seen_sources': set(),  # (bone_canonical, smk, mid, first_idx, count)
        })
        bone_count = 0
        for b in bones:
            bone_count += 1
            bc = b['bone_name_canonical']
            for d in b['descriptors']:
                key = (d['sub_mesh_key'], d['mesh_id'])
                entry = agg[key]
                # Signature to dedupe: bone + first/last index + count
                if d['count'] > 0:
                    sig = (bc, d['count'], d['indices'][0] & 0xFFFF, d['indices'][-1] & 0xFFFF)
                else:
                    sig = (bc, 0, 0, 0)
                if sig in entry['seen_sources']:
                    continue  # skip duplicate
                entry['seen_sources'].add(sig)
                for i, w in zip(d['indices'], d['weights']):
                    if i > entry['max_idx']:
                        entry['max_idx'] = i
                    entry['bone_weight_totals'][bc] += abs(w)
                entry['contribs'].append((bc, list(d['indices']), list(d['weights'])))
        print(f"[BES]   descriptor skin: parsed {bone_count} bone chunks")

        # Group by smk: map smk → sorted list of (mid, vc, entry)
        smk_groups = defaultdict(list)
        for (smk, mid), entry in agg.items():
            vc = entry['max_idx'] + 1
            smk_groups[smk].append((mid, vc, entry))
        for smk in smk_groups:
            smk_groups[smk].sort(key=lambda x: x[0])  # sort by mid

        # Find smks whose SUM of per-mid vcs == target_vc (handles multi-submesh meshes).
        candidates = []
        for smk, mid_list in smk_groups.items():
            total_vc = sum(vc for _, vc, _ in mid_list)
            if total_vc != target_vc:
                continue
            # Sum head-bone share across all mids
            total_w = 0.0; head_w = 0.0
            for _, _, entry in mid_list:
                for bc, w in entry['bone_weight_totals'].items():
                    total_w += w
                    if bc in HEAD_BONES:
                        head_w += w
            head_share = head_w / total_w if total_w > 0 else 0
            candidates.append((smk, mid_list, head_share, total_w))

        if not candidates:
            print(f"[BES]   descriptor skin: no smk (summed across mids) matches vc={target_vc}")
            return False

        # Pick smk with highest head share.
        candidates.sort(key=lambda x: -x[2])
        chosen_smk, chosen_mid_list, head_share, _ = candidates[0]
        if head_share < 0.5:
            print(f"[BES]   descriptor skin: best candidate smk={chosen_smk} has only "
                  f"{head_share:.1%} head-bone share — rejecting")
            return False

        # Build per-vertex weight map with mid offsets.
        # Apply universal parent-shift: engine palette[slot] = parent_deform
        # for ALL bones. Descriptor canonical names map to engine slots, so
        # each must be shifted to its parent to match what the palette does.
        from ..core.bone_hierarchy import ISKE_BONE_PARENTS
        def parent_shift(bone_name):
            parent = ISKE_BONE_PARENTS.get(bone_name)
            return parent if parent else bone_name

        vert_weights = defaultdict(list)
        offset = 0
        for mid, vc, entry in chosen_mid_list:
            for bone_cname, indices, weights in entry['contribs']:
                if bone_cname is None:
                    continue
                shifted = parent_shift(bone_cname)
                if shifted not in arm_bone_names:
                    continue
                for i, w in zip(indices, weights):
                    blender_vi = offset + i
                    if 0 <= blender_vi < target_vc and abs(w) > 0.001:
                        vert_weights[blender_vi].append((shifted, w))
            offset += vc

        # Clear existing vertex groups on this mesh (replace fallback-assigned).
        for vg in list(mesh_obj.vertex_groups):
            mesh_obj.vertex_groups.remove(vg)

        # Apply weights.
        bone_usage_stats = defaultdict(int)
        for vi, contribs in vert_weights.items():
            for bone_name, w in contribs:
                if bone_name not in mesh_obj.vertex_groups:
                    mesh_obj.vertex_groups.new(name=bone_name)
                mesh_obj.vertex_groups[bone_name].add([vi], w, 'ADD')
                bone_usage_stats[bone_name] += 1

        stats = ", ".join(f"{n}={c}" for n, c in sorted(bone_usage_stats.items(), key=lambda x: -x[1]))
        mid_str = "+".join(f"mid{m}(vc={vc})" for m, vc, _ in chosen_mid_list)
        print(f"[BES] Descriptor skinning: {mesh_obj.name} smk={chosen_smk} [{mid_str}] "
              f"head_share={head_share:.1%}  verts_weighted={len(vert_weights)}/{target_vc}  {stats}")

        # DIAG: report intended weights for key seam verts
        for diag_vi in (87, 200, 205, 141):
            intended = vert_weights.get(diag_vi, [])
            intended_s = " ".join(f"{b}={w:.3f}" for b, w in intended) or "(none)"
            actual = []
            if diag_vi < len(mesh_obj.data.vertices):
                for g in mesh_obj.data.vertices[diag_vi].groups:
                    actual.append((mesh_obj.vertex_groups[g.group].name, g.weight))
            actual_s = " ".join(f"{n}={w:.3f}" for n, w in actual) or "(none)"
            print(f"[BES]   DIAG {mesh_obj.name}[v{diag_vi}]  intended=[{intended_s}]  actual=[{actual_s}]")
        return True

    @staticmethod
    def _parse_skeleton_node_descriptors(payload: bytes):
        """Walk the SKELETON (0x51) payload and extract per-bone mesh-group
        descriptors (the engine's inverse-encoded skinning data).

        Returns: list of dicts: {bone_name, parent_cname, descriptors: [...]}
        where each descriptor has (sub_mesh_key, mesh_id, count, indices, weights).

        Format per descriptor (verified empirically, see
        project_skinning_re_solved memory):
            uint32_t sub_mesh_key;      # v48 — DFS pre-order node index
            uint32_t mesh_id;           # v68 — sub-selector (often 0)
            uint32_t count_and_flag;    # high bit = format flag; low 31 = count
            uint32_t vertex_indices[count];   # low 16 bits = vertex index in mesh
            float    weights[count];
            # Descriptors end when next 0x52 child chunk begins or chunk ends.
        """
        import struct

        # End_Site nodes map to tip bones (HeadTop, LToeNub, LeftFingers,
        # RightFingers). We keep their true canonical name here; the
        # parent-shift in _apply_descriptor_skinning_head handles the
        # palette-level remap (HeadTop→Head, Head→Neck, etc.).
        def find_first_child_0x52(start, end):
            off = start
            while off + 16 <= end:
                t = struct.unpack_from('<I', payload, off)[0]
                if t != 0x52:
                    off += 1; continue
                s = struct.unpack_from('<I', payload, off + 4)[0]
                if s < 184 or off + s > end:
                    off += 1; continue
                nlen = struct.unpack_from('<I', payload, off + 12)[0]
                if nlen == 0 or nlen > 64 or off + 16 + nlen > end:
                    off += 1; continue
                nm = payload[off + 16:off + 16 + nlen]
                if not all((32 <= b < 128) or b == 0 for b in nm):
                    off += 1; continue
                return off
            return end

        def parse_descriptor_region(start, end):
            out = []
            off = start
            while off + 12 <= end:
                smk = struct.unpack_from('<I', payload, off)[0]
                mid = struct.unpack_from('<I', payload, off + 4)[0]
                caf = struct.unpack_from('<I', payload, off + 8)[0]
                count = caf & 0x7FFFFFFF
                if count == 0 or count > 100000:
                    break
                size = 12 + 8 * count
                if off + size > end:
                    break
                indices = struct.unpack_from('<' + 'I' * count, payload, off + 12)
                weights = struct.unpack_from('<' + 'f' * count, payload, off + 12 + 4 * count)
                # Sanity: weights in plausible range
                if any(w < -0.01 or w > 1.5 for w in weights):
                    break
                out.append({
                    'sub_mesh_key': smk,
                    'mesh_id': mid,
                    'count': count,
                    'indices': [i & 0xFFFF for i in indices],
                    'weights': list(weights),
                })
                off += size
            return out

        bones_out = []
        canonical_at_depth = []

        def walk(start, end, depth):
            off = start
            while off + 16 <= end:
                t = struct.unpack_from('<I', payload, off)[0]
                if t != 0x52:
                    off += 1; continue
                s = struct.unpack_from('<I', payload, off + 4)[0]
                if s < 184 or off + s > end:
                    off += 1; continue
                nlen = struct.unpack_from('<I', payload, off + 12)[0]
                if nlen == 0 or nlen > 64:
                    off += 1; continue
                nm_bytes = payload[off + 16:off + 16 + nlen]
                if not all((32 <= b < 128) or b == 0 for b in nm_bytes):
                    off += 1; continue
                file_name = nm_bytes.decode('ascii', errors='replace').rstrip('\x00')

                # Resolve canonical name
                while len(canonical_at_depth) > depth:
                    canonical_at_depth.pop()
                parent_cname = canonical_at_depth[-1] if canonical_at_depth else None
                END_SITE_MAP = {
                    'LFoot': 'LToeNub', 'RFoot': 'RToeNub',
                    'LeftWrist': 'LeftFingers', 'RightWrist': 'RightFingers',
                    'Head': 'HeadTop',
                }
                if file_name == 'End_Site':
                    cname = END_SITE_MAP.get(parent_cname, parent_cname)
                else:
                    cname = file_name
                canonical_at_depth.append(cname if cname else file_name)

                hdr_end_rel = 8 + 4 + 4 + nlen + 168
                chunk_end_abs = off + s
                desc_start_abs = off + hdr_end_rel
                first_child_abs = find_first_child_0x52(desc_start_abs, chunk_end_abs)
                descriptors = parse_descriptor_region(desc_start_abs, first_child_abs)

                bones_out.append({
                    'bone_name_file': file_name,
                    'bone_name_canonical': cname,
                    'depth': depth,
                    'parent_name': parent_cname,
                    'descriptors': descriptors,
                })

                walk(first_child_abs, chunk_end_abs, depth + 1)
                off = chunk_end_abs

        walk(0, len(payload), 0)
        return bones_out

    @staticmethod
    def _extract_skeleton_payload(raw: bytes):
        """Locate the SKELETON (chunk 0x51) inside raw BES bytes and return its
        payload (data after the 8-byte chunk header).

        BES nests 0x51 inside an 0x50 ISKE container, which itself may live
        inside other chunks. Brute-search for the largest 0x51 chunk whose
        embedded mesh_count and filename_len look plausible.
        """
        import struct
        end = len(raw)
        best = None  # (off, size)
        for off in range(0, end - 8):
            t = struct.unpack_from('<I', raw, off)[0]
            if t != 0x51:
                continue
            s = struct.unpack_from('<I', raw, off + 4)[0]
            if s < 256 or off + s > end:
                continue
            # Header sanity: payload starts with mesh_count (small) + filename_len (small)
            mc = struct.unpack_from('<I', raw, off + 8)[0]
            fl = struct.unpack_from('<I', raw, off + 12)[0]
            if mc < 256 and fl < 128 and 8 + fl + 20 < s:
                if best is None or s > best[1]:
                    best = (off, s)
        if best is None:
            return None
        return raw[best[0] + 8 : best[0] + best[1]]

    def _import_iske_meshes(self, armature_obj):
        """Import meshes from ISKE nodes, parented to armature.

        Args:
            armature_obj: Blender armature object
        """
        def traverse(node, depth=0):
            if node.node_type == NodeType.ISKE and node.meshes:
                # Create mesh object for this ISKE node
                mesh_obj = self._create_mesh_object(node)
                if mesh_obj:
                    mesh_obj.parent = armature_obj
                    mesh_obj['bes_is_iske_mesh'] = True
                    mesh_obj['bes_bone_name'] = node.name

                    # Create vertex group for this bone
                    vg = mesh_obj.vertex_groups.new(name=node.name)
                    # Add all vertices with weight 1.0
                    vg.add(list(range(len(mesh_obj.data.vertices))), 1.0, 'REPLACE')

                    # Add Armature modifier
                    mod = mesh_obj.modifiers.new(name="Armature", type='ARMATURE')
                    mod.object = armature_obj

            for child in node.children:
                traverse(child, depth + 1)

        if self.bes_file.root_node:
            traverse(self.bes_file.root_node)

    def _import_bone_part(self, bone_part: BESBonePart, parent_obj) -> Optional[bpy.types.Object]:
        """Import a single bone part as a mesh object.

        BES transform matrix is in WORLD SPACE. We must NOT set parent
        and apply transform together - that would cause double transformation.
        Instead, use matrix_world directly.

        Args:
            bone_part: BES bone part data
            parent_obj: Parent Blender object (stored as reference only)

        Returns:
            Created Blender mesh object
        """
        if not bone_part.meshes:
            return None

        # Create mesh object
        obj = self._create_bone_mesh_object(bone_part)

        if obj:
            # v0005 skeletal models: Transform handling
            # Most v0005 TRANSFORM chunks contain zeros (placeholder data),
            # meaning vertices are already in world space.
            #
            # If transform has a valid matrix, use matrix_world directly.
            # This avoids issues with parent transforms and coordinate systems.
            if bone_part.transform and bone_part.transform.matrix:
                # Check if matrix has valid rotation/scale (upper-left 3x3 not all zeros)
                mat = bone_part.transform.matrix
                is_identity = all(
                    mat[i][j] == (1.0 if i == j else 0.0)
                    for i in range(4) for j in range(4)
                )
                # Check if the 3x3 rotation/scale part is all zeros (invalid)
                has_zero_scale = all(
                    mat[i][j] == 0.0
                    for i in range(3) for j in range(3)
                )

                if not is_identity and not has_zero_scale:
                    # Apply non-trivial matrix transform
                    from ..utils.math_utils import bes_matrix_to_blender
                    blender_mat = bes_matrix_to_blender(mat)
                    obj.matrix_world = Matrix(blender_mat)

            # Ensure valid scale (v0005 models may have zero scale in transforms)
            # Vertices are already in world space, so we just need identity transform
            if obj.scale[0] == 0 and obj.scale[1] == 0 and obj.scale[2] == 0:
                obj.scale = (1.0, 1.0, 1.0)

            # Store bone part properties
            obj['bes_is_bone_part'] = True
            obj['bes_bone_name'] = bone_part.name
            obj['bes_lod_level'] = bone_part.lod_level
            obj['bes_damage_state'] = bone_part.damage_state
            obj['bes_body_part'] = bone_part.body_part
            obj['bes_part_index'] = bone_part.part_index

            # Store original transform for roundtrip export
            if bone_part.transform:
                obj['bes_original_matrix'] = json.dumps(bone_part.transform.matrix)
                obj['bes_original_translation'] = list(bone_part.transform.translation)
                obj['bes_original_rotation'] = list(bone_part.transform.rotation)
                obj['bes_original_scale'] = list(bone_part.transform.scale)

            # Hide non-LOD0 and non-A (undamaged) parts by default
            if bone_part.lod_level > 0 or bone_part.damage_state != 'A':
                obj.hide_viewport = True
                obj.hide_render = True

        return obj

    def _create_bone_mesh_object(self, bone_part: BESBonePart) -> bpy.types.Object:
        """Create Blender mesh object from bone part.

        Handles BESBoneVertex format (36-52 byte skeletal vertices with 1-5 bone weights).

        Bone weight preservation:
        - All weights per vertex are stored as JSON in mesh custom property 'bes_bone_weights'
        - Bone indices per vertex stored as JSON in 'bes_bone_indices'
        - Vertex flags stored in 'bes_vertex_flags' for export format detection

        Args:
            bone_part: BES bone part with mesh data

        Returns:
            Created Blender mesh object
        """
        # Create mesh data
        mesh = bpy.data.meshes.new(bone_part.name)

        # Combine all meshes in bone part
        all_verts = []
        all_faces = []
        all_uvs = []
        all_bone_weights = []  # Store ALL bone weights per vertex (list of lists)
        all_bone_indices = []  # Store ALL bone indices per vertex (list of lists)
        all_vertex_flags = []  # Store vertex flags for export
        face_materials = []
        vert_offset = 0

        for bes_mesh in bone_part.meshes:
            # Add vertices - use raw coordinates (no conversion needed)
            # Consistent with regular mesh import which uses raw coords
            for vert in bes_mesh.vertices:
                all_verts.append(vert.position)

                # Handle BESBoneVertex (has .uv) vs BESVertex (has .uvs)
                if isinstance(vert, BESBoneVertex):
                    all_uvs.append(bes_to_blender_uv(vert.uv))
                    # Store ALL weights and bone indices, not just the first one
                    all_bone_weights.append(list(vert.weights))
                    all_bone_indices.append(list(vert.bone_indices))
                    all_vertex_flags.append(vert.flags)
                elif hasattr(vert, 'uvs') and vert.uvs:
                    all_uvs.append(bes_to_blender_uv(vert.uvs[0]))
                    all_bone_weights.append([1.0])
                    all_bone_indices.append([])
                    all_vertex_flags.append(vert.flags if hasattr(vert, 'flags') else 0)
                else:
                    all_uvs.append((0.0, 0.0))
                    all_bone_weights.append([1.0])
                    all_bone_indices.append([])
                    all_vertex_flags.append(0)

            # Add faces with offset
            for face in bes_mesh.faces:
                all_faces.append((
                    face.a + vert_offset,
                    face.b + vert_offset,
                    face.c + vert_offset,
                ))
                face_materials.append(bes_mesh.material_index)

            vert_offset += len(bes_mesh.vertices)

        # Build mesh
        mesh.from_pydata(all_verts, [], all_faces)

        # Create UV layer
        if all_uvs:
            uv_layer = mesh.uv_layers.new(name='UVMap')
            for poly in mesh.polygons:
                for loop_idx in poly.loop_indices:
                    vert_idx = mesh.loops[loop_idx].vertex_index
                    if vert_idx < len(all_uvs):
                        uv_layer.data[loop_idx].uv = all_uvs[vert_idx]

        # Assign materials
        unique_mat_indices = list(set(face_materials))
        for mat_idx in unique_mat_indices:
            if mat_idx in self._materials:
                mesh.materials.append(self._materials[mat_idx])

        # Set material indices for faces
        if len(unique_mat_indices) > 1:
            for poly_idx, mat_idx in enumerate(face_materials):
                if mat_idx in unique_mat_indices:
                    mesh.polygons[poly_idx].material_index = unique_mat_indices.index(mat_idx)

        mesh.update()
        mesh.validate()

        # Create object
        obj = bpy.data.objects.new(bone_part.name, mesh)
        self.context.collection.objects.link(obj)

        # Store bone weight data for roundtrip export
        # Using JSON to preserve the full weight structure per vertex
        if all_bone_weights:
            obj['bes_bone_weights'] = json.dumps(all_bone_weights)
        if all_bone_indices:
            obj['bes_bone_indices'] = json.dumps(all_bone_indices)
        if all_vertex_flags:
            # Store first vertex flags (all should be same for mesh)
            obj['bes_vertex_flags'] = all_vertex_flags[0] if all_vertex_flags else 0

        # Vertex-group assignment — LEGACY TABLE + parent-shift (proven
        # working pre-refactor) + IMPLICIT WEIGHT (the actual bug found in
        # this session).
        #
        # Engine uses D3DFVF_XYZBn convention: N stored weights + IMPLICIT
        # weight on bone_indices[N] = 1 - sum_explicit. Without implicit
        # handling, multi-weight verts lose 30-83% of their influence and
        # visibly drift.
        from ..core.bone_hierarchy import BES_VERTEX_IDX_TO_NAME, ISKE_BONE_PARENTS

        NO_PARENT_SHIFT_INDICES = {
            12,                                    # phantom Chest2 → maps to Chest deform
            13, 14, 15, 16, 17, 18, 19, 20, 21,   # arms (legacy table already +1 shifted)
        }

        def resolve_vg_name(bone_idx):
            bone_name = BES_VERTEX_IDX_TO_NAME.get(bone_idx)
            if bone_name is None:
                return None
            if bone_idx in NO_PARENT_SHIFT_INDICES:
                return bone_name
            parent_name = ISKE_BONE_PARENTS.get(bone_name)
            return parent_name if parent_name else bone_name

        def assign_vg(vidx, bone_idx, w):
            name = resolve_vg_name(bone_idx)
            if name is None:
                return
            if name not in obj.vertex_groups:
                obj.vertex_groups.new(name=name)
            obj.vertex_groups[name].add([vidx], w, 'ADD')

        # Default bone for verts with NO XYZB data (BESVertex in vsize=32
        # chunks). Without this fallback those verts end up with zero vertex
        # groups and stay frozen in T-pose during animation while neighbouring
        # weighted verts move with the armature — visible as position
        # mismatch at belt/pelvis/armpit seams where vsize=32 and vsize=40+
        # chunks are mixed within the same bone_part mesh.
        DEFAULT_BODYPART_BONE = {
            'bodyback': 'Chest', 'bodyfront': 'Chest',
            'leftarm': 'LeftShoulder', 'rightarm': 'RightShoulder',
            'leftleg': 'LeftHip', 'rightleg': 'RightHip',
        }
        bp_name = (bone_part.body_part or '').lower()
        default_bone = DEFAULT_BODYPART_BONE.get(bp_name)

        for vert_idx in range(len(all_bone_weights)):
            weights = all_bone_weights[vert_idx]
            indices = all_bone_indices[vert_idx]
            num_weights = len(weights)

            # Apply explicit weights via legacy resolver
            explicit_sum = 0.0
            any_assigned = False
            for w_i, weight in enumerate(weights):
                if weight <= 0.001 or w_i >= len(indices):
                    continue
                assign_vg(vert_idx, indices[w_i], weight)
                explicit_sum += weight
                any_assigned = True

            # Apply implicit weight on bone_indices[num_weights] = 1 - sum
            # Only for XYZB1..XYZB3 (where there's room for implicit bone).
            implicit_weight = 1.0 - explicit_sum
            if implicit_weight > 0.001 and num_weights < 4 and num_weights < len(indices):
                assign_vg(vert_idx, indices[num_weights], implicit_weight)
                any_assigned = True

            # Fallback: vert has no XYZB data → assign to body-part default bone
            if not any_assigned and default_bone is not None:
                if default_bone not in obj.vertex_groups:
                    obj.vertex_groups.new(name=default_bone)
                obj.vertex_groups[default_bone].add([vert_idx], 1.0, 'ADD')

        return obj
