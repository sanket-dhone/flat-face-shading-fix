"""Engine: find flat (planar) CAD faces whose shading is broken and rebuild them.

STEP / CAD importers sometimes tessellate a flat face with a few triangles wound the
wrong way (they fold over their neighbours) and with corner normals that lean off the
plane.  Both show up as dark streaks or patches on otherwise flat top / bottom faces.

The fix mirrors the manual workflow: select the coplanar faces, delete them, select the
boundary edges and fill.  Here that is done per broken face, automatically:

1. Faces whose corner normals disagree with their face normal (or whose winding
   disagrees with their own normals) are used as seeds.
2. From each seed, all edge-connected coplanar faces are collected (two passes: the
   second uses the plane fitted to the first pass).
3. A region counts as a genuine flat CAD face when most of its area already has corner
   normals pointing straight out of the plane (facets of curved surfaces score ~0).
   It is broken when some corners lean off the plane, some faces are flipped, or
   faces overlap.
4. Broken regions are re-triangulated from their boundary loops (holes included) with
   a beauty fill.  The fill is only accepted if it covers every boundary edge exactly
   once, has the topologically expected triangle count, matches the original covered
   area and has no flipped triangles.  Otherwise the region keeps its triangles and
   only its normals / winding are corrected.
5. Boundary edges are marked sharp, every corner of a fixed face gets the plane normal,
   and every other corner of the mesh keeps the exact normal it had before.
"""

import math
from collections import deque

import bmesh
import numpy as np
from mathutils import Vector

LOOP_TAG = "_ffsf_loop"
FACE_TAG = "_ffsf_region"


class Settings:
    """Plain settings container (decoupled from bpy properties for testing)."""

    def __init__(self, coplanar_deg=0.5, shading_deg=1.0, plane_tol=1e-5,
                 method='REBUILD', fallback=True, min_flat=0.5, min_crease=0.5,
                 crease_deg=10.0):
        self.coplanar_deg = coplanar_deg   # max angle between faces of one flat region
        self.shading_deg = shading_deg     # corner normal off-plane angle that counts as broken
        self.plane_tol = plane_tol         # max vertex distance from the plane, world units
        self.method = method               # 'REBUILD' or 'NORMALS'
        self.fallback = fallback           # use NORMALS when a rebuild fails validation
        self.min_flat = min_flat           # area share with on-plane corner normals
        self.min_crease = min_crease       # outline share (by length) that must be a crease
        self.crease_deg = crease_deg       # neighbour angle that always counts as a crease


class Region:
    __slots__ = ("faces", "face_idx", "normal", "area", "signed_area", "flat_frac", "bad_corners",
                 "flipped", "overlap", "is_flat", "is_bad", "tris", "boundary",
                 "mode", "fail_reason", "material", "smooth", "uvs")

    def __init__(self, faces):
        self.faces = faces
        self.face_idx = [f.index for f in faces]
        self.normal = None
        self.tris = None
        self.boundary = None
        self.mode = None
        self.fail_reason = ""
        self.uvs = None


class ObjectReport:
    def __init__(self, name):
        self.name = name
        self.regions_checked = 0
        self.bad = 0
        self.rebuilt = 0
        self.normals_only = 0
        self.faces_before = 0
        self.faces_after = 0
        self.skipped = ""
        self.fail_reasons = []

    def as_dict(self):
        return {k: getattr(self, k) for k in (
            "name", "regions_checked", "bad", "rebuilt", "normals_only",
            "faces_before", "faces_after", "skipped", "fail_reasons")}


# --------------------------------------------------------------------------- mesh data

def _mesh_arrays(me):
    P = len(me.polygons)
    L = len(me.loops)
    fn = np.empty(P * 3, np.float32)
    me.polygons.foreach_get("normal", fn)
    area = np.empty(P, np.float32)
    me.polygons.foreach_get("area", area)
    ls = np.empty(P, np.int64)
    me.polygons.foreach_get("loop_start", ls)
    tot = np.empty(P, np.int64)
    me.polygons.foreach_get("loop_total", tot)
    cn = np.empty(L * 3, np.float32)
    me.corner_normals.foreach_get("vector", cn)
    return fn.reshape(-1, 3), area.astype(np.float64), ls, tot, cn.reshape(-1, 3)


def _suspicious_faces(fn, ls, tot, cn, shading_deg):
    """Seed faces: some corners on the face plane and some off it, or wound against
    their own normals.  Faces with every corner off (facets of curved surfaces) are
    skipped: a flat face needs mostly on-plane corners, so it always has a seed face
    where good and bad corners meet."""
    if len(fn) == 0:
        return np.zeros(0, np.int64)
    loop_face = np.repeat(np.arange(len(fn)), tot)
    d = np.einsum("ij,ij->i", cn, fn[loop_face])
    cos_t = math.cos(math.radians(max(shading_deg * 0.5, 0.05)))
    some_off = np.minimum.reduceat(d, ls) < cos_t
    some_on = np.maximum.reduceat(d, ls) >= cos_t
    avg = np.add.reduceat(cn, ls, axis=0)
    flipped = np.einsum("ij,ij->i", avg, fn) < 0.0
    return np.nonzero((some_off & some_on) | flipped)[0]


def _local_tolerances(ob, me, settings):
    co = np.empty(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    if len(co):
        lo, hi = co.min(axis=0), co.max(axis=0)
        diag = float(np.linalg.norm(hi - lo))
        cmax = float(np.abs(co).max())
    else:
        diag, cmax = 1.0, 1.0
    scale = max(ob.matrix_world.to_scale()) if ob is not None else 1.0
    scale = scale if scale > 1e-12 else 1.0
    dist_tol = settings.plane_tol / scale
    # never tighter than float32 precision of the coordinates
    dist_tol = max(dist_tol, cmax * 2e-6, diag * 1e-7)
    area_eps = (diag * 1e-5) ** 2
    return dist_tol, area_eps


# --------------------------------------------------------------------------- regions

def _grow(seed, n, d, dist_tol, cos_tol, area_eps, area, taken):
    region = [seed]
    seen = {seed.index}
    q = deque((seed,))
    while q:
        f = q.popleft()
        for e in f.edges:
            for g in e.link_faces:
                gi = g.index
                if gi in seen or taken[gi]:
                    continue
                seen.add(gi)
                ok = True
                for v in g.verts:
                    if abs(v.co.dot(n) - d) > dist_tol:
                        ok = False
                        break
                if not ok:
                    continue
                if area[gi] > area_eps and abs(g.normal.dot(n)) < cos_tol:
                    continue
                region.append(g)
                q.append(g)
    return region


def _fit_plane(region, n0, area):
    acc = Vector((0.0, 0.0, 0.0))
    for f in region:
        a = area[f.index]
        fnv = f.normal
        acc += fnv * (a if fnv.dot(n0) >= 0.0 else -a)
    n = acc.normalized() if acc.length > 1e-20 else n0.copy()
    verts = {v for f in region for v in f.verts}
    d = sum(v.co.dot(n) for v in verts) / max(len(verts), 1)
    return n, d


def _pick_seed(bm, fi, area, area_eps, taken):
    f = bm.faces[fi]
    if area[fi] > area_eps:
        return f
    best, best_a = None, area_eps
    for e in f.edges:
        for g in e.link_faces:
            if not taken[g.index] and area[g.index] > best_a:
                best, best_a = g, area[g.index]
    return best


def find_regions(bm, seed_indices, area, dist_tol, area_eps, settings):
    """Edge-connected coplanar face sets grown from the given seed faces."""
    cos_tol = math.cos(math.radians(settings.coplanar_deg))
    taken = bytearray(len(bm.faces))
    regions = []
    for fi in seed_indices:
        if taken[fi]:
            continue
        seed = _pick_seed(bm, int(fi), area, area_eps, taken)
        if seed is None:
            continue
        n0 = seed.normal.copy()
        d0 = sum(v.co.dot(n0) for v in seed.verts) / len(seed.verts)
        first = _grow(seed, n0, d0, dist_tol, cos_tol, area_eps, area, taken)
        if len(first) > 2:
            n1, d1 = _fit_plane(first, n0, area)
            region = _grow(seed, n1, d1, dist_tol, cos_tol, area_eps, area, taken)
        else:
            n1, region = n0, first
        for f in region:
            taken[f.index] = 1
        r = Region(region)
        r.normal = n1
        regions.append(r)
    return regions


def evaluate(r, fn, area, ls, tot, cn, area_eps, settings):
    R = np.asarray(r.face_idx, np.int64)
    n = np.asarray(r.normal, np.float64)
    a = area[R]
    k = tot[R]
    starts = np.repeat(ls[R], k)
    within = np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k)
    lidx = starts + within
    w_loop = np.repeat(a / k, k)
    cd = cn[lidx].astype(np.float64) @ n
    fdot = fn[R].astype(np.float64) @ n
    s = float(np.dot(w_loop, cd))
    if abs(s) < 1e-12:
        s = float(np.dot(a, np.sign(fdot)))
    sign = 1.0 if s >= 0.0 else -1.0
    cd *= sign
    fdot *= sign
    r.normal = Vector(n * sign).normalized()
    total = float(a.sum())
    cos_dev = math.cos(math.radians(settings.shading_deg))
    flat = cd >= cos_dev
    nondeg = a > area_eps
    r.area = total
    r.flat_frac = float(w_loop[flat].sum() / total) if total > 0 else 0.0
    r.bad_corners = int(np.count_nonzero(~flat & np.repeat(nondeg, k)))
    r.flipped = int(np.count_nonzero(nondeg & (fdot < 0.0)))
    r.signed_area = float(np.dot(a, np.where(fdot >= 0.0, 1.0, -1.0)))
    r.overlap = r.signed_area < total * (1.0 - 1e-4) - area_eps
    any_issue = r.bad_corners > 0 or r.flipped > 0 or r.overlap
    r.is_flat = False
    if r.flat_frac >= settings.min_flat and any_issue:
        # A finely tessellated curved surface (threads, big fillets) also looks flat
        # corner by corner.  A real flat CAD face is outlined by creases (sharp edges,
        # split normals or a real angle to the neighbour); a facet strip is not.
        r.is_flat = _crease_fraction(r, ls, cn, settings.crease_deg) >= settings.min_crease
    r.is_bad = r.is_flat and any_issue
    mats = np.fromiter((f.material_index for f in r.faces), np.int64, len(r.faces))
    r.material = int(np.bincount(mats).argmax()) if len(mats) else 0
    r.smooth = sum(1 for f in r.faces if f.smooth) * 2 >= len(r.faces)


def _corner_normal(f, v, ls, cn):
    base = int(ls[f.index])
    for i, l in enumerate(f.loops):
        if l.vert == v:
            return cn[base + i]
    return None


_COS_SPLIT = math.cos(math.radians(1.0))


def _crease_fraction(r, ls, cn, crease_deg=10.0):
    """Share of the region outline (by length) that is a crease, not a smooth join."""
    rset = set(r.faces)
    n = r.normal
    cos_crease = math.cos(math.radians(crease_deg))
    total = crease = 0.0
    for f in r.faces:
        for e in f.edges:
            others = [g for g in e.link_faces if g not in rset]
            inside = sum(1 for g in e.link_faces if g in rset)
            if inside != 1:
                continue
            length = e.calc_length()
            total += length
            if (not others or not e.smooth or not f.smooth
                    or any(not g.smooth or abs(g.normal.dot(n)) < cos_crease for g in others)):
                crease += length
                continue
            split = False
            for v in e.verts:
                a = _corner_normal(f, v, ls, cn)
                for g in others:
                    b = _corner_normal(g, v, ls, cn)
                    if a is None or b is None or float(np.dot(a, b)) < _COS_SPLIT:
                        split = True
                        break
                if split:
                    break
            if split:
                crease += length
    return crease / total if total > 0 else 0.0


# --------------------------------------------------------------------------- rebuild

def _boundary_edges(region):
    count = {}
    for f in region:
        for e in f.edges:
            count[e] = count.get(e, 0) + 1
    return [e for e, c in count.items() if c % 2 == 1], count


def _ordered_loops(boundary):
    """Boundary edges (every vertex of degree 2) -> list of ordered vertex loops."""
    adj = {}
    for e in boundary:
        a, b = e.verts
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    loops, seen = [], set()
    for start in adj:
        if start in seen:
            continue
        loop = [start]
        seen.add(start)
        prev, cur = None, start
        while True:
            a, b = adj[cur]
            nxt = a if a != prev else b
            if nxt == start or nxt in seen:
                break
            loop.append(nxt)
            seen.add(nxt)
            prev, cur = cur, nxt
        loops.append(loop)
    return loops


def _loop_area(loop, n):
    acc = Vector((0.0, 0.0, 0.0))
    o = loop[0].co
    for i in range(1, len(loop) - 1):
        acc += (loop[i].co - o).cross(loop[i + 1].co - o)
    return 0.5 * acc.dot(n)


def plan_rebuild(r, area_eps):
    """Triangulate the region outline in a scratch bmesh; store the result on success."""
    faces = r.faces
    boundary, edge_count = _boundary_edges(faces)
    if not boundary:
        r.fail_reason = "closed region (no boundary)"
        return False
    deg = {}
    for e in boundary:
        for v in e.verts:
            deg[v] = deg.get(v, 0) + 1
    if any(c != 2 for c in deg.values()):
        r.fail_reason = "boundary loops touch or are open"
        return False

    # holes from the region's own topology (folds and flips do not change it)
    verts = {v for f in faces for v in f.verts}
    euler = len(verts) - len(edge_count) + len(faces)
    holes = 1 - euler
    n = r.normal
    loops = _ordered_loops(boundary)
    if holes < 0 or len(loops) != holes + 1:
        r.fail_reason = "region is not a face with holes (%d loops, %d holes)" % (
            len(loops), holes)
        return False
    expected = len(deg) + 2 * holes - 2
    # area the outline encloses: outer loop minus the holes (independent of the fill)
    loop_areas = sorted((abs(_loop_area(lp, n)) for lp in loops), reverse=True)
    outline_area = loop_areas[0] - sum(loop_areas[1:])

    sbm = bmesh.new()
    try:
        s2m = {}
        m2s = {}
        for v in deg:
            sv = sbm.verts.new(v.co)
            s2m[sv] = v
            m2s[v] = sv
        sedges = [sbm.edges.new((m2s[e.verts[0]], m2s[e.verts[1]])) for e in boundary]
        res = bmesh.ops.triangle_fill(sbm, use_beauty=True, use_dissolve=False,
                                      edges=sedges, normal=n)
        tris = [g for g in res["geom"] if isinstance(g, bmesh.types.BMFace)]
        if len(tris) != expected:
            r.fail_reason = "fill made %d triangles, expected %d" % (len(tris), expected)
            return False
        for se in sedges:
            if len(se.link_faces) != 1:
                r.fail_reason = "fill did not cover the outline exactly once"
                return False
        out = []
        signed_total = 0.0
        for t in tris:
            vs = [s2m[sv] for sv in t.verts]
            if len(vs) != 3:
                r.fail_reason = "fill made a non-triangle"
                return False
            sa = 0.5 * (vs[1].co - vs[0].co).cross(vs[2].co - vs[0].co).dot(n)
            signed_total += sa
            out.append((vs, sa))
        flip = signed_total < 0.0
        if flip:
            signed_total = -signed_total
        tris_out = []
        for vs, sa in out:
            if flip:
                vs = [vs[0], vs[2], vs[1]]
                sa = -sa
            if sa < -area_eps:
                r.fail_reason = "fill produced a flipped triangle"
                return False
            tris_out.append(vs)
        tol = max(outline_area * 1e-4, area_eps * 10)
        if outline_area <= 0.0 or abs(signed_total - outline_area) > tol:
            r.fail_reason = "fill area %.6g differs from outline area %.6g" % (
                signed_total, outline_area)
            return False
    finally:
        sbm.free()
    r.tris = tris_out
    r.boundary = boundary
    return True


def _capture_uvs(bm, r):
    layers = list(bm.loops.layers.uv.values())
    if not layers:
        r.uvs = None
        return
    uvs = {}
    for f in r.faces:
        for l in f.loops:
            if l.vert not in uvs:
                uvs[l.vert] = [l[lay].uv.copy() for lay in layers]
    r.uvs = (layers, uvs)


# --------------------------------------------------------------------------- driver

def analyze_mesh(ob, me, settings, seed_faces=None, keep_bmesh=False):
    """Return (bm or None, regions, arrays, tolerances). Regions are evaluated."""
    arrays = _mesh_arrays(me)
    fn, area, ls, tot, cn = arrays
    dist_tol, area_eps = _local_tolerances(ob, me, settings)
    bm = bmesh.new()
    if keep_bmesh:
        # Tag layers ride in with from_mesh: adding a bmesh layer afterwards would
        # invalidate every BMFace/BMLoop wrapper already handed out.  Each corner keeps
        # its original index + 1, so old normals can be restored after the rebuild.
        for name in (LOOP_TAG, FACE_TAG):
            old = me.attributes.get(name)
            if old is not None:
                me.attributes.remove(old)
        la = me.attributes.new(LOOP_TAG, 'INT', 'CORNER')
        la.data.foreach_set("value", np.arange(1, len(me.loops) + 1, dtype=np.int32))
        me.attributes.new(FACE_TAG, 'INT', 'FACE')
        try:
            bm.from_mesh(me)
        finally:
            for name in (LOOP_TAG, FACE_TAG):
                a = me.attributes.get(name)
                if a is not None:
                    me.attributes.remove(a)
    else:
        bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    bm.normal_update()
    if seed_faces is None:
        seeds = set(_suspicious_faces(fn, ls, tot, cn, settings.shading_deg).tolist())
        # Faces wound against their neighbour.  Without custom normals such a face's
        # normals flip with it, so the corner test above cannot see it (it renders black).
        for e in bm.edges:
            if not e.is_contiguous and len(e.link_faces) == 2:
                seeds.update(f.index for f in e.link_faces)
        seeds = np.asarray(sorted(seeds), np.int64)
    else:
        seeds = np.asarray(sorted(seed_faces), np.int64)
    regions = find_regions(bm, seeds, area, dist_tol, area_eps, settings)
    for r in regions:
        evaluate(r, fn, area, ls, tot, cn, area_eps, settings)
    if not keep_bmesh:
        bm.free()
        bm = None
    return bm, regions, arrays, (dist_tol, area_eps)


def bad_face_indices(ob, settings):
    me = ob.data
    _, regions, _, _ = analyze_mesh(ob, me, settings)
    out = []
    bad = [r for r in regions if r.is_bad]
    for r in bad:
        out.extend(r.face_idx)
    return out, bad, regions


def fix_mesh(ob, settings, force_faces=None, select_fixed=False):
    """Fix one object's mesh in place (object mode). Returns an ObjectReport.

    force_faces: optional iterable of face indices; every coplanar region touching
    them is fixed even if it does not look broken (edit-mode "fix selected").
    select_fixed: leave exactly the fixed faces selected.
    """
    me = ob.data
    rep = ObjectReport(ob.name)
    rep.faces_before = rep.faces_after = len(me.polygons)
    if me.library is not None:
        rep.skipped = "linked library data"
        return rep
    if len(me.polygons) == 0:
        rep.skipped = "no faces"
        return rep

    had_custom = me.has_custom_normals
    bm, regions, arrays, (dist_tol, area_eps) = analyze_mesh(
        ob, me, settings, seed_faces=force_faces, keep_bmesh=True)
    fn, area, ls, tot, cn = arrays
    rep.regions_checked = len(regions)
    if force_faces is not None:
        todo = regions
    else:
        todo = [r for r in regions if r.is_bad]
    rep.bad = len(todo)
    if not todo:
        bm.free()
        return rep

    try:
        face_tag = bm.faces.layers.int[FACE_TAG]

        rebuild, normals = [], []
        for r in todo:
            ok = False
            if settings.method == 'REBUILD':
                ok = plan_rebuild(r, area_eps)
                if not ok:
                    rep.fail_reasons.append(r.fail_reason)
            if ok:
                r.mode = 'REBUILD'
                _capture_uvs(bm, r)
                rebuild.append(r)
            elif settings.method == 'NORMALS' or settings.fallback:
                r.mode = 'NORMALS'
                normals.append(r)

        region_normals = []

        # --- normals-only regions: fix winding, tag faces, sharpen the outline
        for r in normals:
            region_normals.append(r.normal)
            rid = len(region_normals)
            n = r.normal
            flip = [f for f in r.faces if area[f.index] > area_eps and f.normal.dot(n) < 0.0]
            if flip:
                bmesh.ops.reverse_faces(bm, faces=flip)
            boundary, _ = _boundary_edges(r.faces)
            for e in boundary:
                e.smooth = False
            for f in r.faces:
                f[face_tag] = rid
        rep.normals_only = len(normals)

        # --- rebuilt regions: delete triangles, fill outline
        if rebuild:
            old_faces = [f for r in rebuild for f in r.faces]
            inner_edges = set()
            inner_verts = set()
            for r in rebuild:
                bset = set(r.boundary)
                bverts = {v for e in r.boundary for v in e.verts}
                for f in r.faces:
                    for e in f.edges:
                        if e not in bset:
                            inner_edges.add(e)
                    for v in f.verts:
                        if v not in bverts:
                            inner_verts.add(v)
            bmesh.ops.delete(bm, geom=old_faces, context='FACES_ONLY')
            for r in rebuild:
                region_normals.append(r.normal)
                rid = len(region_normals)
                layers, uvs = r.uvs if r.uvs else ((), {})
                for vs in r.tris:
                    try:
                        f = bm.faces.new(vs)
                    except ValueError:
                        continue  # identical face already exists
                    f.material_index = r.material
                    f.smooth = r.smooth
                    f[face_tag] = rid
                    if layers:
                        for l in f.loops:
                            vals = uvs.get(l.vert)
                            if vals:
                                for lay, uv in zip(layers, vals):
                                    l[lay].uv = uv
                for e in r.boundary:
                    e.smooth = False
            loose_e = [e for e in inner_edges if e.is_valid and not e.link_faces]
            if loose_e:
                bmesh.ops.delete(bm, geom=loose_e, context='EDGES')
            loose_v = [v for v in inner_verts if v.is_valid and not v.link_edges]
            if loose_v:
                bmesh.ops.delete(bm, geom=loose_v, context='VERTS')
        rep.rebuilt = len(rebuild)

        if select_fixed:
            for v in bm.verts:
                v.select = False
            for e in bm.edges:
                e.select = False
            for f in bm.faces:
                f.select = False
            for f in bm.faces:
                if f[face_tag]:
                    f.select_set(True)

        bm.to_mesh(me)
    finally:
        bm.free()

    _write_normals(me, cn, region_normals, had_custom)
    me.update()
    rep.faces_after = len(me.polygons)
    return rep


def _write_normals(me, old_cn, region_normals, had_custom):
    L = len(me.loops)
    P = len(me.polygons)
    try:
        if had_custom and L:
            tag = np.empty(L, np.int32)
            me.attributes[LOOP_TAG].data.foreach_get("value", tag)
            rid = np.empty(P, np.int32)
            me.attributes[FACE_TAG].data.foreach_get("value", rid)
            tot = np.empty(P, np.int64)
            me.polygons.foreach_get("loop_total", tot)
            fn = np.empty(P * 3, np.float32)
            me.polygons.foreach_get("normal", fn)
            fn = fn.reshape(-1, 3)
            loop_face = np.repeat(np.arange(P), tot)
            out = fn[loop_face].copy()            # fallback for untagged new corners
            old = tag > 0
            out[old] = old_cn[tag[old] - 1]
            lrid = rid[loop_face]
            in_reg = lrid > 0
            if region_normals:
                rn = np.array([tuple(v) for v in region_normals], np.float32)
                out[in_reg] = rn[lrid[in_reg] - 1]
            me.normals_split_custom_set(out)
    finally:
        for name in (LOOP_TAG, FACE_TAG):
            a = me.attributes.get(name)
            if a is not None:
                me.attributes.remove(a)
