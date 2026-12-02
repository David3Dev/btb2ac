"""Generate Assetto Corsa AI spline files (fast_lane.ai, pit_lane.ai, ideal_line.ai; version 7) from the rFactor AIW racing line.

File layout (checked against the open-source AssettoServer parser, FastLaneParser.cs):
  int32 version = 7, int32 count, int32 lap time (ms), int32 sample count
  count x [float x, y, z; float length; int32 id]
  int32 count
  count x 18 floats: speed, gas, brake, lat-g, radius, side left, side right, camber, direction, normal(3), length, forward(3), tag, grade
Coordinates are AC world coordinates (x, y, -z of rFactor).
"""
import math
import os
import shutil
import struct


def _cr(p0, p1, p2, p3, t):
    t2, t3 = t * t, t * t * t
    return tuple(0.5 * (2 * b + (-a + c) * t + (2 * a - 5 * b + 4 * c - d) * t2 + (-a + 3 * b - 3 * c + d) * t3)
                 for a, b, c, d in zip(p0, p1, p2, p3))


def densify(pts, closed, per=10):
    """Catmull-Rom through (x, y, z, left, right) points."""
    n, out = len(pts), []
    for i in range(n if closed else n - 1):
        p0 = pts[(i - 1) % n] if (closed or i > 0) else pts[0]
        p3 = pts[(i + 2) % n] if (closed or i + 2 < n) else pts[-1]
        for k in range(per):
            out.append(_cr(p0, pts[i], pts[(i + 1) % n], p3, k / per))
    if not closed:
        out.append(pts[-1])
    return out


def resample(dense, closed, spacing):
    pts = dense + [dense[0]] if closed else dense[:]
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + math.dist(pts[i - 1][:3], pts[i][:3]))
    total = cum[-1]
    n = max(3, int(round(total / spacing)))
    step = total / n
    out, j = [], 0
    for k in range(n if closed else n + 1):
        s = k * step
        while j < len(cum) - 2 and cum[j + 1] < s:
            j += 1
        seg = (cum[j + 1] - cum[j]) or 1.0
        t = (s - cum[j]) / seg
        a, b = pts[j], pts[j + 1]
        out.append(tuple(a[i] + (b[i] - a[i]) * t for i in range(5)))
    return out, total, step


def analyse(pts, closed, ds, vmax=75.0, alat=11.0, aacc=5.0, adec=12.0):
    n = len(pts)
    idx = (lambda i: i % n) if closed else (lambda i: min(max(i, 0), n - 1))
    fwd, rad = [], []
    for i in range(n):
        a, b = pts[idx(i - 1)], pts[idx(i + 1)]
        f = (b[0] - a[0], b[1] - a[1], b[2] - a[2]); l = math.sqrt(sum(x * x for x in f)) or 1.0
        fwd.append((f[0] / l, f[1] / l, f[2] / l))
        p0, p1, p2 = pts[idx(i - 3)], pts[i], pts[idx(i + 3)]
        ax, az, bx, bz = p0[0] - p1[0], p0[2] - p1[2], p2[0] - p1[0], p2[2] - p1[2]
        cr = abs(ax * bz - az * bx)
        rad.append(min(1e4, (math.hypot(ax, az) * math.hypot(bx, bz) * math.hypot(p2[0] - p0[0], p2[2] - p0[2])) / (2 * cr)) if cr > 1e-6 else 1e4)
    v = [min(vmax, math.sqrt(alat * r)) for r in rad]
    for _ in range(3):
        for i in range(n if closed else n - 1):
            j = idx(i + 1); v[j] = min(v[j], math.sqrt(v[i] ** 2 + 2 * aacc * ds))
        for i in range(n - 1, -1 if closed else 0, -1):
            j = idx(i + 1) if i < n - 1 or closed else None
            if j is None: continue
            v[i] = min(v[i], math.sqrt(v[j] ** 2 + 2 * adec * ds))
    gas, brake, grade = [], [], []
    for i in range(n):
        j = idx(i + 1); a = (v[j] ** 2 - v[i] ** 2) / (2 * ds)
        gas.append(1.0 if a > 0.3 else (0.45 if a > -0.3 else 0.0)); brake.append(min(1.0, -a / adec) if a < -0.3 else 0.0)
        grade.append((pts[j][1] - pts[i][1]) / ds if (closed or i < n - 1) else 0.0)
    lap_ms = int(sum(ds / max(x, 1.0) for x in v) * 1000)
    return dict(fwd=fwd, radius=rad, speed=v, gas=gas, brake=brake, grade=grade, lap_ms=lap_ms)


def write(path, pts, att, ds):
    n = len(pts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(struct.pack('<4i', 7, n, att['lap_ms'], n))
        for i, p in enumerate(pts):
            f.write(struct.pack('<4fi', p[0], p[1], p[2], i * ds, i))
        f.write(struct.pack('<i', n))
        for i, p in enumerate(pts):
            fx, fy, fz = att['fwd'][i]
            f.write(struct.pack('<18f', att['speed'][i], att['gas'][i], att['brake'][i], 0.0, att['radius'][i],
                                max(p[3], 1.5), max(p[4], 1.5), 0.0, 1.0, 0.0, 1.0, 0.0, i * ds, fx, fy, fz, 0.0, att['grade'][i]))


def read_back(path):
    """Parse a v7 file exactly like AssettoServer does; returns a small summary (raises on layout errors)."""
    d = open(path, 'rb').read()
    ver, n, lap, samples = struct.unpack_from('<4i', d, 0)
    assert ver == 7, ver
    o = 16
    pos = [struct.unpack_from('<3f', d, o + 20 * i) for i in range(n)]
    o += 20 * n
    extra = struct.unpack_from('<i', d, o)[0]; o += 4
    assert extra == n, (extra, n)
    assert len(d) == o + 72 * n, (len(d), o + 72 * n)
    return dict(points=n, lap_s=lap / 1000.0, length=sum(math.dist(pos[i], pos[i + 1]) for i in range(n - 1)),
                closure=math.dist(pos[-1], pos[0]), first=pos[0], last=pos[-1], bytes=len(d))


def generate(aiw, gate_xz, out_dir, spacing=2.5):
    """aiw: parse_aiw() result (needs 'wpinfo'); gate_xz: finish line (x, z) in rF1 space or None. Writes ai/ + data/ideal_line.ai."""
    info = aiw['wpinfo']
    main = [w for w in info if w['branch'] == 0]
    if len(main) < 4:
        return None
    conv = lambda w: (w['pos'][0], w['pos'][1], -w['pos'][2], w['width'][0], w['width'][1])
    dense = densify([conv(w) for w in main], True)
    if gate_xz:
        sx, sz = gate_xz[0], -gate_xz[1]
        j = min(range(len(dense)), key=lambda k: (dense[k][0] - sx) ** 2 + (dense[k][2] - sz) ** 2)
        dense = dense[j:] + dense[:j]
    pts, total, ds = resample(dense, True, spacing)
    att = analyse(pts, True, ds)
    fast = os.path.join(out_dir, 'ai', 'fast_lane.ai')
    write(fast, pts, att, ds)
    os.makedirs(os.path.join(out_dir, 'data'), exist_ok=True)
    shutil.copyfile(fast, os.path.join(out_dir, 'data', 'ideal_line.ai'))
    res = dict(points=len(pts), length=total, lap_s=att['lap_ms'] / 1000.0, pit_points=0)
    pit = sorted((w for w in info if w['branch'] == 1), key=lambda w: w['i'])
    if len(pit) >= 2 and pit[0]['ptrs'] and pit[-1]['ptrs']:
        pos_in_main = {w['i']: k for k, w in enumerate(main)}
        a, b = pit[0]['ptrs'][0], pit[-1]['ptrs'][1]
        if a in pos_in_main and b in pos_in_main:
            ka, kb, m = pos_in_main[a], pos_in_main[b], len(main)
            lead = [main[(ka - k) % m] for k in range(8, 0, -1)] + [main[ka]]
            tail = [main[kb]] + [main[(kb + k) % m] for k in range(1, 9)]
            path = [conv(w) for w in lead + pit + tail]
            ppts, ptotal, pds = resample(densify(path, False), False, spacing)
            patt = analyse(ppts, False, pds)
            write(os.path.join(out_dir, 'ai', 'pit_lane.ai'), ppts, patt, pds)
            res.update(pit_points=len(ppts), pit_length=ptotal)
    return res
