import bpy
import numpy as np
from bpy.props import BoolProperty

from . import core


# --------------------------------------------------------------------------- helpers

def _scope_objects(context, scope):
    if scope == 'VISIBLE':
        objs = context.visible_objects
    else:
        objs = context.selected_objects
    return [o for o in objs if o.type == 'MESH' and o.data is not None]


def _unique_by_mesh(objs):
    seen = set()
    out = []
    for o in objs:
        key = o.data.as_pointer()
        if key in seen:
            continue
        seen.add(key)
        out.append(o)
    return out


def _leave_edit_mode(context):
    if context.mode != 'OBJECT' and context.active_object is not None:
        bpy.ops.object.mode_set(mode='OBJECT')
        return True
    return False


def _fmt(n):
    return f"{n:,}"


def _summary(reports, n_objects, verb="Fixed"):
    """Return (multi-line panel text, one-line status message)."""
    fixed = sum(r.rebuilt + r.normals_only for r in reports)
    rebuilt = sum(r.rebuilt for r in reports)
    normals = sum(r.normals_only for r in reports)
    before = sum(r.faces_before for r in reports)
    after = sum(r.faces_after for r in reports)
    touched = [r for r in reports if r.rebuilt or r.normals_only]
    errors = [r for r in reports if r.skipped]
    lines = []
    if fixed:
        head = (f"{verb} {fixed} flat face{'s' if fixed != 1 else ''} on "
                f"{len(touched)} of {n_objects} object{'s' if n_objects != 1 else ''}")
        lines.append(head)
        lines.append(f"Rebuilt {rebuilt}, normals only {normals}")
        lines.append(f"Faces {_fmt(before)} -> {_fmt(after)}")
        for r in touched[:8]:
            lines.append(f"  {r.rebuilt + r.normals_only}  ({_fmt(r.faces_before)} -> "
                         f"{_fmt(r.faces_after)})  {r.name}")
        if len(touched) > 8:
            lines.append(f"  ... and {len(touched) - 8} more")
        msg = f"{head} ({_fmt(before)} -> {_fmt(after)} faces)"
    else:
        head = f"No broken flat faces in {n_objects} object{'s' if n_objects != 1 else ''}"
        lines.append(head)
        msg = head
    for r in errors[:4]:
        lines.append(f"  Skipped {r.name[:30]}: {r.skipped}")
    if normals:
        reasons = sorted({x for r in reports for x in r.fail_reasons})
        for x in reasons[:3]:
            lines.append(f"  Fill fallback: {x[:60]}")
    return "\n".join(lines), msg


def _select_faces(me, face_idx):
    P = len(me.polygons)
    sel = np.zeros(P, bool)
    if len(face_idx):
        sel[np.asarray(face_idx, np.int64)] = True
    tot = np.empty(P, np.int64)
    me.polygons.foreach_get("loop_total", tot)
    L = len(me.loops)
    lv = np.empty(L, np.int32)
    me.loops.foreach_get("vertex_index", lv)
    le = np.empty(L, np.int32)
    me.loops.foreach_get("edge_index", le)
    lsel = np.repeat(sel, tot)
    vs = np.zeros(len(me.vertices), bool)
    vs[lv[lsel]] = True
    es = np.zeros(len(me.edges), bool)
    es[le[lsel]] = True
    me.vertices.foreach_set("select", vs)
    me.edges.foreach_set("select", es)
    me.polygons.foreach_set("select", sel)
    me.update()


# --------------------------------------------------------------------------- operators

class OBJECT_OT_flat_face_fix(bpy.types.Operator):
    bl_idname = "object.flat_face_fix"
    bl_label = "Fix Flat Faces"
    bl_description = ("Find flat faces with blotchy or uneven shading (typical on STEP / CAD "
                      "imports) and rebuild them: delete the faces, fill the outline again "
                      "and keep every other normal as it was")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'EDIT_MESH'}

    def execute(self, context):
        st = context.scene.flat_face_fix
        objs = _scope_objects(context, st.scope)
        if not objs:
            self.report({'WARNING'}, "Select one or more mesh objects"
                        if st.scope == 'SELECTED' else "No visible mesh objects")
            return {'CANCELLED'}
        was_edit = _leave_edit_mode(context)
        settings = st.to_core()
        uniq = _unique_by_mesh(objs)
        wm = context.window_manager
        wm.progress_begin(0, len(uniq))
        reports = []
        try:
            for i, ob in enumerate(uniq):
                try:
                    reports.append(core.fix_mesh(ob, settings))
                except Exception as exc:  # keep going; report what failed
                    r = core.ObjectReport(ob.name)
                    r.skipped = f"error: {exc}"
                    reports.append(r)
                wm.progress_update(i + 1)
        finally:
            wm.progress_end()
        if was_edit:
            bpy.ops.object.mode_set(mode='EDIT')
        text, msg = _summary(reports, len(uniq))
        st.last_report = text
        self.report({'WARNING'} if any(r.skipped for r in reports) else {'INFO'}, msg)
        return {'FINISHED'}


class OBJECT_OT_flat_face_check(bpy.types.Operator):
    bl_idname = "object.flat_face_check"
    bl_label = "Check Flat Faces"
    bl_description = ("Find flat faces with broken shading without changing anything, "
                      "and select them in Edit Mode")
    bl_options = {'REGISTER', 'UNDO'}

    select: BoolProperty(
        name="Select in Edit Mode",
        description="Select the broken flat faces and switch to Edit Mode to show them",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'EDIT_MESH'}

    def execute(self, context):
        st = context.scene.flat_face_fix
        objs = _scope_objects(context, st.scope)
        if not objs:
            self.report({'WARNING'}, "Select one or more mesh objects"
                        if st.scope == 'SELECTED' else "No visible mesh objects")
            return {'CANCELLED'}
        _leave_edit_mode(context)
        settings = st.to_core()
        uniq = _unique_by_mesh(objs)
        found = []   # (object, face indices, region count)
        total_regions = 0
        for ob in uniq:
            if ob.data.library is not None or not len(ob.data.polygons):
                continue
            idx, bad, _ = core.bad_face_indices(ob, settings)
            if bad:
                found.append((ob, idx, len(bad)))
                total_regions += len(bad)

        lines = []
        if total_regions:
            msg = (f"Found {total_regions} broken flat face{'s' if total_regions != 1 else ''} "
                   f"on {len(found)} of {len(uniq)} object{'s' if len(uniq) != 1 else ''}")
            lines.append(msg)
            for ob, idx, n in found[:8]:
                lines.append(f"  {n}  ({_fmt(len(idx))} faces)  {ob.name}")
        else:
            msg = f"No broken flat faces in {len(uniq)} object{'s' if len(uniq) != 1 else ''}"
            lines.append(msg)
        st.last_report = "\n".join(lines)

        if self.select and found:
            for ob in context.selected_objects:
                ob.select_set(False)
            for ob, idx, _ in found:
                _select_faces(ob.data, idx)
                for user in objs:
                    if user.data == ob.data and user.visible_get():
                        user.select_set(True)
            active = next((ob for ob, _, _ in found if ob.visible_get()), None)
            if active is not None:
                context.view_layer.objects.active = active
                bpy.ops.object.mode_set(mode='EDIT')
                context.tool_settings.mesh_select_mode = (False, False, True)
                msg += " (selected in Edit Mode)"
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class MESH_OT_flat_face_fix_selected(bpy.types.Operator):
    bl_idname = "mesh.flat_face_fix_selected"
    bl_label = "Fix Selected Flat Faces"
    bl_description = ("Rebuild the flat faces that touch the selected faces, whether or not "
                      "they look broken (Select Coplanar > Delete Faces > Fill in one step)")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def execute(self, context):
        st = context.scene.flat_face_fix
        objs = list(context.objects_in_mode_unique_data)
        bpy.ops.object.mode_set(mode='OBJECT')
        settings = st.to_core()
        reports = []
        try:
            for ob in objs:
                me = ob.data
                P = len(me.polygons)
                if not P:
                    continue
                sel = np.zeros(P, bool)
                me.polygons.foreach_get("select", sel)
                idx = np.nonzero(sel)[0]
                if not len(idx):
                    continue
                try:
                    reports.append(core.fix_mesh(ob, settings, force_faces=idx,
                                                 select_fixed=True))
                except Exception as exc:
                    r = core.ObjectReport(ob.name)
                    r.skipped = f"error: {exc}"
                    reports.append(r)
        finally:
            bpy.ops.object.mode_set(mode='EDIT')
        if not reports:
            self.report({'WARNING'}, "Select faces on the flat surfaces to rebuild")
            return {'CANCELLED'}
        text, msg = _summary(reports, len(reports), verb="Rebuilt")
        st.last_report = text
        self.report({'WARNING'} if any(r.skipped for r in reports) else {'INFO'}, msg)
        return {'FINISHED'}


# --------------------------------------------------------------------------- menus

def menu_object_cleanup(self, context):
    layout = self.layout
    layout.separator()
    layout.operator(OBJECT_OT_flat_face_fix.bl_idname, icon='SHADING_SOLID')
    layout.operator(OBJECT_OT_flat_face_check.bl_idname, icon='VIEWZOOM')


def menu_edit_clean(self, context):
    layout = self.layout
    layout.separator()
    layout.operator(MESH_OT_flat_face_fix_selected.bl_idname, icon='SHADING_SOLID')


classes = (
    OBJECT_OT_flat_face_fix,
    OBJECT_OT_flat_face_check,
    MESH_OT_flat_face_fix_selected,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.VIEW3D_MT_object_cleanup.append(menu_object_cleanup)
    bpy.types.VIEW3D_MT_edit_mesh_clean.append(menu_edit_clean)


def unregister():
    bpy.types.VIEW3D_MT_edit_mesh_clean.remove(menu_edit_clean)
    bpy.types.VIEW3D_MT_object_cleanup.remove(menu_object_cleanup)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
