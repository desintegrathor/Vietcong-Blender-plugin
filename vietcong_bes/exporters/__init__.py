# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
BES Export Module

Handles exporting Blender scenes to BES format.
"""

import bpy
from bpy_extras.io_utils import ExportHelper

# Expose submodules
from . import stg_exporter


class EXPORT_OT_bes(bpy.types.Operator, ExportHelper):
    """Export Vietcong BES file"""
    bl_idname = "export_scene.bes"
    bl_label = "Export BES"
    bl_options = {'REGISTER', 'PRESET'}

    filename_ext = ".bes"
    filter_glob: bpy.props.StringProperty(default="*.bes", options={'HIDDEN'})

    # Export options
    export_selected: bpy.props.BoolProperty(
        name="Selected Only",
        description="Export only selected objects",
        default=False,
    )
    generate_preview: bpy.props.BoolProperty(
        name="Generate Preview",
        description="Generate 64x64 preview image",
        default=True,
    )
    validate_before_export: bpy.props.BoolProperty(
        name="Validate Before Export",
        description="Run validation checks before exporting (blocks on errors)",
        default=True,
    )

    def execute(self, context):
        # Run validation if enabled
        if self.validate_before_export:
            from ..utils.validation import validate_bes_export

            result = validate_bes_export(context)

            if result.has_errors:
                # Store results for panel display
                context.scene['bes_validation_errors'] = result.errors
                context.scene['bes_validation_warnings'] = result.warnings
                context.scene['bes_validation_info'] = result.info

                self.report({'ERROR'}, f"Export blocked: {len(result.errors)} validation errors. Check Vietcong panel in 3D View.")
                return {'CANCELLED'}

            if result.warnings:
                self.report({'WARNING'}, f"Exporting with {len(result.warnings)} warnings")

        from .bes_exporter import export_bes
        warnings = []
        status = export_bes(
            context,
            self.filepath,
            export_selected=self.export_selected,
            generate_preview=self.generate_preview,
            warnings=warnings,
        )
        for message in warnings:
            self.report({'WARNING'}, message)
        return status


class EXPORT_OT_stg(bpy.types.Operator, ExportHelper):
    """Export Vietcong STG animation file"""
    bl_idname = "export_anim.stg"
    bl_label = "Export STG Animation"
    bl_description = "Export animation to Vietcong STG format"
    bl_options = {'REGISTER', 'PRESET'}

    filename_ext = ".stg"
    filter_glob: bpy.props.StringProperty(default="*.stg;*.STG", options={'HIDDEN'})

    export_events: bpy.props.BoolProperty(
        name="Export Events (STO)",
        description="Export pose markers as STO animation events",
        default=True,
    )

    stg_format: bpy.props.EnumProperty(
        name="Format",
        description="Which STG format to write",
        items=[
            ('AUTO', "Automatic",
             "The imported file's format; else the new format for characters (bones named "
             "Hips, Chest, ...) and the old one for imported hands and animal skeletons"),
            ('STG', "New (characters)", "STG with named bone slots, for character skeletons"),
            ('STGI', "Old (hands, animals)",
             "STGI: every animated bone in the skeleton's BVH channel order, as the "
             "game's weapon, animal and trap animations"),
        ],
        default='AUTO',
    )

    def execute(self, context):
        from .stg_exporter import export_stg
        return export_stg(context, self.filepath, stg_format=self.stg_format)

    @classmethod
    def poll(cls, context):
        # Only enable if there's an armature with animation
        obj = context.active_object
        if obj and obj.type == 'ARMATURE':
            return obj.animation_data is not None and obj.animation_data.action is not None
        return False


class EXPORT_OT_oct(bpy.types.Operator, ExportHelper):
    """Export Vietcong OCT collision mesh"""
    bl_idname = "export_scene.oct"
    bl_label = "Export OCT Collision"
    bl_description = "Export Vietcong OCT collision mesh"
    bl_options = {'REGISTER', 'PRESET'}

    filename_ext = ".oct"
    filter_glob: bpy.props.StringProperty(default="*.oct;*.OCT", options={'HIDDEN'})

    export_selected: bpy.props.BoolProperty(
        name="Selected Only",
        description="Export only the selected OCT collision mesh",
        default=False,
    )
    preserve_unchanged: bpy.props.BoolProperty(
        name="Preserve Unchanged Source",
        description="Copy the original file when imported geometry and material ids are unchanged",
        default=True,
    )

    def execute(self, context):
        from .oct_exporter import export_oct
        return export_oct(
            context,
            self.filepath,
            export_selected=self.export_selected,
            preserve_unchanged=self.preserve_unchanged,
        )


classes = [
    EXPORT_OT_bes,
    EXPORT_OT_stg,
    EXPORT_OT_oct,
]


def register():
    """Register exporter classes."""
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    """Unregister exporter classes."""
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
