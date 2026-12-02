"""Simplified collision geometry for Assetto Corsa WALL meshes.

AC modding practice (AC Mods forum): collision walls should be simple, single-sided, face the track and must not overlap
each other; complex or double-sided colliders make the car 'stick' or get flung. So collidable BTB objects keep their
visual mesh (non-physical) and we derive a separate hidden collision mesh:
  * welded connected components; closed (watertight) solids keep only the faces turned toward the driving line,
    open surfaces are flipped as a whole so they face it,
  * near-horizontal faces (tops/bottoms) are dropped, components far from the track are skipped,
  * coincident / overlapping triangles from different objects are removed.
"""
import math
from array import array
from collections import Counter, defaultdict

import rf1gmt


def _find(parent, x):
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def wall_triangles(mesh, nearest, rng, top=0.7):
    """-> (list of (p0, p1, p2, front_normal) in rF1 space oriented to face the driving line, Counter of drops)."""
    P, I = mesh.pos, mesh.idx
    nv = len(P) // 3
    ids, wid = {}, [0] * nv
    for i in range(nv):
        wid[i] = ids.setdefault((round(P[3 * i] * 500), round(P[3 * i + 1] * 500), round(P[3 * i + 2] * 500)), len(ids))
    parent = list(range(len(ids)))
    tris = []
    for t in range(0, len(I) - 2, 3):
        i0, i1, i2 = I[t], I[t + 1], I[t + 2]
        a, b, c = wid[i0], wid[i1], wid[i2]
        if a == b or b == c or a == c:
            continue
        v0, v1, v2 = P[3 * i0:3 * i0 + 3], P[3 * i1:3 * i1 + 3], P[3 * i2:3 * i2 + 3]
        u = (v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]); w = (v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2])
        cr = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        l = math.sqrt(cr[0] ** 2 + cr[1] ** 2 + cr[2] ** 2)
        if l < 2e-6:
            continue
        tris.append((a, b, c, i0, i1, i2, cr[0] / l, cr[1] / l, cr[2] / l))
        ra = _find(parent, a)
        for o in (b, c):
            ro = _find(parent, o)
            if ro != ra:
                parent[ro] = ra
    stat = Counter()
    if not tris:
        return [], stat
    comp = [_find(parent, tr[0]) for tr in tris]
    edges = defaultdict(int)
    for tr in tris:
        a, b, c = tr[0], tr[1], tr[2]
        for u_, v_ in ((a, b), (b, c), (c, a)):
            edges[(u_, v_) if u_ < v_ else (v_, u_)] += 1
    openc, members = set(), defaultdict(list)
    for t, tr in enumerate(tris):
        members[comp[t]].append(t)
        a, b, c = tr[0], tr[1], tr[2]
        for u_, v_ in ((a, b), (b, c), (c, a)):
            if edges[(u_, v_) if u_ < v_ else (v_, u_)] != 2:
                openc.add(comp[t]); break
    out, cache = [], {}

    def facing(tr, i0, i1, i2):
        mx = (P[3 * i0] + P[3 * i1] + P[3 * i2]) / 3; mz = (P[3 * i0 + 2] + P[3 * i1 + 2] + P[3 * i2 + 2]) / 3
        k = (int(mx // 2), int(mz // 2))
        if k not in cache:
            cache[k] = nearest.near(mx, mz)
        q = cache[k]
        if q is None:
            return 0.0
        return -(tr[6] * (q[0] - mx) + tr[8] * (q[2] - mz))        # front normal = -cross (rF1 clockwise front faces)

    for cm, ts in members.items():
        xs = [P[3 * tris[t][3 + j]] for t in ts for j in range(3)]
        zs = [P[3 * tris[t][3 + j] + 2] for t in ts for j in range(3)]
        cx, cz = (min(xs) + max(xs)) / 2, (min(zs) + max(zs)) / 2
        radius = math.hypot(max(xs) - min(xs), max(zs) - min(zs)) / 2
        q = nearest.near(cx, cz)
        if q is None or math.hypot(q[0] - cx, q[2] - cz) - radius > rng:
            stat['skipped: far from the track'] += len(ts); continue
        solid = cm not in openc
        flip_all = False
        if not solid:
            toward = away = 0
            for t in ts[::max(1, len(ts) // 80)]:
                tr = tris[t]
                if abs(tr[7]) > top: continue
                d = facing(tr, tr[3], tr[4], tr[5])
                toward += d > 0; away += d < 0
            flip_all = away > toward
            stat['open surfaces flipped' if flip_all else 'open surfaces kept'] += 1
        else:
            stat['closed solids'] += 1
        for t in ts:
            tr = tris[t]
            if abs(tr[7]) > top:
                stat['top/bottom faces dropped'] += 1; continue
            flip = flip_all
            if solid:
                if facing(tr, tr[3], tr[4], tr[5]) < 0:
                    stat['back faces dropped'] += 1; continue
            p0, p1, p2 = tuple(P[3 * tr[3]:3 * tr[3] + 3]), tuple(P[3 * tr[4]:3 * tr[4] + 3]), tuple(P[3 * tr[5]:3 * tr[5] + 3])
            if flip:
                out.append((p0, p2, p1, (tr[6], tr[7], tr[8])))
            else:
                out.append((p0, p1, p2, (-tr[6], -tr[7], -tr[8])))
    return out, stat


_OFFS = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)]


def dedupe(tris, cell=0.3, tol=0.12):
    """tris: [(p0, p1, p2, n, src)] -> same list without coincident, similarly oriented triangles."""
    grid, keep = defaultdict(list), []
    for t in tris:
        p0, p1, p2, n, _ = t
        cx, cy, cz = (p0[0] + p1[0] + p2[0]) / 3, (p0[1] + p1[1] + p2[1]) / 3, (p0[2] + p1[2] + p2[2]) / 3
        k = (int(cx // cell), int(cy // cell), int(cz // cell)); dup = False
        for dx, dy, dz in _OFFS:
            for ox, oy, oz, on in grid.get((k[0] + dx, k[1] + dy, k[2] + dz), ()):
                if abs(ox - cx) < tol and abs(oy - cy) < tol and abs(oz - cz) < tol and on[0] * n[0] + on[1] * n[1] + on[2] * n[2] > 0.9:
                    dup = True; break
            if dup: break
        if not dup:
            keep.append(t); grid[k].append((cx, cy, cz, n))
    return keep


def to_meshes(tris, cell, max_tris):
    """Group triangles by area and size -> [(GmtMesh, [source names])] (3 vertices per triangle, rF1 space)."""
    groups = defaultdict(list)
    for t in tris:
        p0, p1, p2 = t[0], t[1], t[2]
        groups[(int(math.floor((p0[0] + p1[0] + p2[0]) / 3 / cell)), int(math.floor((p0[2] + p1[2] + p2[2]) / 3 / cell)))].append(t)
    res = []
    for _, lst in sorted(groups.items()):
        for s in range(0, len(lst), max_tris):
            ch = lst[s:s + max_tris]
            pos, nrm = array('f'), array('f')
            for p0, p1, p2, n, _ in ch:
                pos.extend(p0); pos.extend(p1); pos.extend(p2); nrm.extend(n * 3)
            nv = len(pos) // 3
            res.append((rf1gmt.GmtMesh(pos, nrm, array('f', bytes(8 * nv)), array('H', range(nv)), 0), sorted({t[4] for t in ch})))
    return res
