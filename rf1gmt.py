"""Standalone reader for rFactor 1 / gMotor .gmt meshes as written by Bob's Track Builder.

Format notes (reverse-engineered from BTB exports, not from an official spec):
  * every stored offset is relative to file offset 4 (the first dword, M, is the offset of the material table)
  * fixed 0x2E4-byte header; at 0x174: numMeshes, meshBlockPtr, nTri, ptrA, nTri, ptrB, 0, ptrData; name at 0x194
  * each mesh block is 132 bytes: +0 flags, +4 stream0 ptr (32 B/vertex: pad?, pos, normal, colour ...),
    +12 stream1 ptr (32 B/vertex: 4 UV sets), +16/+20 optional streams, +24 vertex count,
    +32 index count, +36 index ptr (uint16 triangle list), +56 material index
  * material records are 1488 or 2692 bytes: 64-byte name, flags at +64, first texture name at +972
"""
import struct, re
from array import array

BASE = 4
_u32 = struct.Struct('<I').unpack_from


class GmtMaterial:
    __slots__ = ('name', 'flags', 'textures', 'diffuse')

    def __init__(self, name, flags, textures):
        self.name, self.flags, self.textures = name, flags, textures
        self.diffuse = textures[0] if textures else None


class GmtMesh:
    __slots__ = ('pos', 'nrm', 'uv', 'idx', 'material', 'src')

    def __init__(self, pos, nrm, uv, idx, material):
        self.pos, self.nrm, self.uv, self.idx, self.material, self.src = pos, nrm, uv, idx, material, None


class Gmt:
    __slots__ = ('name', 'meshes', 'materials', 'bbox_corners')


_IMG = re.compile(rb'[\x20-\x7e]+\.(?:dds|tga|png|jpg|jpeg|bmp)', re.I)


def _cstr(b, o, n=64):
    raw = b[o:o + n]
    z = raw.find(b'\0')
    return (raw if z < 0 else raw[:z]).decode('latin-1')


def parse_materials(b):
    m_off = _u32(b, 0)[0] + BASE
    count = _u32(b, m_off)[0]
    base = m_off + 4
    starts = []
    for p in range(base, len(b) - 154, 4):
        if b[p + 152:p + 154] == b'L0' and 0x20 < b[p] < 0x7f:
            starts.append(p)
    mats = []
    for k, p in enumerate(starts[:count]):
        end = starts[k + 1] if k + 1 < len(starts) else len(b)
        rec = b[p:end]
        flags = _u32(b, p + 64)[0]
        tex = [t.decode('latin-1') for t in _IMG.findall(rec[960:])]
        mats.append(GmtMaterial(_cstr(b, p), flags, tex))
    if len(mats) != count:
        raise ValueError(f'expected {count} materials, found {len(mats)}')
    return mats


def parse(data):
    b = data
    if len(b) < 0x2e4:
        raise ValueError('too small to be a GMT')
    g = Gmt()
    g.name = _cstr(b, 0x194, 48)
    g.materials = parse_materials(b)
    nmesh = _u32(b, 0x174)[0]
    mb = _u32(b, 0x178)[0] + BASE
    g.bbox_corners = [struct.unpack_from('<3f', b, 0x0c + 12 * i) for i in range(8)]
    g.meshes = []
    for i in range(nmesh):
        o = mb + 132 * i
        flags = _u32(b, o)[0]
        p0 = _u32(b, o + 4)[0] + BASE
        p1 = _u32(b, o + 12)[0]
        vcount = _u32(b, o + 24)[0]
        icount = _u32(b, o + 32)[0]
        pidx = _u32(b, o + 36)[0] + BASE
        mat = _u32(b, o + 56)[0]
        pos, nrm = array('f'), array('f')
        # stream0 record = pos(12) normal(12) colour(4) pad(4), first record at ptr+4
        s0 = b[p0:p0 + 32 * vcount]
        for x, y, z, nx, ny, nz, _c, _p in struct.iter_unpack('<3f3f2I', s0):
            pos.extend((x, y, z)); nrm.extend((nx, ny, nz))
        uv = array('f')
        if p1:
            s1 = b[p1 + BASE:p1 + BASE + 32 * vcount]
            for u, v, *_ in struct.iter_unpack('<8f', s1):
                uv.extend((u, v))
        else:
            uv.extend([0.0] * (2 * vcount))
        idx = array('H')
        idx.frombytes(b[pidx:pidx + 2 * icount])
        g.meshes.append(GmtMesh(pos, nrm, uv, idx, mat))
    return g


def load(path):
    with open(path, 'rb') as f:
        return parse(f.read())
