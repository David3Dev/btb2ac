#!/usr/bin/env python3
"""btb2ac - convert a Bob's Track Builder *rFactor-tab* export into an Assetto Corsa (AC1) track folder.

    python btb2ac.py <export folder or .zip> [--out DIR] [--name ID] [--verify]

Reads the rFactor 1 files BTB writes (.scn/.gmt/.aiw/.tdf/.gdb + textures), writes <name>.kn5 directly
(no Blender / ksEditor needed), AC_START/AC_PIT/AC_TIME markers, data/surfaces.ini, models.ini and ui/ files.
"""
import argparse, math, os, re, shutil, struct, sys, tempfile, time, zipfile, zlib
from array import array
from collections import defaultdict, Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ailine, cameras, collision, rf1gmt, kn5

CELL = 250.0            # metres: spatial grouping cell for merged meshes
MAX_VERTS = 60000       # KN5 meshes use 16-bit indices
ALPHA_FLAG, TWO_SIDED_FLAG = 0x20, 0x800          # rF1 material flag bits seen in BTB output
SKIP = re.compile(r'^(sky|skybox\w*)$', re.I)
SPECIAL = re.compile(r'^(xfinish|xpitin|xpitout|xsector\d*)$', re.I)
BLEND_NAME = re.compile(r'glow|transp|glass', re.I)
WALL_PREFIX = ('wall', 'twal', 'safe', 'cem', 'cmwl', 'grdr')
IMG_EXT = ('.dds', '.png', '.jpg', '.jpeg')

# starting values only - tune to taste in data/surfaces.ini afterwards
_S = dict(FRICTION=0.98, DAMPING=0, WAV='', WAV_PITCH=0, FF_EFFECT='NULL', DIRT_ADDITIVE=0, BLACK_FLAG_TIME=0,
          IS_VALID_TRACK=1, SIN_HEIGHT=0, SIN_LENGTH=0, IS_PITLANE=0, VIBRATION_GAIN=0.0, VIBRATION_LENGTH=0.0)
SURFACES = {   # shaped like the stock AC defaults; starting values only - tune in data/surfaces.ini
    'ROAD':   dict(_S),
    'GRASS':  dict(_S, FRICTION=0.6, WAV='grass.wav', IS_VALID_TRACK=0, BLACK_FLAG_TIME=10, SIN_HEIGHT=0.03, SIN_LENGTH=0.5,
                   VIBRATION_GAIN=0.2, VIBRATION_LENGTH=0.6),
    'PIT':    dict(_S, IS_PITLANE=1),
    'RUMBLE': dict(_S, FRICTION=0.95, WAV='kerb.wav', WAV_PITCH=1.3, FF_EFFECT=1, VIBRATION_GAIN=0.8, VIBRATION_LENGTH=0.7),
    'GRAVEL': dict(_S, FRICTION=0.83, DAMPING=0.15, DIRT_ADDITIVE=1, IS_VALID_TRACK=0),
    'SAND':   dict(_S, FRICTION=0.7, DAMPING=0.3, DIRT_ADDITIVE=1, IS_VALID_TRACK=0, BLACK_FLAG_TIME=10),
    'WALL':   dict(_S, FRICTION=0.2, IS_VALID_TRACK=0),
}
NAME_OVERRIDES = {'rmbl': 'RUMBLE', 'rdcp': 'RUMBLE'}   # BTB marks rumble strips as ordinary legal road in the TDF
log_lines = []
_sink = print
_TMP = []


def set_log_sink(fn):
    """Send progress lines to `fn(str)` instead of stdout (used by the GUI)."""
    global _sink
    _sink = fn


def log(*a):
    s = ' '.join(str(x) for x in a)
    _sink(s); log_lines.append(s)


# ----------------------------------------------------------------------------- rFactor text formats
def read_text(p):
    with open(p, encoding='latin-1') as f:
        return f.read().replace('\r', '')


def parse_scn(text):
    out = []
    for m in re.finditer(r'Instance\s*=\s*(\S+)\s*\{(.*?)\}', text, re.S | re.I):
        body = re.sub(r'//[^\n]*', '', m.group(2))
        mf = re.search(r'MeshFile\s*=\s*(\S+)', body, re.I)
        def flag(k, default=False):
            mm = re.search(k + r'\s*=\s*(\w+)', body, re.I)
            return default if not mm else mm.group(1).lower() == 'true'
        out.append(dict(name=m.group(1), mesh=mf.group(1) if mf else None, coll=flag('CollTarget'),
                        hat=flag('HATTarget'), render=flag('Render', True)))
    return out


def parse_tdf(text):
    """-> list of (material-name prefixes, AC surface key)"""
    rules = []
    for blk in re.split(r'\n\s*\[FEEDBACK\]', text)[1:]:
        lines = [l for l in blk.split('\n') if l.strip() and not l.strip().startswith('//')]
        if not lines:
            continue
        attrs = dict(re.findall(r'(\w+)=(\S+)', lines[0]))
        mm = re.search(r'Materials\s*=\s*([^\n/]+)', blk)
        if not mm:
            continue
        names = [x.strip().lower() for x in mm.group(1).split(',') if x.strip()]
        low = blk.lower()
        legal = attrs.get('Legal', 'false').lower() == 'true'
        try:
            res = float(attrs.get('Resistance', '0'))
        except ValueError:
            res = 0.0
        if legal:
            key = 'RUMBLE' if 'rumble' in attrs.get('Dry', '').lower() else 'ROAD'
        elif 'skidgreen' in low:
            key = 'GRASS'
        elif res >= 10000:
            key = 'SAND'
        else:
            key = 'GRAVEL'
        rules += [(n, key) for n in names]
    return rules


def surface_for(mat_name, rules):
    n = mat_name.lower()
    for pre, key in NAME_OVERRIDES.items():
        if n.startswith(pre):
            return key
    best = None
    for pre, key in rules:
        if n.startswith(pre) and (best is None or len(pre) > len(best[0])):
            best = (pre, key)
    if n.startswith(WALL_PREFIX) and (best is None or best[1] != 'ROAD'):
        return 'WALL'
    return best[1] if best else None


def vec(s):
    return tuple(float(x) for x in s.split(','))


def parse_aiw(text):
    def section(name):
        m = re.search(r'^\[%s\]\n(.*?)(?=^\[|\Z)' % name, text, re.S | re.M)
        return m.group(1) if m else ''
    grid = [(int(i), vec(p), vec(o)) for i, p, o in
            re.findall(r'GridIndex=(\d+)\s*\nPos=\(([^)]*)\)\s*\nOri=\(([^)]*)\)', section('GRID'))]
    pits = [(int(i), vec(p), vec(o)) for i, p, o in
            re.findall(r'TeamIndex=(\d+)\s*\nPitPos=\(([^)]*)\)\s*\nPitOri=\(([^)]*)\)', section('PITS'))]
    wps, widths, pitwps, wpinfo = [], [], [], []
    body = text[text.find('[Waypoint]'):] if '[Waypoint]' in text else ''
    for blk in re.split(r'\nwp_pos=', body)[1:]:
        br = re.search(r'wp_branchID=\((\d+)\)', blk)
        p = re.match(r'\(([^)]*)\)', blk)
        if p:
            ptr, wd = re.search(r'WP_PTRS=\(([^)]*)\)', blk), re.search(r'wp_width=\(([^)]*)\)', blk)
            wpinfo.append(dict(i=len(wpinfo), branch=int(br.group(1)) if br else 0, pos=vec(p.group(1)),
                               ptrs=[int(float(x)) for x in ptr.group(1).split(',')] if ptr else [],
                               width=vec(wd.group(1))[:2] if wd else (3.0, 3.0)))
        if p and br and br.group(1) == '1':
            pitwps.append(vec(p.group(1)))
        if br and br.group(1) != '0':
            continue            # branch 0 = racing line; other branches are pit-lane / grid / pit-box points
        if p:
            wps.append(vec(p.group(1)))
            w = re.search(r'wp_width=\(([^)]*)\)', blk)
            if w: widths.append(vec(w.group(1))[:2])
    m = re.search(r'lap_length=([\d.]+)', text)
    sectors = [float(x) for x in re.findall(r'sector_\d_length=([\d.]+)', text)]
    return dict(wpinfo=wpinfo, sectors=sectors, grid=sorted(grid), pits=sorted(pits), wps=wps, pitwps=pitwps, widths=widths, lap=float(m.group(1)) if m else 0.0)


def calibrate_heading(grid, wps):
    """Return f(yaw)->(fx,fz) in rF1 space: the sign convention whose heading best matches the racing-line direction."""
    cands = {'(sin,cos)': lambda y: (math.sin(y), math.cos(y)), '(-sin,cos)': lambda y: (-math.sin(y), math.cos(y)),
             '(sin,-cos)': lambda y: (math.sin(y), -math.cos(y)), '(-sin,-cos)': lambda y: (-math.sin(y), -math.cos(y))}
    if len(wps) < 4 or not grid:
        return cands['(-sin,-cos)'], 'assumed (-sin,-cos) (no racing line found)'
    score = dict.fromkeys(cands, 0.0); cnt = 0
    for _, p, o in grid[:8]:
        j = min(range(len(wps)), key=lambda k: (wps[k][0] - p[0]) ** 2 + (wps[k][2] - p[2]) ** 2)
        q, r = wps[(j + 3) % len(wps)], wps[j]
        dx, dz = q[0] - r[0], q[2] - r[2]; l = math.hypot(dx, dz) or 1.0
        for k, f in cands.items():
            fx, fz = f(o[1]); score[k] += (dx * fx + dz * fz) / l
        cnt += 1
    best = max(score, key=score.get)
    return cands[best], f'forward = {best} of the AIW yaw [match with racing line {score[best] / cnt:.2f}]'


# ----------------------------------------------------------------------------- materials / textures
def png_bytes(w, h, rgba):
    raw = b''.join(b'\x00' + bytes(rgba[y * w * 4:(y + 1) * w * 4]) for y in range(h))
    def ch(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
            + ch(b'IDAT', zlib.compress(raw, 9)) + ch(b'IEND', b''))


_ALPHA_CACHE = {}


def dds_alpha_kind(path):
    """'none' | 'cutout' | 'blend' from the real alpha channel of a DDS (samples blocks of DXT1/3/5 or 32-bit RGBA)."""
    if path in _ALPHA_CACHE:
        return _ALPHA_CACHE[path]
    kind = 'none'
    try:
        with open(path, 'rb') as f:
            d = f.read()
        if d[:4] == b'DDS ':
            h, w = struct.unpack_from('<II', d, 12); fcc = d[84:88]; amask = struct.unpack_from('<I', d, 104)[0]
            bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4); data = memoryview(d)[128:]; vals = []
            if fcc in (b'DXT1', b'DXT3', b'DXT5'):
                bs = 8 if fcc == b'DXT1' else 16; nb = bw * bh; step = max(1, nb // 1500)
                for bi in range(0, nb, step):
                    o = bi * bs
                    if o + bs > len(data): break
                    if fcc == b'DXT1':
                        c0, c1, idx = struct.unpack_from('<HHI', data, o)
                        vals += [0 if (idx >> (2 * k)) & 3 == 3 else 255 for k in range(16)] if c0 <= c1 else [255] * 16
                    elif fcc == b'DXT3':
                        a = struct.unpack_from('<Q', data, o)[0]; vals += [((a >> (4 * k)) & 15) * 17 for k in range(16)]
                    else:
                        a0, a1 = data[o], data[o + 1]; bits = int.from_bytes(data[o + 2:o + 8], 'little')
                        pal = [a0, a1] + ([((6 - i) * a0 + (1 + i) * a1) // 7 for i in range(6)] if a0 > a1
                                          else [((4 - i) * a0 + (1 + i) * a1) // 5 for i in range(4)] + [0, 255])
                        vals += [pal[(bits >> (3 * k)) & 7] for k in range(16)]
            elif amask:
                step = max(1, (w * h) // 20000); vals = [data[4 * i + 3] for i in range(0, w * h, step) if 4 * i + 3 < len(data)]
            if vals:
                n = len(vals); low = sum(v < 64 for v in vals) / n; mid = sum(32 <= v <= 224 for v in vals) / n
                if low >= 0.01 or mid >= 0.02:
                    kind = 'cutout' if mid < 0.5 else 'blend'
    except Exception:
        kind = 'none'
    _ALPHA_CACHE[path] = kind
    return kind


class MatLib:
    def __init__(self, tex_dirs, warn):
        self.index = {}
        for d in tex_dirs:
            for f in os.listdir(d):
                self.index.setdefault(f.lower(), os.path.join(d, f))
        self.mats, self.keys, self.used_tex, self.warn = [], {}, {}, warn
        self.missing = set()

    def get(self, gm):
        tex = (gm.diffuse or '').lower()
        path = self.index.get(tex)
        if tex.endswith('.tga') or tex.endswith('.bmp'):
            self.warn(f'texture {gm.diffuse} is {tex[-4:]} (not supported in KN5 here) -> placeholder')
            path = None
        if path is None:
            self.missing.add(gm.diffuse)
            texname = '__missing.png'
        else:
            texname = os.path.basename(path)
            self.used_tex[texname] = path
        two = bool(gm.flags & TWO_SIDED_FLAG)
        kind = dds_alpha_kind(path) if (gm.flags & (ALPHA_FLAG | TWO_SIDED_FLAG)) and path and path.lower().endswith('.dds') else 'none'
        mode = 'opaque' if kind == 'none' else ('blend' if (kind == 'blend' or BLEND_NAME.search(texname)) else 'cutout')
        key = (texname.lower(), mode)
        if key not in self.keys:
            stem = os.path.splitext(texname)[0]
            name = stem + {'opaque': '', 'cutout': '_AT', 'blend': '_A'}[mode]
            while name in {m.name for m in self.mats}:
                name += '_'
            props = {'ksAmbient': 0.45, 'ksDiffuse': 0.35, 'ksSpecular': 0.0, 'ksSpecularEXP': 1.0, 'ksEmissive': (0.0, 0.0, 0.0)}
            if mode == 'opaque':
                m = kn5.Material(name, 'ksPerPixel', 0, False, 0, props, [('txDiffuse', texname)])
            elif mode == 'cutout':
                props['ksAlphaRef'] = 0.5
                m = kn5.Material(name, 'ksPerPixelAT', 0, True, 0, props, [('txDiffuse', texname)])
            else:
                m = kn5.Material(name, 'ksPerPixelAlpha', 1, False, 1, props, [('txDiffuse', texname)])
            self.keys[key] = len(self.mats); self.mats.append(m)
        return self.keys[key], mode, two


GROUND = ('ROAD', 'PIT', 'RUMBLE', 'GRASS', 'GRAVEL', 'SAND')


class Nearest:
    """Nearest driving point (racing line + pit lane) via a coarse grid."""
    def __init__(self, pts, cell=40.0):
        self.c, self.g = cell, defaultdict(list)
        for p in pts:
            self.g[(int(p[0] // cell), int(p[2] // cell))].append(p)

    def near(self, x, z):
        if not self.g: return None
        cx, cz = int(x // self.c), int(z // self.c); best, bd = None, 1e18
        for r in range(0, 8):
            for dx in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if max(abs(dx), abs(dz)) == r:
                        for p in self.g.get((cx + dx, cz + dz), ()):
                            d = (p[0] - x) ** 2 + (p[2] - z) ** 2
                            if d < bd: bd, best = d, p
            if best is not None and bd <= (r * self.c) ** 2: break
        return best


def _tri_cross(P, a, b, c):
    v0, v1, v2 = P[3 * a:3 * a + 3], P[3 * b:3 * b + 3], P[3 * c:3 * c + 3]
    u = (v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]); w = (v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2])
    cr = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
    return cr, math.sqrt(cr[0] ** 2 + cr[1] ** 2 + cr[2] ** 2), v0, v1, v2


def split_steep(mesh, thr=0.5):
    """Split a mesh's triangles into (flat enough to drive on, too steep to drive on: slope > ~60 degrees)."""
    flat, steep = array('H'), array('H'); I = mesh.idx
    for k in range(0, len(I) - 2, 3):
        cr, l, *_ = _tri_cross(mesh.pos, I[k], I[k + 1], I[k + 2])
        (steep if l > 1e-9 and abs(cr[1]) / l < thr else flat).extend(I[k:k + 3])
    return flat, steep


def wall_faces_away(mesh, nearest):
    """True if most vertical faces of the mesh point away from the nearest driving line (visible side = -cross in rF1 CW winding)."""
    P, I = mesh.pos, mesh.idx; toward = away = 0
    ntri = len(I) // 3; step = max(1, ntri // 80)
    for t in range(0, ntri, step):
        cr, l, v0, v1, v2 = _tri_cross(P, I[3 * t], I[3 * t + 1], I[3 * t + 2])
        if l < 1e-9 or abs(cr[1]) / l > 0.7: continue
        mx, mz = (v0[0] + v1[0] + v2[0]) / 3, (v0[2] + v1[2] + v2[2]) / 3
        q = nearest.near(mx, mz)
        if q is None: continue
        d = -(cr[0] * (q[0] - mx) + cr[2] * (q[2] - mz))
        toward += d > 0; away += d < 0
    return away > toward


# ----------------------------------------------------------------------------- geometry assembly
def tangents_from(N):
    T = array('f', bytes(4 * len(N)))
    for i in range(0, len(N), 3):
        nx, ny, nz = N[i], N[i + 1], N[i + 2]
        tx, ty, tz = 1 - nx * nx, -ny * nx, -nz * nx
        l = math.sqrt(tx * tx + ty * ty + tz * tz)
        if l < 1e-4:
            tx, ty, tz, l = 0.0, 0.0, -1.0, 1.0
        T[i], T[i + 1], T[i + 2] = tx / l, ty / l, tz / l
    return T


def assemble(items):
    """items: [(GmtMesh, flip)] -> (interleaved vertex floats, uint16 indices) in AC space."""
    P, N, UV, I = array('f'), array('f'), array('f'), array('H')
    for mesh, flip in items:
        off = len(P) // 3
        P.extend(mesh.pos); UV.extend(mesh.uv)
        if flip:
            N.extend(array('f', (-v for v in mesh.nrm)))
            idx = mesh.idx
            for k in range(0, len(idx) - 2, 3):
                I.extend((idx[k] + off, idx[k + 2] + off, idx[k + 1] + off))
        else:
            N.extend(mesh.nrm)
            I.extend(array('H', (i + off for i in mesh.idx)))
    P[2::3] = array('f', (-v for v in P[2::3]))      # rF1 left-handed Y-up -> AC right-handed Y-up (-Z forward)
    N[2::3] = array('f', (-v for v in N[2::3]))
    n = len(P) // 3
    T = tangents_from(N)
    V = array('f', bytes(44 * n))
    V[0::11], V[1::11], V[2::11] = P[0::3], P[1::3], P[2::3]
    V[3::11], V[4::11], V[5::11] = N[0::3], N[1::3], N[2::3]
    V[6::11], V[7::11] = UV[0::2], UV[1::2]
    V[8::11], V[9::11], V[10::11] = T[0::3], T[1::3], T[2::3]
    return V, I


def winding_ok(V, I, samples=400):
    good = bad = 0
    for k in range(0, min(len(I) - 2, samples * 3), 3):
        a, b, c = I[k], I[k + 1], I[k + 2]
        pa, pb, pc = V[11 * a:11 * a + 3], V[11 * b:11 * b + 3], V[11 * c:11 * c + 3]
        u = [pb[i] - pa[i] for i in range(3)]; v = [pc[i] - pa[i] for i in range(3)]
        cr = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        d = cr[0] * V[11 * a + 3] + cr[1] * V[11 * a + 4] + cr[2] * V[11 * a + 5]
        if d > 0: good += 1
        elif d < 0: bad += 1
    return good, bad


# ----------------------------------------------------------------------------- PNG outline helpers
def draw_line(buf, w, h, x0, y0, x1, y1, col, t=2):
    dx, dy = abs(x1 - x0), -abs(y1 - y0); sx = 1 if x0 < x1 else -1; sy = 1 if y0 < y1 else -1; err = dx + dy
    while True:
        for ox in range(-t, t + 1):
            for oy in range(-t, t + 1):
                px, py = x0 + ox, y0 + oy
                if 0 <= px < w and 0 <= py < h:
                    buf[(py * w + px) * 4:(py * w + px) * 4 + 4] = bytes(col)
        if x0 == x1 and y0 == y1: break
        e2 = 2 * err
        if e2 >= dy: err += dy; x0 += sx
        if e2 <= dx: err += dx; y0 += sy


def outline_png(pts, w, h, bg, col, t):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    sc = min((w - 40) / max(max(xs) - min(xs), 1), (h - 40) / max(max(ys) - min(ys), 1))
    ox = (w - (max(xs) - min(xs)) * sc) / 2 - min(xs) * sc; oy = (h - (max(ys) - min(ys)) * sc) / 2 - min(ys) * sc
    buf = bytearray(bytes(bg) * (w * h))
    q = [(int(x * sc + ox), int(y * sc + oy)) for x, y in pts]
    for a, b in zip(q, q[1:] + q[:1]):
        draw_line(buf, w, h, a[0], a[1], b[0], b[1], col, t)
    return png_bytes(w, h, buf)


# ----------------------------------------------------------------------------- main conversion
def find_export(src):
    tmp = None
    if os.path.isfile(src) and src.lower().endswith('.zip'):
        tmp = tempfile.mkdtemp(prefix='btb2ac_'); _TMP.append(tmp)
        log(f'extracting {src} ...')
        with zipfile.ZipFile(src) as z:
            z.extractall(tmp)
        src = tmp
    scns = []
    for r, _, fs in os.walk(src):
        scns += [os.path.join(r, f) for f in fs if f.lower().endswith('.scn')]
    if not scns:
        raise SystemExit('no .scn found - export from the *rFactor* tab of BTB')
    if len(scns) > 1:
        log('WARNING: several .scn files, using', scns[0])
    return scns[0], tmp


def _overlaps(a, b, p=os.path):
    """True if folder a is inside b or the other way round (False when they are on different drives)."""
    a, b = p.normcase(p.abspath(a)), p.normcase(p.abspath(b))
    try:
        return p.commonpath([a, b]) in (a, b)
    except ValueError:          # Windows: paths on different drives
        return False


def put_png(src, dst):
    """Copy a PNG into the track (converted with Pillow if it is another image type and Pillow is installed)."""
    with open(src, 'rb') as f:
        data = f.read()
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        try:
            import io
            from PIL import Image
            buf = io.BytesIO(); Image.open(io.BytesIO(data)).convert('RGBA').save(buf, 'PNG'); data = buf.getvalue()
        except ImportError:
            raise SystemExit(f'{os.path.basename(src)} is not a PNG file - convert it to PNG first (or install Pillow).')
    with open(dst, 'wb') as f:
        f.write(data)


def ground_height_fn(groups, cell=20.0):
    """Height of the driveable surface under (x, z) in rF1 space (highest hit) or None."""
    G = defaultdict(list)
    for (key, mi, c_), items in groups.items():
        if key not in GROUND:
            continue
        for mesh, flip in items:
            P, I = mesh.pos, mesh.idx
            for k in range(0, len(I) - 2, 3):
                v = tuple(tuple(P[3 * i:3 * i + 3]) for i in I[k:k + 3])
                xs, zs = [q[0] for q in v], [q[2] for q in v]
                for cx in range(int(min(xs) // cell), int(max(xs) // cell) + 1):
                    for cz in range(int(min(zs) // cell), int(max(zs) // cell) + 1):
                        G[(cx, cz)].append(v)

    def fn(x, z):
        best = None
        for a_, b_, c in G.get((int(x // cell), int(z // cell)), ()):
            d = (b_[2] - c[2]) * (a_[0] - c[0]) + (c[0] - b_[0]) * (a_[2] - c[2])
            if abs(d) < 1e-9:
                continue
            l1 = ((b_[2] - c[2]) * (x - c[0]) + (c[0] - b_[0]) * (z - c[2])) / d
            l2 = ((c[2] - a_[2]) * (x - c[0]) + (a_[0] - c[0]) * (z - c[2])) / d
            if min(l1, l2, 1 - l1 - l2) >= -1e-6:
                y = l1 * a_[1] + l2 * b_[1] + (1 - l1 - l2) * c[1]
                if best is None or y > best:
                    best = y
        return best
    return fn


def make_pit_test(aiw, gates, width, zone='gates'):
    """f(tri) -> True for road triangles (three (x, y, z) vertices, rF1 space) that form the pit lane: they lie under the pit lane path between the
    xpitin / xpitout gates but not under the racing line (plus nearby road that is closer to the pit lane than to the racing line)."""
    pit = sorted((w for w in aiw['wpinfo'] if w['branch'] == 1), key=lambda w: w['i'])
    if len(pit) < 3:
        return None
    if zone == 'gates' and 'xpitin' in gates and 'xpitout' in gates:
        near = lambda g: min(range(len(pit)), key=lambda k: (pit[k]['pos'][0] - g[0]) ** 2 + (pit[k]['pos'][2] - g[1]) ** 2)
        i0, i1 = sorted((near(gates['xpitin']), near(gates['xpitout'])))
        pit = pit[i0:i1 + 1]
    corridor, main = [w['pos'] for w in pit], aiw['wps']
    x0, x1 = min(p[0] for p in corridor) - width, max(p[0] for p in corridor) + width
    z0, z1 = min(p[2] for p in corridor) - width, max(p[2] for p in corridor) + width
    CELL_ = 15.0

    def grid(poly, offsets):
        g = defaultdict(list)
        for a_, b_ in zip(poly, poly[1:]):
            dx, dz = b_[0] - a_[0], b_[2] - a_[2]; l = math.hypot(dx, dz) or 1e-9
            for k in range(max(1, int(l))):
                t = k / max(1, int(l))
                for off in offsets:
                    x, z = a_[0] + dx * t - dz / l * off, a_[2] + dz * t + dx / l * off
                    g[(int(x // CELL_), int(z // CELL_))].append((x, z))
        return g
    pit_g, main_g = grid(corridor, (-2.0, 0.0, 2.0)), grid(main, (0.0,))

    def inside(tri, g):
        a_, b_, c = tri
        xs, zs = (a_[0], b_[0], c[0]), (a_[2], b_[2], c[2])
        d = (b_[2] - c[2]) * (a_[0] - c[0]) + (c[0] - b_[0]) * (a_[2] - c[2])
        if abs(d) < 1e-9:
            return False
        for cx in range(int(min(xs) // CELL_), int(max(xs) // CELL_) + 1):
            for cz in range(int(min(zs) // CELL_), int(max(zs) // CELL_) + 1):
                for x, z in g.get((cx, cz), ()):
                    l1 = ((b_[2] - c[2]) * (x - c[0]) + (c[0] - b_[0]) * (z - c[2])) / d
                    l2 = ((c[2] - a_[2]) * (x - c[0]) + (a_[0] - c[0]) * (z - c[2])) / d
                    if min(l1, l2, 1 - l1 - l2) >= 0:
                        return True
        return False

    def dist(poly, x, z):
        best = 1e18
        for a_, b_ in zip(poly, poly[1:]):
            dx, dz = b_[0] - a_[0], b_[2] - a_[2]; l2 = dx * dx + dz * dz or 1e-9
            t = max(0.0, min(1.0, ((x - a_[0]) * dx + (z - a_[2]) * dz) / l2))
            best = min(best, (x - a_[0] - t * dx) ** 2 + (z - a_[2] - t * dz) ** 2)
        return math.sqrt(best)

    def test(tri):
        cx, cz = (tri[0][0] + tri[1][0] + tri[2][0]) / 3, (tri[0][2] + tri[1][2] + tri[2][2]) / 3
        if not (x0 - 10 <= cx <= x1 + 10 and z0 - 10 <= cz <= z1 + 10):
            return False
        if zone == 'full' and dist(main, cx, cz) < 4.5:
            return False                                   # entry/exit lanes: stay clear of the racing line's own track width
        if inside(tri, main_g):
            return False                                   # never limit the speed on the racing line
        if inside(tri, pit_g):
            return True
        d = dist(corridor, cx, cz)
        return d <= width and d < dist(main, cx, cz) - 0.5
    return test


def default_track_id(folder_name):
    return re.sub(r'[^a-z0-9_]+', '_', folder_name.lower()).strip('_') or 'track'


def peek_export(src):
    """Look inside a folder or .zip without extracting -> (track folder name, layout name). Raises ValueError."""
    paths = []
    if os.path.isfile(src) and src.lower().endswith('.zip'):
        with zipfile.ZipFile(src) as z:
            paths = [n.replace('\\', '/') for n in z.namelist() if n.lower().endswith('.scn')]
    elif os.path.isdir(src):
        seen = 0
        for r, _, fs in os.walk(src):
            seen += len(fs)
            hit = [os.path.join(r, f).replace('\\', '/') for f in fs if f.lower().endswith('.scn')]
            if hit or seen > 50000:
                paths = hit; break
    else:
        raise ValueError('Choose a BTB export folder or a .zip file.')
    if not paths:
        raise ValueError('No .scn file found - export from the rFactor tab of BTB.')
    parts = paths[0].split('/')
    layout = os.path.splitext(parts[-1])[0]
    return (parts[-3] if len(parts) >= 3 else layout), layout


def make_options(src, **kw):
    import argparse as _ap
    d = dict(src=src, out=None, name=None, title=None, author='', spawn_height=1.0, hotlap_distance=30.0, double_sided='alpha',
             walls='proxy', collision_range=120.0, steep_to_wall=False, ai_lines=True, ai_spacing=2.5, pit_limiter=True, pit_width=7.0, pit_zone='gates', sections=True, cameras=True, camera_fix=True, camera_height=0.0, verify=False, description='', tags='circuit', country='', city='', lat='', lon='',
             run='', length='', width='', pitboxes='', preview=None, outline=None)
    d.update(kw)
    return _ap.Namespace(**d)


def convert(a):
    """Run a conversion and return the output folder. Raises SystemExit(message) for user-level errors."""
    log_lines.clear()
    try:
        return _convert(a)
    finally:
        while _TMP:
            shutil.rmtree(_TMP.pop(), ignore_errors=True)


def _convert(a):
    t0 = time.time()
    scn_path, tmp = find_export(a.src)
    layout = os.path.dirname(scn_path); root = os.path.dirname(layout)
    base = os.path.splitext(os.path.basename(scn_path))[0]
    name = a.name or default_track_id(os.path.basename(root))[:32]
    if not re.fullmatch(r'[a-z0-9_]{1,32}', name):
        raise SystemExit('The track ID must be 1-32 characters: lowercase letters, digits and underscores only.')
    out = os.path.abspath(a.out or os.path.join('ac_tracks', name))
    if _overlaps(out, root):
        raise SystemExit('output folder must not be inside (or contain) the BTB export folder')
    os.makedirs(os.path.join(out, 'data'), exist_ok=True); os.makedirs(os.path.join(out, 'ui'), exist_ok=True)
    os.makedirs(os.path.join(out, 'ai'), exist_ok=True)
    warns = []
    def warn(m):
        if m not in warns: warns.append(m)

    inst = parse_scn(read_text(scn_path))
    tdf = os.path.join(layout, base + '.tdf')
    rules = parse_tdf(read_text(tdf)) if os.path.exists(tdf) else []
    aiw_p = os.path.join(layout, base + '.aiw')
    aiw = parse_aiw(read_text(aiw_p)) if os.path.exists(aiw_p) else dict(grid=[], pits=[], wps=[], lap=0.0)
    log(f'layout {base}: {len(inst)} SCN instances, {len(rules)} TDF material rules, '
        f'{len(aiw["grid"])} grid slots, {len(aiw["pits"])} pit boxes, {len(aiw["wps"])} AI waypoints')

    gmt_index = {f.lower(): os.path.join(layout, f) for f in os.listdir(layout) if f.lower().endswith('.gmt')}
    lib = MatLib([layout, root], warn)
    groups = defaultdict(list); special = {}
    pit_test = None
    if a.pit_limiter and aiw['wpinfo']:
        gates_ = {}
        for it_ in inst:
            if it_['mesh'] and re.fullmatch(r'xpit(in|out)', it_['name'], re.I) and it_['mesh'].lower() in gmt_index:
                g_ = rf1gmt.load(gmt_index[it_['mesh'].lower()])
                if g_.meshes and g_.meshes[0].pos:
                    P_ = g_.meshes[0].pos; gates_[it_['name'].lower()] = (sum(P_[0::3]) / (len(P_) // 3), sum(P_[2::3]) / (len(P_) // 3))
        pit_test = make_pit_test(aiw, gates_, a.pit_width, a.pit_zone)
    nearest = Nearest(aiw['wps'] + aiw['pitwps']); proxy_tris, proxy_stat = [], Counter()
    stats = Counter(); prefix_map = Counter()
    for it in inst:
        if not it['mesh'] or SKIP.match(it['name']):
            continue
        is_special = bool(SPECIAL.match(it['name']))
        if not it['render'] and not is_special:
            continue
        p = gmt_index.get(it['mesh'].lower())
        if not p:
            warn(f"missing GMT {it['mesh']}"); continue
        g = rf1gmt.load(p)
        if is_special:
            special[it['name'].lower()] = g; continue
        phys_kind = 'HAT' if it['hat'] else ('COLL' if it['coll'] else None)
        for mesh in g.meshes:
            nv = len(mesh.pos) // 3
            if nv == 0 or not mesh.idx:
                continue
            if max(abs(v) for v in mesh.pos) > 1e5:
                warn(f"{it['name']}: skipped mesh with absurd coordinates"); continue
            if mesh.material >= len(g.materials):
                warn(f"{it['name']}: bad material index"); continue
            gm = g.materials[mesh.material]
            mi, mode, two = lib.get(gm)
            key = None
            want_proxy = False
            if phys_kind == 'COLL':
                if a.walls == 'proxy':
                    want_proxy = True
                else:
                    key = 'WALL'
            elif phys_kind == 'HAT':
                key = surface_for(gm.name, rules)
                if key is None:
                    key = 'GRASS'; warn(f'material "{gm.name}" not in TDF -> GRASS')
                prefix_map[(gm.name[:4].lower(), key)] += 1
            mesh.src = it['name']
            if want_proxy:
                tr_, st_ = collision.wall_triangles(mesh, nearest, a.collision_range)
                proxy_tris.extend(t_ + (it['name'],) for t_ in tr_); proxy_stat.update(st_)
            parts = [(key, mesh)]
            if a.steep_to_wall and key in GROUND:
                flat, steep = split_steep(mesh)
                if steep:
                    stats['steep faces -> WALL'] += len(steep) // 3
                    parts = ([(key, rf1gmt.GmtMesh(mesh.pos, mesh.nrm, mesh.uv, flat, mesh.material))] if flat else []) + \
                            [('WALL', rf1gmt.GmtMesh(mesh.pos, mesh.nrm, mesh.uv, steep, mesh.material))]
                    for _, pm in parts: pm.src = it['name']
            if pit_test is not None:
                newparts = []
                for pkey, pm in parts:
                    if pkey == 'ROAD':
                        pit_i, rest_i, P_, I_ = array('H'), array('H'), pm.pos, pm.idx
                        for k_ in range(0, len(I_) - 2, 3):
                            tri_ = tuple(tuple(P_[3 * i_:3 * i_ + 3]) for i_ in I_[k_:k_ + 3])
                            (pit_i if pit_test(tri_) else rest_i).extend(I_[k_:k_ + 3])
                        if pit_i:
                            stats['pit lane triangles'] += len(pit_i) // 3
                            for kk_, ii_ in (('PIT', pit_i), ('ROAD', rest_i)):
                                if ii_:
                                    q_ = rf1gmt.GmtMesh(pm.pos, pm.nrm, pm.uv, ii_, pm.material); q_.src = it['name']; newparts.append((kk_, q_))
                            continue
                    newparts.append((pkey, pm))
                parts = newparts
            for pkey, pm in parts:
                xs, zs = pm.pos[0::3], pm.pos[2::3]
                cell = (int(math.floor((min(xs) + max(xs)) / 2 / CELL)), int(math.floor((min(zs) + max(zs)) / 2 / CELL)))
                lst = groups[(pkey, mi, cell)]
                if pkey == 'WALL':
                    wmode = 'face' if a.walls == 'proxy' else a.walls
                    if wmode == 'double':
                        lst += [(pm, False), (pm, True)]; stats['walls doubled'] += 1
                    elif wmode == 'face' and wall_faces_away(pm, nearest):
                        lst.append((pm, True)); stats['walls flipped'] += 1
                    else:
                        lst.append((pm, False))
                else:
                    lst.append((pm, False))
                    if pkey is None and ((two and mode != 'opaque' and a.double_sided in ('alpha', 'all')) or (two and a.double_sided == 'all')):
                        lst.append((pm, True)); stats['two-sided duplicated'] += 1
            stats['source meshes'] += 1
    log(f'read {stats["source meshes"]} meshes from {len(inst)} instances in {time.time() - t0:.1f}s')

    nodes, counters, nodemap = [], Counter(), []; phys_stats = Counter(); good = bad = 0
    for (key, mi, cell), items in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1], kv[0][2])):
        mat = lib.mats[mi]
        chunk, nv = [], 0
        def flush():
            nonlocal chunk, nv, good, bad
            if not chunk: return
            V, I = assemble(chunk)
            g_, b_ = winding_ok(V, I); good += g_; bad += b_
            if key:
                counters[key] += 1; nm = f'{counters[key]}{key}'
            else:
                counters[mat.name] += 1; nm = 'vis_' + re.sub(r'[^A-Za-z0-9_]+', '_', mat.name) + f'_{counters[mat.name]}'
            ground = key in GROUND
            nodes.append(kn5.MeshNode(nm, V, I, mi, cast_shadows=not ground, transparent=(mat.blend == 1)))
            phys_stats[key or 'visual'] += len(I) // 3
            nodemap.append((nm, mat.name, len(I) // 3, sorted({m_.src for m_, _ in chunk if m_.src})[:8]))
            chunk, nv = [], 0
        for mesh, flip in items:
            n = len(mesh.pos) // 3
            if nv + n > MAX_VERTS: flush()
            chunk.append((mesh, flip)); nv += n
        flush()
    if proxy_tris:
        kept = collision.dedupe(proxy_tris)
        col_mi = len(lib.mats)
        lib.mats.append(kn5.Material('collision', 'ksPerPixel', 0, False, 0, {'ksAmbient': 0.4, 'ksDiffuse': 0.4, 'ksSpecular': 0.0,
                                                                              'ksSpecularEXP': 1.0, 'ksEmissive': (0.0, 0.0, 0.0)}, []))
        okf = 0
        for mesh_, srcs in collision.to_meshes(kept, CELL, MAX_VERTS // 3):
            V, I = assemble([(mesh_, False)])
            g_, b_ = winding_ok(V, I); okf += g_; good += g_; bad += b_
            counters['WALL'] += 1; nm = f"{counters['WALL']}WALL"
            nodes.append(kn5.MeshNode(nm, V, I, col_mi, cast_shadows=False, transparent=False, renderable=False))
            nodemap.append((nm, 'collision (hidden)', len(I) // 3, srcs[:8])); phys_stats['WALL (hidden collision)'] += len(I) // 3
        log(f'collision walls: {len(kept)} triangles kept of {len(proxy_tris)} candidates ({len(proxy_tris) - len(kept)} overlapping duplicates removed); '
            + ', '.join(f'{k} {v}' for k, v in sorted(proxy_stat.items())))
    if pit_test is not None:
        log(f"pit lane: {stats['pit lane triangles']} road triangles marked PIT (IS_PITLANE=1 speed limiter zone between the xpitin and xpitout gates)")
    log(f'{len(nodes)} mesh nodes, triangles by class: {dict(phys_stats)}')
    log('materials:', dict(Counter(('opaque' if m.shader == 'ksPerPixel' else 'cutout' if m.shader == 'ksPerPixelAT' else 'blend') for m in lib.mats)),
        '| back faces added:', stats['two-sided duplicated'], '| walls flipped to face the track:', stats['walls flipped'],
        'doubled:', stats['walls doubled'], '| steep faces moved to WALL:', stats['steep faces -> WALL'])
    log(f'winding check after conversion (cross(AC) . normal > 0 is correct): good={good} bad={bad}')

    # ---- markers
    forward_of, how = calibrate_heading(aiw['grid'], aiw['wps'])
    log('heading convention:', how)
    def conv(p): return (p[0], p[1] + a.spawn_height, -p[2])
    def fwd_ac(yaw):
        fx, fz = forward_of(yaw); return (fx, -fz)
    markers, wps = [], aiw['wps']
    for i, p, o in aiw['grid']:
        markers.append(kn5.DummyNode(f'AC_START_{i}', kn5.frame_matrix(conv(p), fwd_ac(o[1]))))
    for i, p, o in aiw['pits']:
        markers.append(kn5.DummyNode(f'AC_PIT_{i}', kn5.frame_matrix(conv(p), fwd_ac(o[1]))))
    gate = special.get('xfinish'); gate_pts = gate_c = None
    if gate and gate.meshes:
        gp = gate.meshes[0].pos
        ps = sorted({(round(gp[3 * k], 2), round(gp[3 * k + 2], 2)) for k in range(len(gp) // 3)})
        pa, pb = max(((u, v) for u in ps for v in ps), key=lambda uv: (uv[0][0] - uv[1][0]) ** 2 + (uv[0][1] - uv[1][1]) ** 2)
        gate_pts, gate_c = (pa, pb), ((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)
    else:
        warn('xfinish.gmt not found - no AC_TIME markers')
    near_gate = (min(range(len(wps)), key=lambda k: (wps[k][0] - gate_c[0]) ** 2 + (wps[k][2] - gate_c[1]) ** 2)
                 if wps and gate_c else None)
    if near_gate is not None and a.hotlap_distance > 0:           # hotlap start: some metres before the finish line
        j, acc, steps = near_gate, 0.0, 0
        while acc < a.hotlap_distance and steps < len(wps):
            k = (j - 1) % len(wps); acc += math.dist(wps[j], wps[k]); j = k; steps += 1
        k2 = (j + 1) % len(wps); dx, dz = wps[k2][0] - wps[j][0], wps[k2][2] - wps[j][2]; l = math.hypot(dx, dz) or 1.0
        markers.append(kn5.DummyNode('AC_HOTLAP_START_0', kn5.frame_matrix(conv(wps[j]), (dx / l, -dz / l))))
        log(f'hotlap start: {acc:.0f} m before the finish line')
    elif aiw['grid']:
        i, p, o = aiw['grid'][0]
        markers.append(kn5.DummyNode('AC_HOTLAP_START_0', kn5.frame_matrix(conv(p), fwd_ac(o[1]))))
    if gate_pts and (near_gate is not None or aiw['grid']):
        if near_gate is not None:
            k2 = (near_gate + 1) % len(wps); dx, dz = wps[k2][0] - wps[near_gate][0], wps[k2][2] - wps[near_gate][2]
            l = math.hypot(dx, dz) or 1.0; fa = (dx / l, -dz / l); y = wps[near_gate][1]
        else:
            fa = fwd_ac(aiw['grid'][0][2][1]); y = aiw['grid'][0][1][1]
        right = (-fa[1], fa[0]); ca = (gate_c[0], -gate_c[1]); sides = {}
        for p_ in gate_pts:
            q = (p_[0], -p_[1]); side = (q[0] - ca[0]) * right[0] + (q[1] - ca[1]) * right[1]
            sides['R' if side > 0 else 'L'] = (q[0], y, q[1])
        if len(sides) == 2:
            for s_ in 'LR':
                markers.append(kn5.DummyNode(f'AC_TIME_0_{s_}', kn5.translation_matrix(*sides[s_])))
            log(f'timing line from xfinish: width {math.hypot(gate_pts[0][0] - gate_pts[1][0], gate_pts[0][1] - gate_pts[1][1]):.1f} m')
    road = [n_ for n_ in nodes if re.match(r'^\d+ROAD$', n_.name)]
    if road and aiw['grid']:
        for i, p, o in aiw['grid'][:3]:
            q = conv(p)
            best = min((math.hypot(n_.verts[k] - q[0], n_.verts[k + 2] - q[2]), n_.verts[k + 1])
                       for n_ in road for k in range(0, len(n_.verts), 11 * 7))
            log(f'check: AC_START_{i} is {best[0]:.1f} m (xz) from the nearest sampled ROAD vertex, spawn y={q[1]:.2f} vs road y={best[1]:.2f}')
    log(f'{len(markers)} AC markers ({sum(1 for m in markers if m.name.startswith("AC_START"))} start, '
        f'{sum(1 for m in markers if m.name.startswith("AC_PIT"))} pit)')

    # ---- KN5
    tex = []
    for tn, tp in sorted(lib.used_tex.items()):
        tex.append((tn, (lambda p=tp: open(p, 'rb').read())))
    if lib.missing:
        tex.append(('__missing.png', lambda: png_bytes(8, 8, bytes([128, 128, 128, 255]) * 64)))
        warn(f'{len(lib.missing)} texture(s) missing/unsupported -> grey placeholder: ' + ', '.join(sorted(map(str, lib.missing)))[:200])
    kn5_path = os.path.join(out, f'{name}.kn5')
    kn5.write(kn5_path, name, tex, lib.mats, markers + nodes)
    log(f'wrote {kn5_path}: {os.path.getsize(kn5_path) / 1048576:.1f} MB, {len(tex)} textures, {len(lib.mats)} materials')
    if a.verify:
        s = kn5.read_summary(kn5_path)
        log(f'verify OK: {s["meshes"]} meshes, {s["dummies"]} dummies, {s["vertices"]} vertices, {s["indices"] // 3} triangles')

    # ---- data / ui files
    with open(os.path.join(out, 'node_map.txt'), 'w') as f:
        f.write('# KN5 node -> material, triangles, source objects (first 8)\n')
        for nm_, mt_, nt_, srcs in nodemap:
            f.write(f'{nm_}\t{mt_}\t{nt_}\t{", ".join(srcs)}\n')
    if a.sections and aiw['wps']:
        gates_ = []
        for k_ in sorted((k for k in special if re.fullmatch(r'xsector\d+', k)), key=lambda k: int(k[7:])):
            P_ = special[k_].meshes[0].pos if special[k_].meshes else None
            if P_:
                gates_.append((sum(P_[0::3]) / (len(P_) // 3), sum(P_[2::3]) / (len(P_) // 3)))
        if gates_:
            fr_, total_ = cameras.line_fractions(aiw['wps'], gate_c, gates_)
            if len(set(round(f_, 4) for f_ in fr_)) == len(fr_) and all(0.005 < f_ < 0.995 for f_ in fr_):
                with open(os.path.join(out, 'data', 'sections.ini'), 'w') as f:
                    f.write(cameras.sections_ini(fr_))
                log(f'sectors: {len(fr_) + 1} sectors written to data/sections.ini, splits at '
                    + ', '.join(f'{f_ * total_:.0f} m' for f_ in sorted(fr_)) + (f" (AIW sector lengths: {', '.join(f'{x:.0f}' for x in aiw['sectors'])} m)" if aiw['sectors'] else ''))
            else:
                warn('sector gates found but their positions along the racing line look wrong - sections.ini not written')
        else:
            warn('no xsector gates found - no sectors written')
    if a.ai_lines and aiw['wpinfo']:
        res_ = ailine.generate(aiw, gate_c, out, a.ai_spacing)
        if res_:
            log(f"AI line: {res_['points']} points over {res_['length']:.0f} m (estimated lap {res_['lap_s'] // 60:.0f}:{res_['lap_s'] % 60:04.1f}), "
                f"written to ai/fast_lane.ai + data/ideal_line.ai" + (f"; pit lane: {res_['pit_points']} points ({res_['pit_length']:.0f} m) in ai/pit_lane.ai" if res_['pit_points'] else '; no pit lane path found'))
        else:
            warn('AI line skipped: no racing line in the AIW')
    cam_p = os.path.join(layout, base + '.cam')
    if a.cameras and os.path.exists(cam_p):
        cams_ = cameras.parse_cam(read_text(cam_p))
        if cams_ and aiw['wps']:
            ini_, notes_ = cameras.build_ini(cams_, aiw['wps'], gate_c, a.camera_height, set_name='TV 1',
                                            ground=ground_height_fn(groups) if a.camera_fix else None, fix_underground=a.camera_fix)
            with open(os.path.join(out, 'data', 'cameras.ini'), 'w') as f:
                f.write(ini_)
            log(f"cameras: {len(cams_)} trackside cameras ({sum(1 for c_ in cams_ if c_['kind'] == 'staticcam')} static, "
                f"{sum(1 for c_ in cams_ if c_['kind'] == 'trackingcam')} tracking) written to data/cameras.ini")
            for n_ in notes_: warn('camera: ' + n_)
        elif cams_:
            warn('cameras skipped: no racing line in the AIW to place them on the track')
    open(os.path.join(out, 'models.ini'), 'w').write(f'[MODEL_0]\nFILE={name}.kn5\nPOSITION=0,0,0\n')
    used = sorted(({n_.name.lstrip('0123456789') for n_ in nodes if re.match(r'^\d+[A-Z]+$', n_.name)} | {'ROAD'}) - {'WALL'})
    with open(os.path.join(out, 'data', 'surfaces.ini'), 'w') as f:
        f.write('; generated by btb2ac - starting values, adjust to taste\n')
        for i, k in enumerate(sorted(used, key=lambda k: list(SURFACES).index(k))):
            d = SURFACES[k]
            f.write(f'\n[SURFACE_{i}]\nKEY={k}\n' + ''.join(f'{fld}={d[fld]}\n' for fld in (
                'FRICTION', 'DAMPING', 'WAV', 'WAV_PITCH', 'FF_EFFECT', 'DIRT_ADDITIVE', 'BLACK_FLAG_TIME', 'IS_VALID_TRACK',
                'SIN_HEIGHT', 'SIN_LENGTH', 'IS_PITLANE', 'VIBRATION_GAIN', 'VIBRATION_LENGTH')))
    import json
    title = a.title or os.path.basename(root)
    pts = [(p[0], -p[2]) for p in aiw['wps']]                  # AC top view: x right, z_ac down
    tot = sorted(l_ + r_ for l_, r_ in aiw['widths'])
    if a.width: width = a.width
    elif tot:
        lo, hi = round(tot[len(tot) // 10]), round(tot[-1 - len(tot) // 10]); width = f'{lo}m' if lo == hi else f'{lo}m-{hi}m'
    else: width = ''
    run = a.run
    if not run and len(pts) > 2:
        area = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))
        run = 'Clockwise' if area > 0 else 'Anti-clockwise'
    meta = dict(name=title, description=a.description or "Converted from Bob's Track Builder with btb2ac.",
                tags=[t.strip() for t in (a.tags or 'circuit').split(',') if t.strip()],
                geotags=[a.lat.strip(), a.lon.strip()] if a.lat.strip() and a.lon.strip() else [],
                country=a.country, city=a.city, length=a.length or (f"{int(round(aiw['lap']))}m" if aiw['lap'] else ''),
                width=width, pitboxes=a.pitboxes or str(len(aiw['pits'])), run=run, author=a.author)
    with open(os.path.join(out, 'ui', 'ui_track.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    ui = os.path.join(out, 'ui')
    if a.outline: put_png(a.outline, os.path.join(ui, 'outline.png'))
    elif len(pts) > 2: open(os.path.join(ui, 'outline.png'), 'wb').write(outline_png(pts, 512, 512, (0, 0, 0, 0), (255, 255, 255, 255), 2))
    if a.preview: put_png(a.preview, os.path.join(ui, 'preview.png'))
    elif len(pts) > 2: open(os.path.join(ui, 'preview.png'), 'wb').write(outline_png(pts, 1024, 576, (24, 28, 34, 255), (230, 230, 230, 255), 3))
    log(f'track data: length {meta["length"]}, width {meta["width"]}, run {meta["run"]}, pit boxes {meta["pitboxes"]}')
    log('surface mapping (material prefix -> AC key):', dict(sorted(prefix_map.items())))
    for w_ in warns: log('WARNING:', w_)
    log(f'done in {time.time() - t0:.1f}s -> {out}')
    with open(os.path.join(out, 'conversion_report.txt'), 'w') as f:
        f.write('\n'.join(log_lines) + '\n')
    return out


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', help='BTB rFactor export folder or .zip')
    ap.add_argument('--out', help='output folder (default: ./ac_tracks/<name>)')
    ap.add_argument('--name', help='AC track id / kn5 file name (default: from folder name)')
    ap.add_argument('--title', help='display name in the AC menu')
    ap.add_argument('--author', default='')
    ap.add_argument('--spawn-height', type=float, default=1.0, help='metres to lift AC_START/AC_PIT above the road (default 1.0)')
    ap.add_argument('--double-sided', choices=('alpha', 'all', 'none'), default='alpha',
                    help='duplicate back faces of two-sided materials (default: only alpha-tested ones, e.g. fences/trees)')
    ap.add_argument('--verify', action='store_true', help='re-read the KN5 after writing and check its structure')
    ap.add_argument('--hotlap-distance', type=float, default=30.0, help='metres before the finish line for AC_HOTLAP_START_0 (default 30)')
    ap.add_argument('--walls', choices=('proxy', 'face', 'double', 'none'), default='proxy',
                    help='collision: proxy = simplified hidden collision walls (default); face / double / none = use the objects '
                         'themselves, flipped to face the track / with reversed copies / as exported')
    ap.add_argument('--collision-range', type=float, default=120.0,
                    help='proxy mode: only objects within this many metres of the racing line / pit lane get collision (default 120)')
    ap.add_argument('--steep-faces-as-walls', dest='steep_to_wall', action='store_true',
                    help='turn near-vertical faces of driveable objects into WALL (default: off, so kerbs and sidewalks stay driveable)')
    ap.add_argument('--keep-steep-ground', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--no-sections', dest='sections', action='store_false', help='do not write data/sections.ini from the sector gates')
    ap.add_argument('--no-ai', dest='ai_lines', action='store_false', help='do not generate ai/fast_lane.ai, ai/pit_lane.ai and data/ideal_line.ai')
    ap.add_argument('--ai-spacing', type=float, default=2.5, help='metres between AI line points (default 2.5)')
    ap.add_argument('--no-pit-limiter', dest='pit_limiter', action='store_false', help='do not mark the pit lane road (speed limiter)')
    ap.add_argument('--pit-zone', choices=('gates', 'full'), default='gates', help='pit limiter zone: between the xpitin/xpitout gates (default) or the whole pit lane path')
    ap.add_argument('--pit-width', type=float, default=7.0, help='pit lane road: metres either side of the pit lane path (default 7)')
    ap.add_argument('--no-cameras', dest='cameras', action='store_false', help='do not convert the trackside cameras (.cam)')
    ap.add_argument('--keep-camera-heights', dest='camera_fix', action='store_false',
                    help='do not lift cameras that the .cam file places below the ground')
    ap.add_argument('--camera-height', type=float, default=0.0, help='raise all trackside cameras by this many metres (default 0)')
    for opt in ('description', 'country', 'city', 'lat', 'lon', 'run', 'length', 'width', 'pitboxes'):
        ap.add_argument('--' + opt, default='')
    ap.add_argument('--tags', default='circuit', help='comma separated, e.g. "circuit,italy"')
    ap.add_argument('--preview', help='PNG shown on the track selection screen (default: generated from the AI line)')
    ap.add_argument('--outline', help='PNG outline overlay (default: generated from the AI line)')
    convert(ap.parse_args())
