"""Minimal Assetto Corsa KN5 (v5) writer/reader.

Byte layout follows the open-source Blender KN5 exporter (moppius/blender-assetto-corsa-tools,
GPL-3.0, derived from Thomas Hagnhofer's exporter) - this module is an independent re-implementation
of the same file format.  Coordinates are expected in AC/KN5 space (right-handed, Y up, -Z forward).
"""
import struct
from array import array

MAGIC = b'sc6969'
VERSION = 5


def _s(f, text):
    b = text.encode('utf-8')
    f.write(struct.pack('<I', len(b))); f.write(b)


class Material:
    def __init__(self, name, shader='ksPerPixel', blend=0, alpha_tested=False, depth=0, props=None, textures=None):
        self.name, self.shader, self.blend, self.alpha_tested, self.depth = name, shader, blend, alpha_tested, depth
        self.props = props or {}          # name -> float | tuple(2|3|4 floats)
        self.textures = textures or []    # [(shader input, texture name)]


class DummyNode:
    def __init__(self, name, matrix16):
        self.name, self.matrix = name, matrix16


class MeshNode:
    def __init__(self, name, vertex_floats, indices, material, cast_shadows=True, transparent=False,
                 visible=True, renderable=True, layer=0, lod_in=0.0, lod_out=0.0):
        self.name, self.verts, self.indices, self.material = name, vertex_floats, indices, material
        self.cast, self.transparent, self.visible, self.renderable = cast_shadows, transparent, visible, renderable
        self.layer, self.lod_in, self.lod_out = layer, lod_in, lod_out


def translation_matrix(x, y, z):
    return (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1)


def frame_matrix(pos, forward):
    """Spawn/pit node matrix: local Y up, local Z along `forward` (AC convention for AC_START/AC_PIT), X = Y x Z.
    `forward` is (fx, fz) in KN5 world space. Rows are the basis vectors, translation in the last row."""
    fx, fz = forward
    n = (fx * fx + fz * fz) ** 0.5 or 1.0
    fx, fz = fx / n, fz / n
    return (fz, 0, -fx, 0,   0, 1, 0, 0,   fx, 0, fz, 0,   pos[0], pos[1], pos[2], 1)


def _prop(f, name, v):
    _s(f, name)
    a, b, c, d = 0.0, (0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0)
    if isinstance(v, (int, float)):
        a = float(v)
    elif len(v) == 2:
        b = tuple(v)
    elif len(v) == 3:
        c = tuple(v)
    else:
        d = tuple(v)
    f.write(struct.pack('<f', a)); f.write(struct.pack('<2f', *b)); f.write(struct.pack('<3f', *c)); f.write(struct.pack('<4f', *d))


def _bsphere(v):
    xs, ys, zs = v[0::11], v[1::11], v[2::11]
    lo = (min(xs), min(ys), min(zs)); hi = (max(xs), max(ys), max(zs))
    c = tuple((a + b) / 2 for a, b in zip(lo, hi))
    r = 0.5 * sum((b - a) ** 2 for a, b in zip(lo, hi)) ** 0.5
    return c, r


def write(path, root_name, textures, materials, nodes):
    """textures: [(name, callable->bytes)], materials: [Material], nodes: [DummyNode|MeshNode] (all top level)."""
    with open(path, 'wb') as f:
        f.write(MAGIC); f.write(struct.pack('<I', VERSION))
        f.write(struct.pack('<i', len(textures)))
        for name, loader in textures:
            data = loader()
            f.write(struct.pack('<i', 1)); _s(f, name); f.write(struct.pack('<I', len(data))); f.write(data)
        f.write(struct.pack('<i', len(materials)))
        for m in materials:
            _s(f, m.name); _s(f, m.shader)
            f.write(struct.pack('<B?i', m.blend, m.alpha_tested, m.depth))
            f.write(struct.pack('<I', len(m.props)))
            for k, v in m.props.items():
                _prop(f, k, v)
            f.write(struct.pack('<I', len(m.textures)))
            for slot, (inp, tex) in enumerate(m.textures):
                _s(f, inp); f.write(struct.pack('<I', slot)); _s(f, tex)
        # root + nodes
        f.write(struct.pack('<I', 1)); _s(f, root_name); f.write(struct.pack('<I', len(nodes))); f.write(struct.pack('<?', True))
        f.write(struct.pack('<16f', *translation_matrix(0, 0, 0)))
        for n in nodes:
            if isinstance(n, DummyNode):
                f.write(struct.pack('<I', 1)); _s(f, n.name); f.write(struct.pack('<I', 0)); f.write(struct.pack('<?', True))
                f.write(struct.pack('<16f', *n.matrix))
            else:
                vc = len(n.verts) // 11
                if vc > 65535:
                    raise ValueError(f'{n.name}: {vc} vertices (limit 65535)')
                f.write(struct.pack('<I', 2)); _s(f, n.name); f.write(struct.pack('<I', 0)); f.write(struct.pack('<?', True))
                f.write(struct.pack('<???', n.cast, n.visible, n.transparent))
                f.write(struct.pack('<I', vc)); f.write(n.verts.tobytes())
                f.write(struct.pack('<I', len(n.indices))); f.write(n.indices.tobytes())
                f.write(struct.pack('<I', n.material)); f.write(struct.pack('<I', n.layer))
                f.write(struct.pack('<ff', n.lod_in, n.lod_out))
                c, r = _bsphere(n.verts)
                f.write(struct.pack('<3f', *c)); f.write(struct.pack('<f', r)); f.write(struct.pack('<?', n.renderable))


def read_summary(path):
    """Parse a KN5 back (v5 layout) and return counts; raises if the stream does not end exactly at EOF."""
    with open(path, 'rb') as f:
        d = f.read()
    o = 0
    def u32():
        nonlocal o; v = struct.unpack_from('<I', d, o)[0]; o += 4; return v
    def s():
        nonlocal o; n = u32(); v = d[o:o + n].decode('utf-8'); o += n; return v
    assert d[:6] == MAGIC, 'bad magic'; o = 6
    ver = u32(); assert ver == 5, f'version {ver}'
    ntex = u32(); texbytes = 0
    for _ in range(ntex):
        assert u32() == 1; s(); n = u32(); texbytes += n; o += n
    nmat = u32(); mats = []
    for _ in range(nmat):
        name = s(); shader = s(); o += 6; npr = u32()
        for _ in range(npr):
            s(); o += 4 + 8 + 12 + 16
        nt = u32(); tex = []
        for _ in range(nt):
            s(); u32(); tex.append(s())
        mats.append((name, shader, tex))
    stats = {'meshes': 0, 'dummies': 0, 'vertices': 0, 'indices': 0, 'names': []}
    def node():
        nonlocal o
        cls = u32(); name = s(); nchild = u32(); o += 1
        if cls == 1:
            o += 64; stats['dummies'] += 1
        elif cls == 2:
            o += 3; vc = u32(); o += 44 * vc; ic = u32(); o += 2 * ic
            mid = u32(); assert mid < nmat, f'{name}: material id {mid} >= {nmat}'
            o += 4 + 8 + 16 + 1; stats['meshes'] += 1; stats['vertices'] += vc; stats['indices'] += ic
        else:
            raise ValueError(f'node class {cls}')
        stats['names'].append(name)
        for _ in range(nchild): node()
    node()
    assert o == len(d), f'{len(d) - o} trailing bytes'
    return dict(textures=ntex, texture_bytes=texbytes, materials=nmat, **stats)
