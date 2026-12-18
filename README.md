# Flat Face Shading Fix

One-click repair of blotchy / uneven shading on flat faces of STEP and CAD imports.

Author: Sanket Dhone · Blender 4.2+ (built and tested on 5.2) · Extension

## The problem

Some STEP imports come in with flat top or bottom faces that show dark triangles,
streaks or patches. The importer tessellated that face with a few triangles wound the
wrong way (they fold over their neighbours) and with corner normals that lean off the
plane. The usual manual fix is: select the face (Select Similar > Coplanar or by
normal), delete the faces, select the boundary edges and fill again.

## What the add-on does

**Fix Flat Faces** does that manual fix automatically, for every broken flat face of the
selected (or all visible) mesh objects:

1. Finds flat CAD faces: edge-connected coplanar triangles outlined by sharp edges.
   Facets of curved surfaces (threads, fillets, bores) are recognised and left alone.
2. A flat face is broken when corner normals lean off the plane, triangles are flipped,
   or triangles overlap.
3. Broken faces are deleted and their outline (holes included) is filled again with a
   minimal beauty triangulation. The outline is marked sharp, the new corners get the
   exact plane normal, and every other corner normal of the mesh is kept exactly as it
   was. UVs and material are carried over.
4. Each fill is checked (covers the outline once, expected triangle count, outline area,
   no flipped triangles). If a fill cannot be verified, that face keeps its triangles
   and only its normals and winding are fixed.

## Where

* Sidebar (N) > **Cleanup** tab > **Flat Face Shading Fix**
  * **Fix Flat Faces**: the one-click fix (Selected / Visible scope)
  * **Check Flat Faces**: finds broken faces and selects them in Edit Mode, changes nothing
  * Settings (closed by default): method (Rebuild Faces / Normals Only), shading
    tolerance (1 deg), coplanar angle (0.5 deg), plane tolerance (0.01 mm)
* Object > Clean Up > Fix Flat Faces / Check Flat Faces
* Edit Mode: Mesh > Clean Up > **Fix Selected Flat Faces**: select one face on each flat
  surface and rebuild it, whether or not it was detected (the manual workflow in one step)

Everything is undoable (Ctrl+Z). Linked duplicates are fixed once. Linked library meshes
are skipped.

## Requirements

Blender 4.2 or newer.

## Install

1. On this page, click **Code > Download ZIP**.
2. In Blender: **Edit > Preferences > Get Extensions**, open the drop-down at the top right,
   choose **Install from Disk...** and pick the downloaded ZIP (no need to unzip it).

## License

GPL-3.0-or-later, see [LICENSE](LICENSE).

Made by Sanket Dhone, developed with Claude Code.
