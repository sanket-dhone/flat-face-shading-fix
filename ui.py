import bpy

from .ops import (MESH_OT_flat_face_fix_selected, OBJECT_OT_flat_face_check,
                  OBJECT_OT_flat_face_fix)


class VIEW3D_PT_flat_face_fix(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Cleanup"
    bl_label = "Flat Face Shading Fix"

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'EDIT_MESH'}

    def draw(self, context):
        layout = self.layout
        st = context.scene.flat_face_fix

        if context.mode == 'EDIT_MESH':
            col = layout.column(align=True)
            col.scale_y = 1.5
            col.operator(MESH_OT_flat_face_fix_selected.bl_idname, icon='SHADING_SOLID')
            layout.label(text="Select a face on each flat surface", icon='INFO')
            row = layout.row(align=True)
            row.operator(OBJECT_OT_flat_face_fix.bl_idname, text="Auto Fix Object",
                         icon='MOD_NORMALEDIT')
        else:
            row = layout.row(align=True)
            row.prop(st, "scope", expand=True)
            col = layout.column(align=True)
            col.scale_y = 1.6
            col.operator(OBJECT_OT_flat_face_fix.bl_idname, icon='SHADING_SOLID')
            layout.operator(OBJECT_OT_flat_face_check.bl_idname, icon='VIEWZOOM')

        if st.last_report:
            box = layout.box()
            col = box.column(align=True)
            for i, line in enumerate(st.last_report.split("\n")):
                if i == 0:
                    col.label(text=line, icon='CHECKMARK' if not line.startswith("No ")
                              else 'INFO')
                else:
                    col.label(text=line)


class VIEW3D_PT_flat_face_fix_settings(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Cleanup"
    bl_label = "Settings"
    bl_parent_id = "VIEW3D_PT_flat_face_fix"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        st = context.scene.flat_face_fix
        layout.prop(st, "method")
        col = layout.column(align=True)
        col.prop(st, "shading_angle")
        col.prop(st, "coplanar_angle")
        col.prop(st, "plane_tol")


classes = (VIEW3D_PT_flat_face_fix, VIEW3D_PT_flat_face_fix_settings)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
