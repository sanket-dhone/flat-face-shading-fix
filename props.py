import math

import bpy
from bpy.props import EnumProperty, FloatProperty, PointerProperty, StringProperty

from . import core


class FFSF_Settings(bpy.types.PropertyGroup):
    scope: EnumProperty(
        name="Scope",
        items=(
            ('SELECTED', "Selected", "Fix the selected mesh objects"),
            ('VISIBLE', "Visible", "Fix every visible mesh object in the scene"),
        ),
        default='SELECTED',
    )
    method: EnumProperty(
        name="Method",
        items=(
            ('REBUILD', "Rebuild Faces",
             "Delete the broken flat face and fill its outline again, like "
             "Select Coplanar > Delete Faces > Fill. Removes the extra and flipped "
             "triangles. Falls back to Normals Only where the fill cannot be verified"),
            ('NORMALS', "Normals Only",
             "Keep the triangles; only point the face's normals straight out of the "
             "plane and fix flipped triangles"),
        ),
        default='REBUILD',
    )
    shading_angle: FloatProperty(
        name="Shading Tolerance",
        description="A corner normal leaning further than this off its flat face "
                    "counts as broken shading",
        subtype='ANGLE', default=math.radians(1.0),
        min=math.radians(0.05), max=math.radians(45.0), precision=2, step=10,
    )
    coplanar_angle: FloatProperty(
        name="Coplanar Angle",
        description="Faces within this angle of each other (and on the same plane) "
                    "belong to one flat face",
        subtype='ANGLE', default=math.radians(0.5),
        min=math.radians(0.01), max=math.radians(10.0), precision=2, step=5,
    )
    plane_tol: FloatProperty(
        name="Plane Tolerance",
        description="Vertices further than this from the plane do not belong to the "
                    "flat face",
        subtype='DISTANCE', unit='LENGTH', default=1e-5,
        min=1e-8, soft_max=1e-3, precision=5, step=0.001,
    )
    last_report: StringProperty(name="Last Result", default="")

    def to_core(self):
        return core.Settings(
            coplanar_deg=math.degrees(self.coplanar_angle),
            shading_deg=math.degrees(self.shading_angle),
            plane_tol=self.plane_tol,
            method=self.method,
        )


classes = (FFSF_Settings,)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.flat_face_fix = PointerProperty(type=FFSF_Settings)


def unregister():
    del bpy.types.Scene.flat_face_fix
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
