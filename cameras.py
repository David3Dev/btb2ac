"""rFactor .cam (trackside cameras) -> Assetto Corsa data/cameras.ini.

rFactor: TrackingCam = trackside, follows the car; StaticCam = trackside, fixed aim (ISI / Studio 397 camera-file docs).
AC (AC Mods forum): [HEADER] VERSION=3, CAMERA_COUNT, SET_NAME; per camera POSITION / FORWARD / UP / MIN_FOV / MAX_FOV,
IN_POINT / OUT_POINT (0..1 along the AI line, OUT of one camera = IN of the next), IS_FIXED (1 = fixed aim, 0 = follows the car).
"""
import math
import re


def _tuples(body, key):
    return [tuple(float(x) for x in m.split(',') if x.strip()) for m in re.findall(key + r'\s*=\s*\(([^)]*)\)', body)]


def parse_cam(text):
    cams = []
    for m in re.finditer(r'(TrackingCam|StaticCam)\s*=\s*(\S+)\s*\{(.*?)\}', text, re.S | re.I):
        body = re.sub(r'//[^\n]*', '', m.group(3))
        pos = _tuples(body, 'Position')
        if not pos:
            continue
        ori, fov = _tuples(body, 'Orientation'), _tuples(body, 'Fov')
        cams.append(dict(kind=m.group(1).lower(), name=m.group(2), pos=pos[0], ori=ori[0] if ori else None,
                         fov=fov[0] if fov else (50.0, 50.0), acts=_tuples(body, 'ActivationLocation'),
                         rads=[r[0] for r in _tuples(body, 'ActivationRadius') if r]))
    return cams


def _f(v):
    return ' ,'.join(f'{round(x, 6):g}' for x in v)


def _norm(v):
    l = math.sqrt(sum(x * x for x in v)) or 1.0
    return tuple(x / l for x in v)


def build_ini(cams, wps, gate_xz, height=0.0, set_name='TV 1', ground=None, fix_underground=True):
    """cams: parse_cam() result; wps: racing-line waypoints (rF1 space); gate_xz: finish line (x, z) in rF1 space or None.
    Returns (ini text, [notes])."""
    notes = []
    n = len(wps)
    cum = [0.0]
    for i in range(1, n):
        cum.append(cum[-1] + math.dist(wps[i - 1], wps[i]))
    total = cum[-1] + math.dist(wps[-1], wps[0])
    near = lambda x, z: min(range(n), key=lambda k: (wps[k][0] - x) ** 2 + (wps[k][2] - z) ** 2)
    s0 = cum[near(gate_xz[0], gate_xz[1])] if gate_xz else 0.0          # AI-line position 0 = finish line
    centre, half = [], []
    for c in cams:
        act = c['acts'][0] if c['acts'] else c['pos']
        if len(c['acts']) > 1:
            notes.append(f"{c['name']}: several activation locations, only the first one is used")
        centre.append((cum[near(act[0], act[2])] - s0) % total)
        half.append(max(c['rads'][0] if c['rads'] else 50.0, 40.0))
    order = sorted(range(len(cams)), key=lambda i: centre[i])
    bnd = [0.0]
    for k in range(1, len(order)):
        p, q = order[k - 1], order[k]
        b = (centre[p] + half[p] + centre[q] - half[q]) / 2
        bnd.append(min(max(b, centre[p]), centre[q]))
    bnd.append(total)
    fixed = []
    out = ['[HEADER]', 'VERSION=3', f'CAMERA_COUNT={len(cams)}', f'SET_NAME={set_name}', '']
    for k, i in enumerate(order):
        c = cams[i]; px, py, pz = c['pos']; flipped = False
        if fix_underground:
            gy = ground(px, pz) if ground else None
            if gy is None:
                gy = min(wps, key=lambda w: (w[0] - px) ** 2 + (w[2] - pz) ** 2)[1]
            if py < gy + 0.5:           # BTB writes camera heights below the ground: treat y as a height with the wrong sign
                fixed.append((c['name'], py)); py = gy + max(abs(py), 1.5); flipped = True
        if c['ori']:
            pitch, yaw = (-c['ori'][0] if flipped else c['ori'][0]), c['ori'][1]          # rF1 vehicle convention: forward = (-sin yaw, -cos yaw), +pitch looks down
            f = (-math.sin(yaw) * math.cos(pitch), -math.sin(pitch), -math.cos(yaw) * math.cos(pitch))
        else:
            act = c['acts'][0] if c['acts'] else (px, py, pz - 1)
            f = _norm((act[0] - px, act[1] - py, act[2] - pz))
        f = (f[0], f[1], -f[2])                              # rF1 (left-handed) -> AC (z flipped)
        up = _norm((-f[0] * f[1], 1 - f[1] * f[1], -f[2] * f[1]))
        lo, hi = sorted(c['fov'][:2])
        d = min(math.hypot(px - w[0], pz - w[2]) for w in wps[::5])
        if d > 500:
            notes.append(f"{c['name']}: {d:.0f} m from the racing line")
        out += [f'[CAMERA_{k}]', f"NAME={re.sub(r'[^A-Za-z0-9_ .-]', '', c['name']) or k}",
                f'POSITION={_f((px, py + height, -pz))}', f'FORWARD={_f(f)}', f'UP={_f(up)}',
                f'MIN_FOV={lo:g}', f'MAX_FOV={hi:g}', f'IN_POINT={round(bnd[k] / total, 6):g}', f'OUT_POINT={round(bnd[k + 1] / total, 6):g}',
                'SHADOW_SPLIT0=1.8', 'SHADOW_SPLIT1=20', 'SHADOW_SPLIT2=180', 'NEAR_PLANE=0.1', 'FAR_PLANE=5000',
                'MIN_EXPOSURE=0', 'MAX_EXPOSURE=10000', 'DOF_FACTOR=10', 'DOF_RANGE=10000', 'DOF_FOCUS=0', 'DOF_MANUAL=0',
                'SPLINE=', 'SPLINE_ROTATION=0', 'FOV_GAMMA=0', 'SPLINE_ANIMATION_LENGTH=15',
                f"IS_FIXED={1 if c['kind'] == 'staticcam' else 0}", '']
    if fixed:
        notes.append(f"{len(fixed)} camera(s) were below the ground in the .cam file (y {min(y for _, y in fixed):.1f} .. {max(y for _, y in fixed):.1f} m); "
                     "they were lifted above the ground by |y| (at least 1.5 m) and static cameras' pitch was mirrored")
    return '\n'.join(out), notes


def line_fractions(wps, gate_xz, points):
    """Position of each (x, z) along the racing line as a 0..1 fraction (finish line = 0) -> (fractions, line length in m)."""
    n = len(wps)
    cum = [0.0]
    for i in range(1, n):
        cum.append(cum[-1] + math.dist(wps[i - 1], wps[i]))
    total = cum[-1] + math.dist(wps[-1], wps[0])
    near = lambda x, z: min(range(n), key=lambda k: (wps[k][0] - x) ** 2 + (wps[k][2] - z) ** 2)
    s0 = cum[near(gate_xz[0], gate_xz[1])] if gate_xz else 0.0
    return [((cum[near(x, z)] - s0) % total) / total for x, z in points], total


def sections_ini(fractions):
    """[SECTION_n] IN/OUT/TEXT blocks (AC sectors are fractions of the AI line, 0..1)."""
    cuts = [0.0] + sorted(fractions) + [1.0]
    out = []
    for k in range(len(cuts) - 1):
        out += [f'[SECTION_{k}]', f'IN={cuts[k]:.6f}', f'OUT={cuts[k + 1]:.6f}', f'TEXT=Sector {k + 1}', '']
    return '\n'.join(out)
