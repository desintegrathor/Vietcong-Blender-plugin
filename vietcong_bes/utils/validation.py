# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
BES Export Validation

Validates Blender scenes before BES export, checking for common
issues that could cause problems in the game engine.
"""

import bpy
import math
from typing import List, Tuple, Set, Optional
from dataclasses import dataclass, field


@dataclass
class ValidationResult:
    """Result of validation check."""
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    info: List[str] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return len(self.errors) > 0

    @property
    def is_valid(self) -> bool:
        return not self.has_errors


# Object naming prefixes and their meanings (logs.dll BES loader)
VALID_PREFIXES = {
    '^K': 'Player collision (mesh, or the box of a dummy)',
    '^SF': 'Missile (bullet) collision',
    '^SK': 'Missile collision sphere (dummy)',
    '^S': 'Missile (bullet) collision (mesh, or a cube on a dummy)',
    '$': 'Custom shadow mesh (not drawn)',
    '*': 'Drawn normally, node flag 0x80',
    '!': 'Auxiliary object (not drawn)',
    '@': 'Effect sphere',
    '>': 'Hidden LOD level',
}

# Limits. The exporter writes one BES mesh per material of an object, and
# vertices are duplicated where a vertex has different UVs on different faces,
# so the vertex/face limits apply per material of each object, counted the
# way the exporter splits them - not to the whole Blender object.
MAX_VERTICES_PER_MESH = 65535
MAX_FACES_PER_MESH = 65535
# Not a format limit (material indices are 32-bit); a scene above it only
# gets a warning
MANY_MATERIALS = 256
MAX_NAME_LENGTH = 64


def get_exportable_objects(context) -> List[bpy.types.Object]:
    """Get list of objects that will be exported."""
    objects = []

    # If objects are selected, export those
    if context.selected_objects:
        for obj in context.selected_objects:
            if obj.type in {'MESH', 'EMPTY', 'ARMATURE'}:
                objects.append(obj)
    else:
        # Export all visible objects
        for obj in context.scene.objects:
            if obj.visible_get() and obj.type in {'MESH', 'EMPTY', 'ARMATURE'}:
                objects.append(obj)

    return objects


def get_used_materials(context) -> Set[bpy.types.Material]:
    """Get set of materials used by exportable objects."""
    materials = set()

    for obj in get_exportable_objects(context):
        if obj.type == 'MESH' and obj.data.materials:
            for mat in obj.data.materials:
                if mat is not None:
                    materials.add(mat)

    return materials


def validate_mesh(obj: bpy.types.Object, result: ValidationResult) -> None:
    """Validate a mesh object."""
    if obj.type != 'MESH':
        return

    mesh = obj.data
    name = obj.name

    # An empty mesh is written as a node without geometry (helpers such as
    # an empty ^K object do that in game files)
    if len(mesh.vertices) == 0 or len(mesh.polygons) == 0:
        result.warnings.append(f"'{name}': Mesh has no faces (written as a node without geometry)")
        return

    # Per-material vertex/face counts as the exporter writes them
    for mat_index, (vert_count, face_count) in sorted(_mesh_counts_per_material(mesh).items()):
        label = _material_label(mesh, mat_index)
        if vert_count > MAX_VERTICES_PER_MESH:
            result.errors.append(
                f"'{name}' ({label}): Too many vertices ({vert_count}) in one mesh part, "
                f"max is {MAX_VERTICES_PER_MESH} per material (the game's indices are 16-bit); "
                f"split the object or its material"
            )
        if face_count > MAX_FACES_PER_MESH:
            result.errors.append(
                f"'{name}' ({label}): Too many triangles ({face_count}) in one mesh, "
                f"max is {MAX_FACES_PER_MESH} per material"
            )

    # Check for NaN/Inf in vertex positions
    for i, vert in enumerate(mesh.vertices):
        for j, coord in enumerate(vert.co):
            if math.isnan(coord) or math.isinf(coord):
                result.errors.append(
                    f"'{name}': Vertex {i} has invalid coordinate (NaN/Inf)"
                )
                break

    # Vertex colours: the exporter never writes them (the game's vertex
    # format with colours misreads the UVs), so they are lost
    color_attributes = getattr(mesh, 'color_attributes', None)
    if color_attributes is not None and len(color_attributes) > 0:
        result.warnings.append(
            f"'{name}': Has vertex colours ({', '.join(a.name for a in color_attributes)}); "
            f"they are not exported (the game misreads UVs of vertices with colours)"
        )

    # Check for UV maps
    if not mesh.uv_layers:
        result.warnings.append(f"'{name}': No UV map found")
    elif not mesh.uv_layers.active:
        result.warnings.append(f"'{name}': No active UV map")

    # Check for degenerate faces (zero area)
    mesh.calc_loop_triangles()
    for tri in mesh.loop_triangles:
        if tri.area < 1e-8:
            result.warnings.append(f"'{name}': Contains degenerate (zero-area) faces")
            break

    # Check for loose vertices
    used_verts = set()
    for poly in mesh.polygons:
        used_verts.update(poly.vertices)

    loose_count = len(mesh.vertices) - len(used_verts)
    if loose_count > 0:
        result.warnings.append(f"'{name}': Has {loose_count} loose vertices")


def _mesh_counts_per_material(mesh) -> dict:
    """{material slot index: (vertices, triangles)} of the BES meshes the
    exporter writes for this mesh: one per material, a vertex counted once
    per distinct UV it has on that material's faces."""
    mesh.calc_loop_triangles()
    uv_layer = mesh.uv_layers.active
    uv_data = uv_layer.data if uv_layer is not None else None
    keys = {}
    tris = {}
    for tri in mesh.loop_triangles:
        index = tri.material_index
        tris[index] = tris.get(index, 0) + 1
        seen = keys.setdefault(index, set())
        for vert, loop in zip(tri.vertices, tri.loops):
            if uv_data is not None:
                uv = uv_data[loop].uv
                seen.add((vert, round(uv[0], 6), round(uv[1], 6)))
            else:
                seen.add((vert,))
    return {index: (len(keys[index]), tris[index]) for index in tris}


def _material_label(mesh, index: int) -> str:
    if index < len(mesh.materials) and mesh.materials[index] is not None:
        return f"material '{mesh.materials[index].name}'"
    return f"material slot {index}"


def validate_object_name(obj: bpy.types.Object, result: ValidationResult) -> None:
    """Validate object naming conventions."""
    name = obj.name

    # Check name length
    if len(name) > MAX_NAME_LENGTH:
        result.errors.append(
            f"'{name}': Name too long ({len(name)} chars), max is {MAX_NAME_LENGTH}"
        )

    # Check for Blender's duplicate naming
    if name.endswith(('.001', '.002', '.003')):
        result.warnings.append(
            f"'{name}': Duplicate name (Blender added suffix)"
        )

    # Check for invalid characters
    invalid_chars = set('<>:"/\\|?*')
    found_invalid = [c for c in name if c in invalid_chars]
    if found_invalid:
        result.warnings.append(
            f"'{name}': Contains invalid characters: {found_invalid}"
        )

    # Validate prefixes. The game compares two characters for '^K'/'^S'
    # (anything after '^S' is a missile collision), so only other '^'
    # names are unknown.
    if name.startswith('^') and not name.startswith(('^K', '^S')):
        result.warnings.append(
            f"'{name}': Unknown prefix '{name[:2]}' (the game knows '^K' player and '^S' missile collision)"
        )

    # Objects the game builds without drawing them: the instance ID (shared
    # mesh) does not apply to them
    if obj.type == 'MESH' and name.startswith(('$', '^K', '^S', '!')) and obj.data and obj.data.users > 1:
        result.info.append(
            f"'{name}': Shares its mesh, but '{name[:2] if name.startswith('^') else name[0]}' objects "
            f"are written with their own copy"
        )

    # Physics/portal/texture-animation values the game reads
    _validate_user_properties(obj, result)


def _validate_user_properties(obj: bpy.types.Object, result: ValidationResult) -> None:
    """Values of user properties the game would ignore or misread."""
    text = obj.get('bes_user_properties')
    if not text:
        return
    try:
        from ..properties.props_parser import parse_user_properties
        props = parse_user_properties(str(text))
    except Exception:
        return
    name = obj.name
    status = props.get('Phy_status')
    if status is not None and status not in (1, 2, 3):
        result.warnings.append(f"'{name}': Phy_status={status} is ignored by the game (only 1, 2 and 3 are read)")
    portal = props.get('Portal')
    if isinstance(portal, list) and len(portal) not in (6, 7):
        result.warnings.append(f"'{name}': Portal has {len(portal)} values; the game reads 6 (fffiii)")
    for entry in props.get('TexMove', []) or []:
        if not entry or len(entry) < 3 or not 0 <= int(entry[0]) <= 2:
            result.warnings.append(f"'{name}': TexMove must be layer (0-2), du, dv")
    ping = props.get('TexPing')
    if isinstance(ping, list) and (len(ping) != 9 or not 0 <= int(ping[0]) <= 2):
        result.warnings.append(
            f"'{name}': TexPing must be layer (0-2), uSpd, uMin, uMax, uLoop, vSpd, vMin, vMax, vLoop")


def _material_for_export(mat: bpy.types.Material):
    """The BES material the exporter would write for `mat`."""
    from ..exporters.bes_exporter import BESExporter
    exporter = BESExporter(bpy.context, '', {})
    return exporter._create_bes_material(mat)


def material_shader_id(mat: bpy.types.Material) -> Optional[int]:
    """Shader ID the game draws the exported material with, or None for a
    PteroLayer (which the game does not read)."""
    from ..core.bes_types import BESPteroMat, BESStandardMaterial
    from ..core.shader_ids import pteromat_shader_id, stdmat_shader_id
    bes_mat = _material_for_export(mat)
    if isinstance(bes_mat, BESPteroMat):
        return pteromat_shader_id(bes_mat.texture_flags, (t.flags for t in bes_mat.textures.values()))
    if isinstance(bes_mat, BESStandardMaterial):
        flags = 0
        from ..core.constants import STDMAT_SLOT_NAMES
        for flag, slot in STDMAT_SLOT_NAMES.items():
            if slot in bes_mat.textures:
                flags |= flag
        return stdmat_shader_id(flags)
    return None


def validate_material(mat: bpy.types.Material, result: ValidationResult) -> None:
    """Validate a material."""
    name = mat.name

    if not hasattr(mat, 'bes'):
        result.info.append(f"Material '{name}': No BES properties")
        return

    bes = mat.bes

    # PteroLayer (0x1004): the game's loader skips the chunk ("Unsolved
    # chunk"), so faces with it get no material
    if getattr(bes, 'material_type', 'pteromat') == 'pterolayer':
        result.warnings.append(
            f"Material '{name}': PteroLayer is ignored by the game (its faces get no material); "
            f"set the type to PteroMat to convert it"
        )
    else:
        # Texture layers: only combinations with a shader file are drawn
        try:
            shader = material_shader_id(mat)
        except Exception as exc:  # the exporter's own errors show at export
            shader = None
            result.info.append(f"Material '{name}': shader ID not computed ({exc})")
        if shader is not None:
            from ..core.shader_ids import is_shipped, describe_shader, shader_hint
            if not is_shipped(shader):
                result.errors.append(
                    f"Material '{name}': texture layers give shader {describe_shader(shader)}, which the "
                    f"game has no shader for (its faces are not drawn). {shader_hint(shader)}"
                )

    # Check collision material code
    if bes.collision_material:
        from ..materials.collision_materials import COLLISION_MATERIALS
        code = bes.collision_material
        if code not in COLLISION_MATERIALS and code != '- ':
            result.warnings.append(
                f"Material '{name}': Unknown collision material code '{code}'"
            )

    # Check color values
    def check_color(color_name, color_value):
        for i, c in enumerate(color_value):
            if c < 0 or c > 1:
                result.warnings.append(
                    f"Material '{name}': {color_name} color out of range (0-1)"
                )
                break

    check_color("Diffuse", bes.diffuse_color)
    check_color("Ambient", bes.ambient_color)
    check_color("Specular", bes.specular_color)

    # Check texture files of PteroMat materials (the names the exporter writes)
    if getattr(bes, 'material_type', 'pteromat') == 'pteromat':
        from .texture_utils import texture_exists
        import json

        texture_names = []
        try:
            texture_names.extend(json.loads(mat.get('bes_texture_names', '{}')).values())
        except (ValueError, TypeError):
            pass
        for key in ('bes_lightmap', 'bes_multi', 'bes_overlay', 'bes_env1', 'bes_env2'):
            if mat.get(key):
                texture_names.append(mat[key])

        for tex_name in texture_names:
            if tex_name and not texture_exists(tex_name):
                result.warnings.append(
                    f"Material '{name}': Texture '{tex_name}' not found in game directory"
                )


def validate_hierarchy(context, result: ValidationResult) -> None:
    """Validate object hierarchy."""
    objects = get_exportable_objects(context)

    # Check for circular parent references (shouldn't happen in Blender, but check anyway)
    for obj in objects:
        visited = set()
        current = obj
        while current is not None:
            if current in visited:
                result.errors.append(
                    f"'{obj.name}': Circular parent reference detected"
                )
                break
            visited.add(current)
            current = current.parent

    # Check hierarchy depth
    MAX_DEPTH = 32
    for obj in objects:
        depth = 0
        current = obj
        while current.parent is not None:
            depth += 1
            current = current.parent
            if depth > MAX_DEPTH:
                result.warnings.append(
                    f"'{obj.name}': Very deep hierarchy ({depth} levels)"
                )
                break


def validate_transforms(context, result: ValidationResult) -> None:
    """Validate object transforms."""
    for obj in get_exportable_objects(context):
        # Check for non-uniform scale
        scale = obj.scale
        if abs(scale.x - scale.y) > 0.001 or abs(scale.y - scale.z) > 0.001:
            result.warnings.append(
                f"'{obj.name}': Non-uniform scale {tuple(round(s, 3) for s in scale)}"
            )

        # Check for negative scale
        if scale.x < 0 or scale.y < 0 or scale.z < 0:
            result.warnings.append(
                f"'{obj.name}': Negative scale may cause issues"
            )

        # Check for very large coordinates
        MAX_COORD = 100000.0
        loc = obj.location
        if abs(loc.x) > MAX_COORD or abs(loc.y) > MAX_COORD or abs(loc.z) > MAX_COORD:
            result.warnings.append(
                f"'{obj.name}': Very large location values"
            )


def validate_bes_export(context) -> ValidationResult:
    """
    Perform full validation of scene for BES export.

    Returns:
        ValidationResult with errors, warnings, and info
    """
    result = ValidationResult()

    objects = get_exportable_objects(context)
    materials = get_used_materials(context)

    # Basic checks
    if not objects:
        result.errors.append("No objects to export")
        return result

    # Count statistics
    total_verts = 0
    total_faces = 0
    mesh_count = 0

    for obj in objects:
        if obj.type == 'MESH':
            mesh_count += 1
            total_verts += len(obj.data.vertices)
            total_faces += len(obj.data.polygons)

    # Add statistics as info
    result.info.append(f"Objects: {len(objects)} ({mesh_count} meshes)")
    result.info.append(f"Total vertices: {total_verts}")
    result.info.append(f"Total faces: {total_faces}")
    result.info.append(f"Materials: {len(materials)}")

    # Many materials: allowed by the format, but worth a note
    if len(materials) > MANY_MATERIALS:
        result.warnings.append(
            f"Many materials ({len(materials)}); each one is a separate mesh per object"
        )

    # Validate each object
    for obj in objects:
        validate_mesh(obj, result)
        validate_object_name(obj, result)

    # Validate materials
    for mat in materials:
        validate_material(mat, result)

    # Validate hierarchy
    validate_hierarchy(context, result)

    # Validate transforms
    validate_transforms(context, result)

    return result


def format_validation_report(result: ValidationResult) -> str:
    """Format validation result as human-readable report."""
    lines = []

    lines.append("=" * 50)
    lines.append("BES Export Validation Report")
    lines.append("=" * 50)

    if result.errors:
        lines.append(f"\nERRORS ({len(result.errors)}):")
        for error in result.errors:
            lines.append(f"  [!] {error}")

    if result.warnings:
        lines.append(f"\nWARNINGS ({len(result.warnings)}):")
        for warning in result.warnings:
            lines.append(f"  [?] {warning}")

    if result.info:
        lines.append(f"\nINFO:")
        for info in result.info:
            lines.append(f"  [i] {info}")

    lines.append("")
    if result.is_valid:
        lines.append("RESULT: VALID - Ready for export")
    else:
        lines.append("RESULT: INVALID - Fix errors before export")

    lines.append("=" * 50)

    return "\n".join(lines)
