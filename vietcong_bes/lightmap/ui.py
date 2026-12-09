# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""The 'BES Lightmaps (Experimental)' panel (Properties > Render) and its buttons: bake the selected objects' light
into lightmaps the game draws, and two clean-ups a bake shows the need for (buried faces, cracks).

Experimental: opt-in, nothing here runs unless its buttons are used."""
import os

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty

from .bake import BakeSettings, bake_lightmaps
from .geometry import remove_buried_faces, seal
from .sector import NEW_SCENE, read_sector_light


class BESLightmapSettings(bpy.types.PropertyGroup):
    sco_path: StringProperty(
        name="Level scene", subtype='FILE_PATH',
        description="The level's scene file (Levels\\<level>\\<sublevel>.sco): its world sector's ambient and sun "
                    "light the bake, so baked objects match the unbaked ones. Empty: a new scene's light")
    out_dir: StringProperty(
        name="Lightmaps to", subtype='DIR_PATH',
        description="Where the lightmap pictures go - the level's tex folder. Empty: 'lightmaps' next to the .blend")
    texel: FloatProperty(
        name="Texel size", default=3.8, min=0.2, max=50.0,
        description="Centimetres one lightmap texel covers; sets each object's lightmap size (64 to 1024). 3.8: a "
                    "room of 4 x 3.6 m gets 512 x 512 - soft light needs no more")
    samples: IntProperty(
        name="Samples", default=0, min=0, max=65536,
        description="Cycles samples for each light. 0: 4096 on a graphics card, 1024 on the CPU. Too few and "
                    "dim walls come out grainy")
    lamp_gain: FloatProperty(
        name="Lamp brightness", default=1.0, min=0.0, max=100.0,
        description="The scene's lamps (point, spot, area lights) count this many times as bright as Blender "
                    "renders them. Suns are not used: the level's sun is")
    fmt: EnumProperty(
        name="Format", default='bmp',
        items=[('bmp', "24-bit .bmp", "Smooth light (players with 32-bit textures - VCStarter sets them); banded "
                                      "where players keep 'Prefer 16bit textures'"),
               ('dds', "DXT1 .dds", "A sixth of the memory and never cut to 16 bits, but a slow fade from light to "
                                    "dark shows its steps as soft bands")])
    new_unwrap: BoolProperty(
        name="New lightmap UVs", default=False,
        description="Make the 'LightMap' UV map again even where an object has one (after the model changed)")
    prefix: StringProperty(
        name="Name prefix", default='lm_',
        description="Lightmap file names: this + the object's name")


def _out_dir(st):
    if st.out_dir:
        return bpy.path.abspath(st.out_dir)
    if not bpy.data.filepath:
        return None
    return os.path.join(os.path.dirname(bpy.data.filepath), 'lightmaps')


class BES_OT_bake_lightmaps(bpy.types.Operator):
    """Bake the selected objects' light into lightmaps the game draws (Cycles; minutes per object)"""
    bl_idname = "bes.bake_lightmaps"
    bl_label = "Bake Lightmaps"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        st = context.scene.bes_lightmap
        out_dir = _out_dir(st)
        if not out_dir:
            self.report({'ERROR'}, "Set 'Lightmaps to' (or save the .blend first)")
            return {'CANCELLED'}
        sector = NEW_SCENE
        if st.sco_path:
            try:
                sector = read_sector_light(bpy.path.abspath(st.sco_path))
            except (OSError, ValueError) as e:
                self.report({'ERROR'}, f"Level scene: {e}")
                return {'CANCELLED'}
        objects = [o for o in context.selected_objects if o.type == 'MESH']
        if st.new_unwrap:
            for o in objects:
                lm = o.data.uv_layers.get('LightMap')
                if lm:
                    o.data.uv_layers.remove(lm)
        settings = BakeSettings(texel=st.texel / 100.0, samples=st.samples, lamp_gain=st.lamp_gain, fmt=st.fmt,
                                prefix=st.prefix)
        lines = []
        try:
            results = bake_lightmaps(objects, out_dir, sector, settings, log=lines.append)
        except RuntimeError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        finally:
            for line in lines:
                print(line)
        warn = [line.strip() for line in lines if 'not a PteroMat' in line]
        for w in warn:
            self.report({'WARNING'}, w)
        self.report({'INFO'}, f"Baked {len(results)} lightmap(s) into {out_dir}: "
                              + ", ".join(r.file for r in results.values()))
        return {'FINISHED'}


class BES_OT_remove_buried_faces(bpy.types.Operator):
    """Delete the selected objects' faces pressed flat against the inside of another part - never seen, black in
    a bake, and where one meets a seen face a row of dark dots"""
    bl_idname = "bes.remove_buried_faces"
    bl_label = "Remove Buried Faces"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        others = [o for o in context.visible_objects if o.type == 'MESH']
        lines, total = [], 0
        for o in [o for o in context.selected_objects if o.type == 'MESH']:
            total += remove_buried_faces(o, [x for x in others if x is not o], log=lines.append)
        self.report({'INFO'}, f"{total} buried faces removed" if total else "No buried faces found")
        return {'FINISHED'}


class BES_OT_close_cracks(bpy.types.Operator):
    """Close the cracks where faces meet with a corner on another face's edge (T-junctions): the game shows a row
    of single pixels there. Splits those edges; the faces that gained corners become fans of triangles"""
    bl_idname = "bes.close_cracks"
    bl_label = "Close Cracks"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        total = 0
        for o in [o for o in context.selected_objects if o.type == 'MESH']:
            bm = bmesh.new()
            bm.from_mesh(o.data)
            try:
                total += seal(bm, log=lambda *a: None)
            except RuntimeError as e:
                self.report({'ERROR'}, f"{o.name}: {e}")
                bm.free()
                return {'CANCELLED'}
            bm.to_mesh(o.data)
            bm.free()
            o.data.update()
        self.report({'INFO'}, f"{total} cracks closed")
        return {'FINISHED'}


class BES_PT_lightmaps(bpy.types.Panel):
    """BES Lightmaps"""
    bl_label = "BES Lightmaps (Experimental)"
    bl_idname = "BES_PT_lightmaps"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "render"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        st = context.scene.bes_lightmap
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.label(text="Experimental: bakes with Cycles and edits materials", icon='EXPERIMENTAL')
        layout.label(text="Light baked for the selected objects:", icon='LIGHT_SUN')
        layout.prop(st, "sco_path")
        layout.prop(st, "out_dir")
        col = layout.column(align=True)
        col.prop(st, "texel", text="Texel size (cm)")
        col.prop(st, "samples")
        col.prop(st, "lamp_gain")
        layout.prop(st, "fmt")
        layout.prop(st, "prefix")
        layout.prop(st, "new_unwrap")
        layout.operator(BES_OT_bake_lightmaps.bl_idname, icon='RENDER_STILL')
        box = layout.box()
        box.label(text="Clean up first (changes the models):")
        row = box.row(align=True)
        row.operator(BES_OT_remove_buried_faces.bl_idname)
        row.operator(BES_OT_close_cracks.bl_idname)


classes = [BESLightmapSettings, BES_OT_bake_lightmaps, BES_OT_remove_buried_faces, BES_OT_close_cracks,
           BES_PT_lightmaps]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.bes_lightmap = PointerProperty(type=BESLightmapSettings)


def unregister():
    del bpy.types.Scene.bes_lightmap
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
