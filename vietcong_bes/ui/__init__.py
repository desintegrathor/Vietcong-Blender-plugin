# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
BES UI Module

User interface panels and operators for BES plugin.
Provides comprehensive material and object property editing.
"""

import bpy
from bpy.props import (
    StringProperty, BoolProperty, IntProperty, FloatProperty,
    FloatVectorProperty, IntVectorProperty, EnumProperty, PointerProperty
)

from ..core.constants import TRANSPARENCY_UI_VALUES
from ..materials.collision_materials import (
    COLLISION_MATERIALS, COLLISION_CATEGORIES,
    get_collision_material_name, get_collision_material_items
)


# ═══════════════════════════════════════════════════════════════════════════════
# Property Groups
# ═══════════════════════════════════════════════════════════════════════════════

def _build_collision_enum_items():
    """Build the collision material enum items."""
    items = [('- ', '- None -', 'No collision material', 0)]
    idx = 1
    for category, codes in COLLISION_CATEGORIES.items():
        for code in codes:
            if code in COLLISION_MATERIALS and code != '- ':
                mat = COLLISION_MATERIALS[code]
                name = mat[0]
                surface = mat[1]
                flags = mat[2]
                desc = f"{surface}"
                if flags:
                    desc += f" | {', '.join(flags)}"
                items.append((code, f'{code}: {name}', desc, idx))
                idx += 1
    return items


# Built once: the codes never change (a static list also avoids the
# dynamic-enum string lifetime problem)
COLLISION_ENUM_ITEMS = _build_collision_enum_items()


# Transparency type enum
TRANSPARENCY_ITEMS = [
    ('0', '- None - (opaque)', 'Fully opaque material'),
    ('1', '#0 - transparent, zbufwrite, sort', 'Standard transparency with z-buffer write and sorting'),
    ('2', '#1 - transparent, zbufwrite, sort, 1-bit alpha', 'Binary alpha (cutout) with z-buffer'),
    ('3', '#2 - translucent, no_zbufwrite, sort', 'Translucent without z-buffer write'),
    ('4', '#3 - transparent, zbufwrite, nosort, 1-bit alpha', 'Binary alpha without sorting'),
    ('5', '#4 - translucent - add with background', 'Additive blending, no z-buffer, sorted'),
]


# Collision code, transparency, two-sided and faceted are plain panel
# properties: the importer shows the file's values in them and records what it
# showed ('bes_collision_ui_imported', 'bes_render_ui_imported'); the exporter
# writes the stored file values until the user changes the panel. So unknown
# transparency values and non-standard collision bytes survive a roundtrip.
#
# The properties below are bound to the material's custom properties instead
# (the importer stores them, the exporter reads them), so the panel shows an
# imported material's values and edits are exported.

def _material_prop(key, default):
    """get/set for a property backed by the material's custom property `key`."""
    def get(self):
        try:
            return type(default)(self.id_data.get(key, default))
        except (TypeError, ValueError):
            return default

    def set(self, value):
        self.id_data[key] = value

    return {'get': get, 'set': set}


def _material_color(key, default):
    """get/set for an RGB colour stored in the material's custom property `key`."""
    def get(self):
        try:
            return tuple(self.id_data.get(key, default))[:3]
        except TypeError:
            return default

    def set(self, value):
        self.id_data[key] = list(value)

    return {'get': get, 'set': set}


_MATERIAL_TYPE_VALUES = {'standard': 0, 'pteromat': 1, 'pterolayer': 2}


def _get_material_type(self):
    # The exporter writes a PteroMat by default, an imported PteroLayer as a
    # PteroLayer, and 'standard' as a Standard material
    return _MATERIAL_TYPE_VALUES.get(self.id_data.get('bes_material_type', 'pteromat'), 1)


def _set_material_type(self, value):
    self.id_data['bes_material_type'] = {v: k for k, v in _MATERIAL_TYPE_VALUES.items()}.get(value, 'pteromat')


def _get_diffuse_color(self):
    mat = self.id_data
    if 'bes_mat_diffuse' in mat:
        return tuple(mat['bes_mat_diffuse'])[:3]
    # Without a stored colour the exporter uses the Principled BSDF's Base Color
    if mat.node_tree:
        for node in mat.node_tree.nodes:
            if node.type == 'BSDF_PRINCIPLED' and 'Base Color' in node.inputs:
                return tuple(node.inputs['Base Color'].default_value)[:3]
    return (0.8, 0.8, 0.8)


def _set_diffuse_color(self, value):
    self.id_data['bes_mat_diffuse'] = list(value)


class BESMaterialProperties(bpy.types.PropertyGroup):
    """BES-specific material properties."""

    material_type: EnumProperty(
        name="Type",
        description="BES material type",
        items=[
            ('standard', 'Standard', 'Standard 3DS Max material', 0),
            ('pteromat', 'PteroMat', 'Ptero-Engine material with game-specific properties', 1),
            ('pterolayer', 'PteroLayer', 'Imported PteroLayer material, written back as imported', 2),
        ],
        get=_get_material_type,
        set=_set_material_type,
    )

    collision_material: EnumProperty(
        name="Collision Material",
        description="Surface type for physics and sound effects",
        items=COLLISION_ENUM_ITEMS,
    )

    transparency_type: EnumProperty(
        name="Transparency",
        description="Transparency rendering mode",
        items=TRANSPARENCY_ITEMS,
        default='0'
    )

    two_sided: BoolProperty(
        name="Two Sided",
        description="Render both sides of faces",
        default=False
    )

    faceted: BoolProperty(
        name="Faceted",
        description="Use flat shading (no smooth normals)",
        default=False
    )

    # Colors (only the PteroLayer and Standard chunks have colour fields)
    diffuse_color: FloatVectorProperty(
        name="Diffuse",
        description="Diffuse color",
        subtype='COLOR',
        size=3,
        min=0.0, max=1.0,
        get=_get_diffuse_color,
        set=_set_diffuse_color,
    )

    ambient_color: FloatVectorProperty(
        name="Ambient",
        description="Ambient color",
        subtype='COLOR',
        size=3,
        min=0.0, max=1.0,
        **_material_color('bes_mat_ambient', (0.2, 0.2, 0.2)),
    )

    specular_color: FloatVectorProperty(
        name="Specular",
        description="Specular highlight color",
        subtype='COLOR',
        size=3,
        min=0.0, max=1.0,
        **_material_color('bes_mat_specular', (1.0, 1.0, 1.0)),
    )

    opacity: IntProperty(
        name="Opacity",
        description="Material opacity (0-100)",
        min=0, max=100,
        **_material_prop('bes_mat_opacity', 100),
    )

    glossiness: IntProperty(
        name="Glossiness",
        description="Specular glossiness (0-100)",
        min=0, max=100,
        **_material_prop('bes_mat_glossiness', 0),
    )

    # Vegetation
    grass_type: StringProperty(
        name="Grass Type",
        description="Vegetation grass type code",
        maxlen=2,
        **_material_prop('bes_grass_type', ''),
    )

    grow_type: StringProperty(
        name="Grow Type",
        description="Vegetation grow type code",
        maxlen=2,
        **_material_prop('bes_grow_type', ''),
    )

    # LightMap: the PteroMat's baked-light slot
    lightmap: StringProperty(
        name="LightMap",
        description="File name of a baked light texture laid over the textures (e.g. lm_room.bmp). Empty: "
                    "no lightmap set in Blender (an imported material keeps its own). Its faces use the UV "
                    "map named below",
        **_material_prop('bes_lightmap', ''),
    )

    lightmap_engine_lights: BoolProperty(
        name="Apply Engine Lights",
        description="Write the slot 'LightMap Engine Lights' (MLM, shader +32), which the game draws "
                    "multiplied with its own vertex light. Off writes plain 'LightMap' (shader +1)",
        **_material_prop('bes_lightmap_engine_lights', True),
    )

    lightmap_uv: StringProperty(
        name="LightMap UV",
        description="UV map the lightmap is laid out in (the textures keep the main one)",
        **_material_prop('bes_lightmap_uv', 'LightMap'),
    )

    lightmap_no_mipmap: BoolProperty(
        name="No Mipmaps",
        description="Coordinate bit 0x10: the game loads the lightmap without mipmaps",
        **_material_prop('bes_lightmap_no_mipmap', False),
    )

    # Extra PteroMat texture layers (the exporter's _add_layers). Only the
    # combinations the game has a shader for are drawn: see the Texture
    # Layers panel and the validation.
    diffuse_no_mipmap: BoolProperty(
        name="Diffuse No Mipmaps",
        description="Coordinate bit 0x10 for a diffuse texture taken from the nodes: no mipmaps",
        **_material_prop('bes_diffuse_no_mipmap', False),
    )

    multi: StringProperty(
        name="Multitexture",
        description="Diffuse #2 (dif2, shader +2): texture multiplied over the diffuse, usually one large "
                    "picture over the whole area. Empty: none set in Blender",
        **_material_prop('bes_multi', ''),
    )

    multi_uv: StringProperty(
        name="Multitexture UV",
        description="UV map of the Multitexture",
        **_material_prop('bes_multi_uv', 'Multi'),
    )

    multi_no_mipmap: BoolProperty(
        name="No Mipmaps",
        description="Coordinate bit 0x10: load the Multitexture without mipmaps",
        **_material_prop('bes_multi_no_mipmap', False),
    )

    overlay: StringProperty(
        name="Overlay",
        description="Overlay (shader +16): texture with alpha laid over the others. Empty: none set in Blender",
        **_material_prop('bes_overlay', ''),
    )

    overlay_uv: StringProperty(
        name="Overlay UV",
        description="UV map of the Overlay",
        **_material_prop('bes_overlay_uv', 'Overlay'),
    )

    overlay_multi: BoolProperty(
        name="Overlay Multitexture",
        description="Write the Overlay as overlay multitexture (flag 0x800000, shader +64 instead of +16; "
                    "needs the Multitexture: shaders 66 and 67)",
        **_material_prop('bes_overlay_multi', False),
    )

    overlay_no_mipmap: BoolProperty(
        name="No Mipmaps",
        description="Coordinate bit 0x10: load the Overlay without mipmaps",
        **_material_prop('bes_overlay_no_mipmap', False),
    )

    env1: StringProperty(
        name="Environment #1",
        description="Environment #1 (shader +4): reflection map, alone or with a LightMap. Empty: none set "
                    "in Blender",
        **_material_prop('bes_env1', ''),
    )

    env1_no_mipmap: BoolProperty(
        name="No Mipmaps",
        description="Coordinate bit 0x10: load Environment #1 without mipmaps",
        **_material_prop('bes_env1_no_mipmap', False),
    )

    env2: StringProperty(
        name="Environment #2",
        description="Environment #2 (shader 8): reflection map, only with the diffuse alone. Empty: none set "
                    "in Blender",
        **_material_prop('bes_env2', ''),
    )

    env2_no_mipmap: BoolProperty(
        name="No Mipmaps",
        description="Coordinate bit 0x10: load Environment #2 without mipmaps",
        **_material_prop('bes_env2_no_mipmap', False),
    )


# '1' (Automatic) writes no Phy_colshp/Phy_misshp line, as the original 3ds Max
# exporter does when physics is not set: most game files (about 4 in 5 of a
# sample of 400) have no such line, and those that do always have both. The
# engine then builds the collision from the faces' collision materials (or a
# linked ^K object). Writing a line makes the object a physics object.
AUTOMATIC_SHAPE_DESCRIPTION = 'No line written: collision from the collision material, as 3ds Max exports'


class BESObjectProperties(bpy.types.PropertyGroup):
    """BES-specific object properties."""

    # LOD Settings
    is_lod: BoolProperty(
        name="Is LOD Object",
        description="This object is part of LOD system",
        default=False
    )

    lod_distance: FloatProperty(
        name="LOD Distance",
        description="Distance at which this LOD level activates (-1 = hide last LOD)",
        min=-1.0,
        default=100.0,
        unit='LENGTH'
    )

    last_lod_alpha: BoolProperty(
        name="Last LOD Alpha Fade",
        description="Fade out the last LOD level with alpha",
        default=False
    )

    alpha_mult: FloatProperty(
        name="Alpha Multiplier",
        description="Alpha multiplier for LOD fading",
        min=0.0, max=1.0,
        default=0.8
    )

    # Wobble Animation
    has_wobble: BoolProperty(
        name="Has Wobble",
        description="Enable wobble animation",
        default=False
    )

    wobble_angle: FloatVectorProperty(
        name="Wobble Angle",
        description="Wobble rotation angles (X, Y, Z)",
        size=3,
        default=(0.0, 0.0, 0.0)
    )

    wobble_speed: FloatVectorProperty(
        name="Wobble Speed",
        description="Wobble animation speeds (X, Y, Z)",
        size=3,
        default=(1.0, 1.0, 1.0)
    )

    # Lighting
    has_lighting: BoolProperty(
        name="Custom Lighting",
        description="Use custom lighting settings",
        default=False
    )

    light_ambient_mult: FloatProperty(
        name="Ambient Multiplier",
        description="Ambient light multiplier",
        min=0.0, max=99.0,
        default=1.0
    )

    light_direct_mult: FloatProperty(
        name="Direct Multiplier",
        description="Direct light multiplier",
        min=0.0, max=99.0,
        default=1.0
    )

    light_color: FloatVectorProperty(
        name="Light Color",
        description="Custom light color tint",
        subtype='COLOR',
        size=3,
        min=0.0, max=1.0,
        default=(1.0, 1.0, 1.0)
    )

    # Physics / Collision
    phy_wp_obstacle: BoolProperty(
        name="Waypoint Obstacle",
        description="Object is an obstacle for AI waypoints",
        default=False
    )

    phy_default_mat: StringProperty(
        name="Default Surface",
        description="Default collision material for this object",
        maxlen=2,
        default="- "
    )

    phy_col_shape: EnumProperty(
        name="Player Collision",
        description="Collision shape for player/AI",
        items=[
            ('1', 'Automatic', AUTOMATIC_SHAPE_DESCRIPTION),
            ('2', 'Linked', 'Use linked collision mesh'),
            ('3', 'Bounding Box', 'Use bounding box'),
            ('4', 'Render Faces', 'Use render mesh faces'),
            ('5', 'Bounding Sphere', 'Use bounding sphere'),
            ('6', 'Crazy Bounding Sphere', 'Extended bounding sphere (Phy_colshp=4; the game sets shape flag 4)'),
            ('7', 'Point', 'Single point collision'),
            ('8', 'Crazy Point', 'Extended point collision (Phy_colshp=6; the game sets shape flag 4)'),
        ],
        default='1'
    )

    phy_mis_shape: EnumProperty(
        name="Missile Collision",
        description="Collision shape for projectiles",
        items=[
            ('1', 'Automatic', AUTOMATIC_SHAPE_DESCRIPTION),
            ('2', 'Linked', 'Use linked collision mesh'),
            ('3', 'Bounding Box', 'Use bounding box'),
            ('4', 'Render Faces', 'Use render mesh faces'),
            ('5', 'Bounding Sphere', 'Use bounding sphere'),
        ],
        default='1'
    )

    # Physics 2 - Dynamic objects
    phy_weight: FloatProperty(
        name="Weight",
        description="Object weight in kg",
        min=0.0, max=65535.0,
        default=0.0
    )

    phy_collide: BoolProperty(
        name="Collide with PC/NPC",
        description="Object collides with player and NPCs",
        default=False
    )

    phy_acceptforce: BoolProperty(
        name="Accept Force",
        description="Object accepts force from player and NPCs",
        default=False
    )

    phy_trash: BoolProperty(
        name="Trash",
        description="Don't collide with other trash objects",
        default=False
    )

    phy_synchronize: BoolProperty(
        name="Synchronize",
        description="Synchronize object state via network",
        default=False
    )

    phy_sound: EnumProperty(
        name="Sound",
        description="Sound group for collision",
        items=[
            ('0', 'None', 'No sound'),
            ('1', 'Wood', 'Wood impact sound'),
            ('2', 'Metal', 'Metal impact sound'),
            ('3', 'Glass', 'Glass impact sound'),
            ('4', 'Stone', 'Stone impact sound'),
        ],
        default='0'
    )

    # Doors
    has_door: BoolProperty(
        name="Is Door",
        description="Object is a door or movable physics object",
        default=False
    )

    door_type: EnumProperty(
        name="Door Type",
        description="Type of door movement",
        items=[
            ('0', 'Pivoted', 'Door rotates around pivot'),
            ('1', 'Sliding', 'Door slides linearly'),
        ],
        default='0'
    )

    door_angle: FloatProperty(
        name="Angle/Distance",
        description="Rotation angle (degrees) or slide distance",
        min=-65535.0, max=65535.0,
        default=90.0
    )

    door_friction: FloatProperty(
        name="Friction",
        description="Door friction in Newtons",
        min=0.0, max=65535.0,
        default=0.0
    )

    door_affect_portal: BoolProperty(
        name="Affect Portal",
        description="Door opening affects connected portal",
        default=False
    )

    door_locked: BoolProperty(
        name="Locked",
        description="Door is locked by default",
        default=False
    )

    door_sound: EnumProperty(
        name="Sound Group",
        description="Sound group for door",
        items=[
            ('0', 'None', 'No sound'),
            ('1', 'Wood Door', 'Wooden door sounds'),
            ('2', 'Metal Door', 'Metal door sounds'),
            ('3', 'Gate', 'Gate sounds'),
        ],
        default='0'
    )

    # Glass
    glass_type: EnumProperty(
        name="Glass Type",
        description="Glass object type",
        items=[
            ('0', 'None', 'Not a glass object'),
            ('1', 'Glass', 'Breakable glass'),
            ('2', 'Glass Dummy', 'Glass helper object'),
        ],
        default='0'
    )

    glass_dont_rotate: BoolProperty(
        name="Don't Rotate",
        description="Don't rotate glass fragments when broken",
        default=False
    )

    glass_dont_mirror: BoolProperty(
        name="Don't Mirror",
        description="Don't mirror glass fragments when broken",
        default=False
    )

    # Ladder
    ladder_type: EnumProperty(
        name="Ladder Type",
        description="Ladder upper exit direction",
        items=[
            ('0', 'None', 'Not a ladder'),
            ('1', 'Upper Exit Forward', 'Exit forward at top'),
            ('2', 'Upper Exit Backward', 'Exit backward at top'),
        ],
        default='0'
    )

    # Sector / Portal
    sector_type: EnumProperty(
        name="Sector Type",
        description="Sector/visibility type",
        items=[
            ('0', 'None', 'Not a sector object'),
            ('1', 'Sector', 'Visibility sector'),
            ('2', 'Occluder', 'Occlusion culling occluder'),
            ('3', 'Portal', 'Portal between sectors'),
        ],
        default='0'
    )

    portal_max_dist: FloatProperty(
        name="Max Active Distance",
        description="Maximum distance at which portal is active",
        min=0.0,
        default=1000.0,
        unit='LENGTH'
    )

    portal_half_dist: FloatProperty(
        name="Half Open Distance",
        description="Distance at which portal is half open",
        min=0.0,
        default=500.0,
        unit='LENGTH'
    )

    portal_fade_dist: FloatProperty(
        name="Fade Start Distance",
        description="Distance at which portal starts to fade",
        min=0.0,
        default=800.0,
        unit='LENGTH'
    )

    portal_angle: FloatProperty(
        name="Marginal Angle",
        description="Not written: the game reads Portal as 3 distances and a colour (fffiii); kept from "
                    "older 7-value data",
        min=0.0, max=90.0,
        default=45.0,
        subtype='ANGLE'
    )

    portal_color: FloatVectorProperty(
        name="Portal Color",
        description="Debug color for portal visualization",
        subtype='COLOR',
        size=3,
        min=0.0, max=1.0,
        default=(0.0, 1.0, 0.0)
    )

    # Physics status / inertia (logs.dll FUN_10005f70)
    phy_status: EnumProperty(
        name="Physics Status",
        description="Phy_status: the game only reads 1, 2 and 3 (physics flags 0x2, 0x1, 0x1|0x10)",
        items=[
            ('0', 'Not Set', 'No Phy_status line'),
            ('1', '1', 'Phy_status=1 (physics flag 0x2)'),
            ('2', '2', 'Phy_status=2 (physics flag 0x1)'),
            ('3', '3', 'Phy_status=3 (physics flags 0x1 and 0x10)'),
        ],
        default='0'
    )

    phy_moment: FloatProperty(
        name="Moment",
        description="Phy_moment: moment of inertia (0 = not written)",
        min=0.0,
        default=0.0
    )

    phy_density: FloatProperty(
        name="Density",
        description="Phy_density (0 = not written)",
        min=0.0,
        default=0.0
    )

    # LOD fade / clip distance
    dol: FloatProperty(
        name="Dol",
        description="Dol: distance of the LOD fade (the game squares it; 0 = not written)",
        min=0.0,
        default=0.0,
        unit='LENGTH'
    )

    dol_no_alpha: BoolProperty(
        name="Dol No Alpha",
        description="DolNoAlpha=1: no alpha fade at the Dol distance",
        default=False
    )

    clip_dist: FloatProperty(
        name="Clip Distance",
        description="ClipDist: distance beyond which the object is not drawn (0 = not written)",
        min=0.0,
        default=0.0,
        unit='LENGTH'
    )

    # Texture animation (logs.dll FUN_10006c50; texture layer 0-2)
    tex_move: BoolProperty(
        name="Texture Move",
        description="TexMove=layer,du,dv: scroll a texture layer's UVs",
        default=False
    )

    tex_move_layer: EnumProperty(
        name="Layer",
        description="Texture layer the TexMove applies to",
        items=[('0', '0', 'First texture layer'), ('1', '1', 'Second texture layer'),
               ('2', '2', 'Third texture layer')],
        default='0'
    )

    tex_move_speed: FloatVectorProperty(
        name="Speed (du, dv)",
        description="UV change per second",
        size=2,
        default=(0.0, 0.0)
    )

    tex_ping: BoolProperty(
        name="Texture Ping-Pong",
        description="TexPing=layer,uSpd,uMin,uMax,uLoop,vSpd,vMin,vMax,vLoop: move a texture layer's UVs "
                    "back and forth",
        default=False
    )

    tex_ping_layer: EnumProperty(
        name="Layer",
        description="Texture layer the TexPing applies to",
        items=[('0', '0', 'First texture layer'), ('1', '1', 'Second texture layer'),
               ('2', '2', 'Third texture layer')],
        default='0'
    )

    tex_ping_u: FloatVectorProperty(
        name="U (speed, min, max)",
        size=3,
        default=(0.0, 0.0, 0.0)
    )

    tex_ping_u_loop: IntProperty(
        name="U Loop",
        default=0
    )

    tex_ping_v: FloatVectorProperty(
        name="V (speed, min, max)",
        size=3,
        default=(0.0, 0.0, 0.0)
    )

    tex_ping_v_loop: IntProperty(
        name="V Loop",
        default=0
    )

    bar_anim: BoolProperty(
        name="BarAnim",
        description="BarAnim=int,int",
        default=False
    )

    bar_anim_values: IntVectorProperty(
        name="BarAnim Values",
        size=2,
        default=(0, 0)
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Material Panels
# ═══════════════════════════════════════════════════════════════════════════════

class BES_PT_material_main(bpy.types.Panel):
    """Main BES Material Panel"""
    bl_label = "BES Material"
    bl_idname = "BES_PT_material_main"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"

    @classmethod
    def poll(cls, context):
        return context.material is not None

    def draw(self, context):
        layout = self.layout
        mat = context.material

        # Check for BES properties
        if not hasattr(mat, 'bes'):
            layout.label(text="Enable BES properties below", icon='INFO')
            layout.operator("bes.init_material", text="Initialize BES Material", icon='ADD')
            return

        bes = mat.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        # Material Type
        layout.prop(bes, "material_type")
        if bes.material_type == 'standard':
            layout.label(text="Only PteroMat exports the settings below", icon='INFO')


class BES_PT_material_surface(bpy.types.Panel):
    """BES Material Surface Properties"""
    bl_label = "Surface"
    bl_idname = "BES_PT_material_surface"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_parent_id = "BES_PT_material_main"

    @classmethod
    def poll(cls, context):
        return context.material is not None and hasattr(context.material, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.material.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        # Collision Material with category info
        col = layout.column()
        col.prop(bes, "collision_material")

        # Show surface type info
        if bes.collision_material in COLLISION_MATERIALS:
            mat_info = COLLISION_MATERIALS[bes.collision_material]
            box = layout.box()
            row = box.row()
            row.label(text=f"Surface: {mat_info[1]}", icon='PHYSICS')
            if mat_info[2]:
                row = box.row()
                row.label(text=f"Flags: {', '.join(mat_info[2])}", icon='MODIFIER')


class BES_PT_material_rendering(bpy.types.Panel):
    """BES Material Rendering Properties"""
    bl_label = "Rendering"
    bl_idname = "BES_PT_material_rendering"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_parent_id = "BES_PT_material_main"

    @classmethod
    def poll(cls, context):
        return context.material is not None and hasattr(context.material, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.material.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(bes, "transparency_type")
        stored = context.material.get('bes_transparency_type')
        imported = context.material.get('bes_render_ui_imported')
        if (stored is not None and imported is not None and int(bes.transparency_type) == int(imported[0])
                and int(stored) not in TRANSPARENCY_UI_VALUES):
            layout.label(text=f"File value 0x{int(stored):X} is kept unless changed", icon='INFO')

        row = layout.row(heading="Options")
        row.prop(bes, "two_sided")
        row.prop(bes, "faceted")


class BES_PT_material_colors(bpy.types.Panel):
    """BES Material Colors"""
    bl_label = "Colors"
    bl_idname = "BES_PT_material_colors"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_parent_id = "BES_PT_material_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.material is not None and hasattr(context.material, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.material.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        # The PteroMat chunk has no colour, opacity or glossiness fields (only
        # PteroLayer and Standard have them), so a PteroMat does not store these
        if bes.material_type == 'pteromat':
            layout.label(text="Not stored in PteroMat files", icon='INFO')
        layout.prop(bes, "diffuse_color")
        layout.prop(bes, "ambient_color")
        layout.prop(bes, "specular_color")
        layout.separator()
        layout.prop(bes, "opacity")
        layout.prop(bes, "glossiness")


class BES_PT_material_vegetation(bpy.types.Panel):
    """BES Material Vegetation Properties"""
    bl_label = "Vegetation"
    bl_idname = "BES_PT_material_vegetation"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_parent_id = "BES_PT_material_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.material is not None and hasattr(context.material, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.material.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(bes, "grass_type")
        layout.prop(bes, "grow_type")


class BES_PT_material_lightmap(bpy.types.Panel):
    """BES Material LightMap"""
    bl_label = "LightMap"
    bl_idname = "BES_PT_material_lightmap"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_parent_id = "BES_PT_material_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        mat = context.material
        return mat is not None and hasattr(mat, 'bes') and mat.bes.material_type == 'pteromat'

    def draw(self, context):
        layout = self.layout
        mat = context.material
        bes = mat.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        imported = _imported_lightmap(mat)
        if imported and not bes.lightmap:
            layout.label(text=f"Imported: {imported}", icon='IMAGE_DATA')
        layout.prop(bes, "lightmap")
        col = layout.column()
        col.active = bool(bes.lightmap)
        col.prop(bes, "lightmap_uv")
        col.prop(bes, "lightmap_engine_lights")
        col.prop(bes, "lightmap_no_mipmap")


class BES_PT_material_layers(bpy.types.Panel):
    """PteroMat texture layers (Multitexture, Overlay, environment maps)"""
    bl_label = "Texture Layers"
    bl_idname = "BES_PT_material_layers"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_parent_id = "BES_PT_material_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        mat = context.material
        return mat is not None and hasattr(mat, 'bes') and mat.bes.material_type == 'pteromat'

    def draw(self, context):
        layout = self.layout
        mat = context.material
        bes = mat.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        shader = _material_shader_id(mat)
        if shader is not None:
            from ..core.shader_ids import describe_shader, is_shipped
            ok = is_shipped(shader)
            layout.label(text=f"Shader {describe_shader(shader)}" + ("" if ok else ": no game shader"),
                         icon='CHECKMARK' if ok else 'ERROR')

        layout.prop(bes, "diffuse_no_mipmap")
        for key, uv, extra in (("multi", "multi_uv", None), ("overlay", "overlay_uv", "overlay_multi"),
                               ("env1", None, None), ("env2", None, None)):
            box = layout.box()
            box.prop(bes, key)
            col = box.column()
            col.active = bool(getattr(bes, key))
            if uv:
                col.prop(bes, uv)
            if extra:
                col.prop(bes, extra)
            col.prop(bes, key + "_no_mipmap")


def _material_shader_id(mat):
    """Shader ID the exporter would write for a material, or None."""
    try:
        from ..utils.validation import material_shader_id
        return material_shader_id(mat)
    except Exception:
        return None


def _imported_lightmap(mat) -> str:
    """File name of the lightmap an imported PteroMat came with, or ''."""
    import json
    try:
        names = json.loads(mat.get('bes_texture_names', '{}'))
    except (ValueError, TypeError):
        return ''
    return names.get('lightmap_engine') or names.get('lightmap') or ''


# ═══════════════════════════════════════════════════════════════════════════════
# Object Panels
# ═══════════════════════════════════════════════════════════════════════════════

class BES_PT_object_main(bpy.types.Panel):
    """Main BES Object Panel"""
    bl_label = "BES Properties"
    bl_idname = "BES_PT_object_main"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def draw(self, context):
        layout = self.layout
        obj = context.object

        if not hasattr(obj, 'bes'):
            layout.label(text="Enable BES properties below", icon='INFO')
            layout.operator("bes.init_object", text="Initialize BES Object", icon='ADD')
            return

        # Just a header, sub-panels show the actual properties
        layout.label(text="Configure BES-specific properties in the panels below", icon='PREFERENCES')


class BES_PT_user_properties(bpy.types.Panel):
    """BES User Defined Properties Panel - displays raw properties like 3ds Max"""
    bl_label = "User Defined Properties"
    bl_idname = "BES_PT_user_properties"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def draw(self, context):
        layout = self.layout
        obj = context.object

        # Sync buttons row
        row = layout.row(align=True)
        row.operator("bes.sync_props_to_ui", text="", icon='IMPORT')
        row.operator("bes.sync_ui_to_props", text="", icon='EXPORT')
        row.operator("bes.acquire_properties", text="", icon='PASTEDOWN')
        row.operator("bes.clear_properties", text="", icon='X')

        # Get raw User Defined Properties text
        props_text = obj.get('bes_user_properties', '')

        if props_text:
            box = layout.box()
            for line in props_text.split('\n'):
                line = line.strip()
                if line:
                    # Highlight key=value format
                    if '=' in line:
                        key, val = line.split('=', 1)
                        row = box.row()
                        row.label(text=f"{key}=")
                        row.label(text=val)
                    else:
                        box.label(text=line)
        else:
            layout.label(text="(no properties)", icon='INFO')


class BES_PT_object_wobble(bpy.types.Panel):
    """BES Wobble Animation Panel"""
    bl_label = "Wobble Animation"
    bl_idname = "BES_PT_object_wobble"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw_header(self, context):
        self.layout.prop(context.object.bes, "has_wobble", text="")

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.active = bes.has_wobble

        col = layout.column(align=True)
        col.prop(bes, "wobble_angle", text="Angle")

        col = layout.column(align=True)
        col.prop(bes, "wobble_speed", text="Speed")


class BES_PT_object_lighting(bpy.types.Panel):
    """BES Custom Lighting Panel"""
    bl_label = "Custom Lighting"
    bl_idname = "BES_PT_object_lighting"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw_header(self, context):
        self.layout.prop(context.object.bes, "has_lighting", text="")

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.active = bes.has_lighting

        layout.prop(bes, "light_ambient_mult")
        layout.prop(bes, "light_direct_mult")
        layout.prop(bes, "light_color")


class BES_PT_object_physics(bpy.types.Panel):
    """BES Physics / Collision Panel"""
    bl_label = "Physics & Collision"
    bl_idname = "BES_PT_object_physics"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        # Collision shapes
        layout.label(text="Collision Shapes:", icon='MOD_PHYSICS')
        layout.prop(bes, "phy_default_mat")
        layout.prop(bes, "phy_col_shape")
        layout.prop(bes, "phy_mis_shape")
        layout.prop(bes, "phy_wp_obstacle")

        layout.separator()

        # Dynamic physics
        layout.label(text="Dynamic Physics:", icon='RIGID_BODY')
        layout.prop(bes, "phy_status")
        layout.prop(bes, "phy_weight")
        layout.prop(bes, "phy_moment")
        layout.prop(bes, "phy_density")
        layout.prop(bes, "phy_collide")
        layout.prop(bes, "phy_acceptforce")
        layout.prop(bes, "phy_trash")
        layout.prop(bes, "phy_synchronize")
        layout.prop(bes, "phy_sound")


class BES_PT_object_doors(bpy.types.Panel):
    """BES Doors Panel"""
    bl_label = "Doors"
    bl_idname = "BES_PT_object_doors"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw_header(self, context):
        self.layout.prop(context.object.bes, "has_door", text="")

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.active = bes.has_door

        layout.prop(bes, "door_type")

        # Change label based on door type
        if bes.door_type == '0':  # Pivoted
            layout.prop(bes, "door_angle", text="Angle (degrees)")
        else:  # Sliding
            layout.prop(bes, "door_angle", text="Distance")

        layout.prop(bes, "door_friction")
        layout.separator()
        layout.prop(bes, "door_affect_portal")
        layout.prop(bes, "door_locked")
        layout.separator()
        layout.prop(bes, "door_sound")


class BES_PT_object_glass(bpy.types.Panel):
    """BES Glass Panel"""
    bl_label = "Glass"
    bl_idname = "BES_PT_object_glass"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(bes, "glass_type")

        # Only show options if glass is enabled
        if bes.glass_type != '0':
            layout.separator()
            layout.prop(bes, "glass_dont_rotate")
            layout.prop(bes, "glass_dont_mirror")


class BES_PT_object_sector(bpy.types.Panel):
    """BES Sector / Visibility Panel"""
    bl_label = "Sector & Visibility"
    bl_idname = "BES_PT_object_sector"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(bes, "sector_type")

        # Show portal properties when Portal type is selected
        if bes.sector_type == '3':  # Portal
            layout.separator()
            layout.label(text="Portal Properties:", icon='EMPTY_ARROWS')
            layout.prop(bes, "portal_max_dist")
            layout.prop(bes, "portal_half_dist")
            layout.prop(bes, "portal_fade_dist")
            layout.prop(bes, "portal_color")


class BES_PT_object_lod(bpy.types.Panel):
    """BES LOD (Level of Detail) Panel"""
    bl_label = "LOD (Level of Detail)"
    bl_idname = "BES_PT_object_lod"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw_header(self, context):
        self.layout.prop(context.object.bes, "is_lod", text="")

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.active = bes.is_lod

        layout.prop(bes, "lod_distance")
        layout.separator()
        layout.prop(bes, "last_lod_alpha")

        # Show alpha mult only when last_lod_alpha is enabled
        if bes.last_lod_alpha:
            layout.prop(bes, "alpha_mult")


class BES_PT_object_distances(bpy.types.Panel):
    """BES fade and clip distances (Dol, DolNoAlpha, ClipDist)"""
    bl_label = "Fade & Clip Distance"
    bl_idname = "BES_PT_object_distances"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop(bes, "dol")
        layout.prop(bes, "dol_no_alpha")
        layout.prop(bes, "clip_dist")


class BES_PT_object_texanim(bpy.types.Panel):
    """BES texture animation (TexMove, TexPing, BarAnim)"""
    bl_label = "Texture Animation"
    bl_idname = "BES_PT_object_texanim"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(bes, "tex_move")
        col = layout.column()
        col.active = bes.tex_move
        col.prop(bes, "tex_move_layer")
        col.prop(bes, "tex_move_speed")

        layout.separator()
        layout.prop(bes, "tex_ping")
        col = layout.column()
        col.active = bes.tex_ping
        col.prop(bes, "tex_ping_layer")
        col.prop(bes, "tex_ping_u")
        col.prop(bes, "tex_ping_u_loop")
        col.prop(bes, "tex_ping_v")
        col.prop(bes, "tex_ping_v_loop")

        layout.separator()
        layout.prop(bes, "bar_anim")
        col = layout.column()
        col.active = bes.bar_anim
        col.prop(bes, "bar_anim_values")


class BES_PT_object_ladder(bpy.types.Panel):
    """BES Ladder Panel"""
    bl_label = "Ladder"
    bl_idname = "BES_PT_object_ladder"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "BES_PT_object_main"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def draw(self, context):
        layout = self.layout
        bes = context.object.bes
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(bes, "ladder_type")

        # Show info when ladder is enabled
        if bes.ladder_type != '0':
            box = layout.box()
            if bes.ladder_type == '1':
                box.label(text="Player exits forward at top", icon='TRIA_UP')
            else:
                box.label(text="Player exits backward at top", icon='TRIA_DOWN')


# ═══════════════════════════════════════════════════════════════════════════════
# Operators
# ═══════════════════════════════════════════════════════════════════════════════

class BES_OT_init_material(bpy.types.Operator):
    """Initialize BES properties on material"""
    bl_idname = "bes.init_material"
    bl_label = "Initialize BES Material"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.material is not None

    def execute(self, context):
        # Properties are automatically initialized when accessed
        # Just trigger access to ensure they exist
        _ = context.material.bes.material_type
        self.report({'INFO'}, f"BES properties initialized for {context.material.name}")
        return {'FINISHED'}


class BES_OT_init_object(bpy.types.Operator):
    """Initialize BES properties on object"""
    bl_idname = "bes.init_object"
    bl_label = "Initialize BES Object"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def execute(self, context):
        # Properties are automatically initialized when accessed
        _ = context.object.bes.is_lod
        self.report({'INFO'}, f"BES properties initialized for {context.object.name}")
        return {'FINISHED'}


class BES_OT_assign_collision_material(bpy.types.Operator):
    """Assign collision material to selected objects' materials"""
    bl_idname = "bes.assign_collision_material"
    bl_label = "Assign Collision Material"
    bl_options = {'REGISTER', 'UNDO'}

    collision_code: StringProperty(
        name="Code",
        description="2-character collision material code",
        maxlen=2,
        default="- "
    )

    @classmethod
    def poll(cls, context):
        return context.selected_objects

    def execute(self, context):
        count = 0
        for obj in context.selected_objects:
            if obj.type == 'MESH' and obj.data.materials:
                for mat in obj.data.materials:
                    if mat and hasattr(mat, 'bes'):
                        mat.bes.collision_material = self.collision_code
                        count += 1

        self.report({'INFO'}, f"Assigned {self.collision_code} to {count} materials")
        return {'FINISHED'}


class BES_OT_sync_props_to_ui(bpy.types.Operator):
    """Load properties from raw text into UI panels"""
    bl_idname = "bes.sync_props_to_ui"
    bl_label = "Sync Properties to UI"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def execute(self, context):
        from ..properties import parse_user_properties, apply_properties_to_object

        obj = context.object
        raw_text = obj.get('bes_user_properties', '')

        if not raw_text:
            self.report({'INFO'}, "No properties to sync")
            return {'CANCELLED'}

        # Parse and apply
        props = parse_user_properties(raw_text)
        apply_properties_to_object(obj, props)

        self.report({'INFO'}, f"Synced {len(props)} properties to UI")
        return {'FINISHED'}


class BES_OT_sync_ui_to_props(bpy.types.Operator):
    """Write UI values to raw properties text"""
    bl_idname = "bes.sync_ui_to_props"
    bl_label = "Sync UI to Properties"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hasattr(context.object, 'bes')

    def execute(self, context):
        from ..properties import read_properties_from_object, serialize_user_properties

        obj = context.object

        # Read from UI and serialize
        props = read_properties_from_object(obj)
        raw_text = serialize_user_properties(props)

        # Store in custom property
        obj['bes_user_properties'] = raw_text

        self.report({'INFO'}, f"Synced UI to properties ({len(props)} keys)")
        return {'FINISHED'}


class BES_OT_acquire_properties(bpy.types.Operator):
    """Copy properties from another object"""
    bl_idname = "bes.acquire_properties"
    bl_label = "Acquire Properties"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and len(context.selected_objects) >= 2

    def execute(self, context):
        from ..properties import parse_user_properties, apply_properties_to_object

        target = context.object
        # Find source (first selected that isn't the active)
        source = None
        for obj in context.selected_objects:
            if obj != target:
                source = obj
                break

        if not source:
            self.report({'WARNING'}, "Select a source object")
            return {'CANCELLED'}

        # Copy raw properties
        raw_text = source.get('bes_user_properties', '')
        if raw_text:
            target['bes_user_properties'] = raw_text

            # Also apply to UI
            props = parse_user_properties(raw_text)
            apply_properties_to_object(target, props)

            self.report({'INFO'}, f"Acquired properties from {source.name}")
        else:
            self.report({'INFO'}, f"No properties on {source.name}")

        return {'FINISHED'}


class BES_OT_clear_properties(bpy.types.Operator):
    """Clear all BES properties"""
    bl_idname = "bes.clear_properties"
    bl_label = "Clear Properties"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def execute(self, context):
        obj = context.object

        # Clear raw text
        if 'bes_user_properties' in obj:
            del obj['bes_user_properties']

        # Reset PropertyGroup to defaults if it exists
        if hasattr(obj, 'bes'):
            bes = obj.bes
            bes.has_wobble = False
            bes.has_lighting = False
            bes.has_door = False
            bes.is_lod = False
            bes.glass_type = '0'
            bes.sector_type = '0'
            bes.ladder_type = '0'
            bes.phy_wp_obstacle = False
            bes.phy_collide = False
            bes.phy_acceptforce = False
            bes.phy_trash = False
            bes.phy_synchronize = False

        self.report({'INFO'}, "Properties cleared")
        return {'FINISHED'}


class BES_OT_validate_scene(bpy.types.Operator):
    """Validate scene for BES export"""
    bl_idname = "bes.validate_scene"
    bl_label = "Validate for Export"
    bl_options = {'REGISTER'}

    def execute(self, context):
        from ..utils.validation import validate_bes_export, format_validation_report

        result = validate_bes_export(context)

        # Store result in scene for panel display
        context.scene['bes_validation_errors'] = result.errors
        context.scene['bes_validation_warnings'] = result.warnings
        context.scene['bes_validation_info'] = result.info

        # Print report to console
        report = format_validation_report(result)
        print(report)

        # Show summary in UI
        if result.is_valid:
            self.report({'INFO'}, f"Validation passed ({len(result.warnings)} warnings)")
        else:
            self.report({'ERROR'}, f"Validation failed: {len(result.errors)} errors")

        return {'FINISHED'}


# ═══════════════════════════════════════════════════════════════════════════════
# 3D View Sidebar Panels
# ═══════════════════════════════════════════════════════════════════════════════

class BES_PT_validation(bpy.types.Panel):
    """BES Export Validation Panel"""
    bl_label = "Export Validation"
    bl_idname = "BES_PT_validation"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Vietcong"

    def draw(self, context):
        layout = self.layout

        # Validate button
        row = layout.row(align=True)
        row.scale_y = 1.5
        row.operator("bes.validate_scene", text="Validate Scene", icon='CHECKMARK')

        # Get stored validation results
        errors = context.scene.get('bes_validation_errors', [])
        warnings = context.scene.get('bes_validation_warnings', [])
        info = context.scene.get('bes_validation_info', [])

        # Show statistics
        if info:
            box = layout.box()
            box.label(text="Statistics:", icon='INFO')
            for item in info:
                box.label(text=item)

        # Show errors
        if errors:
            box = layout.box()
            box.alert = True
            box.label(text=f"Errors ({len(errors)}):", icon='ERROR')
            for error in errors[:10]:  # Show max 10
                row = box.row()
                row.alert = True
                row.label(text=error[:50] + "..." if len(error) > 50 else error)
            if len(errors) > 10:
                box.label(text=f"... and {len(errors) - 10} more")

        # Show warnings
        if warnings:
            box = layout.box()
            box.label(text=f"Warnings ({len(warnings)}):", icon='ERROR')
            for warning in warnings[:10]:  # Show max 10
                row = box.row()
                row.label(text=warning[:50] + "..." if len(warning) > 50 else warning)
            if len(warnings) > 10:
                box.label(text=f"... and {len(warnings) - 10} more")

        # Status summary
        layout.separator()
        if errors:
            row = layout.row()
            row.alert = True
            row.label(text="NOT READY - Fix errors", icon='CANCEL')
        elif warnings:
            row = layout.row()
            row.label(text="READY (with warnings)", icon='ERROR')
        elif info:
            row = layout.row()
            row.label(text="READY for export", icon='CHECKMARK')


class BES_PT_quick_tools(bpy.types.Panel):
    """BES Quick Tools Panel"""
    bl_label = "Quick Tools"
    bl_idname = "BES_PT_quick_tools"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Vietcong"

    def draw(self, context):
        layout = self.layout

        # Export/Import shortcuts
        layout.label(text="Import/Export:", icon='IMPORT')
        row = layout.row(align=True)
        row.operator("import_scene.bes", text="Import BES", icon='IMPORT')
        row.operator("export_scene.bes", text="Export BES", icon='EXPORT')

        layout.separator()

        # Property sync
        layout.label(text="Properties:", icon='PROPERTIES')
        row = layout.row(align=True)
        row.operator("bes.sync_props_to_ui", text="Load", icon='IMPORT')
        row.operator("bes.sync_ui_to_props", text="Save", icon='EXPORT')

        layout.separator()

        # Selection info
        if context.selected_objects:
            layout.label(text=f"Selected: {len(context.selected_objects)} objects", icon='RESTRICT_SELECT_OFF')

            # Count meshes and vertices
            mesh_count = 0
            vert_count = 0
            for obj in context.selected_objects:
                if obj.type == 'MESH':
                    mesh_count += 1
                    vert_count += len(obj.data.vertices)

            if mesh_count > 0:
                layout.label(text=f"  Meshes: {mesh_count}")
                layout.label(text=f"  Vertices: {vert_count}")


# ═══════════════════════════════════════════════════════════════════════════════
# Registration
# ═══════════════════════════════════════════════════════════════════════════════

classes = [
    # Property Groups
    BESMaterialProperties,
    BESObjectProperties,

    # Material Panels
    BES_PT_material_main,
    BES_PT_material_surface,
    BES_PT_material_rendering,
    BES_PT_material_colors,
    BES_PT_material_vegetation,
    BES_PT_material_lightmap,
    BES_PT_material_layers,

    # Object Panels
    BES_PT_object_main,
    BES_PT_user_properties,
    BES_PT_object_wobble,
    BES_PT_object_lighting,
    BES_PT_object_physics,
    BES_PT_object_doors,
    BES_PT_object_glass,
    BES_PT_object_sector,
    BES_PT_object_lod,
    BES_PT_object_distances,
    BES_PT_object_texanim,
    BES_PT_object_ladder,

    # 3D View Panels
    BES_PT_validation,
    BES_PT_quick_tools,

    # Operators
    BES_OT_init_material,
    BES_OT_init_object,
    BES_OT_assign_collision_material,
    BES_OT_sync_props_to_ui,
    BES_OT_sync_ui_to_props,
    BES_OT_acquire_properties,
    BES_OT_clear_properties,
    BES_OT_validate_scene,
]


def register():
    """Register UI classes."""
    for cls in classes:
        bpy.utils.register_class(cls)

    # Register property groups to materials and objects
    bpy.types.Material.bes = PointerProperty(type=BESMaterialProperties)
    bpy.types.Object.bes = PointerProperty(type=BESObjectProperties)


def unregister():
    """Unregister UI classes."""
    # Remove property groups
    del bpy.types.Object.bes
    del bpy.types.Material.bes

    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
