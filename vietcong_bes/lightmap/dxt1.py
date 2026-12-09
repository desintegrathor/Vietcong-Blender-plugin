# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""DXT1 (BC1) encoding with a full mip chain, written as a .dds - numpy only, for lightmaps.

Why: the game keeps every uncompressed picture (.bmp, .tga, uncompressed .dds) in 16 bits a texel when its
launcher's "Prefer 16bit textures" is ticked - the default without VCStarter (pd3d8.dll PD8_TEX_ChooseBestFormat:
R5G6B5 first) - and a lightmap's slow changes of light come out in bands of colour there. A DXT1 .dds is handed
to the graphics card as it is, so every player sees the same picture, and it is a sixth of a 24-bit .bmp's size.
The game's own textures are DXT1/DXT5 .dds in each level's TEX\\DDS\\, found under the name the model gives (a
model's 'NJK_Lojza.tga' loads TEX\\DDS\\NJK_LOJZA.DDS).

A 4 x 4 block stores two 16-bit colours and, per texel, one of four: the two and the two between them at a third
and two thirds. A careless encoder rounds the block's darkest and brightest colours to 16 bits and bands like a
16-bit picture; this one tries every rounding of both ends (floor or ceiling, each channel: 64 pairs) and keeps
the pair that fits the block best, so a slow change of light uses the in-between colours - steps a third the
size of 16 bits'.
"""
import struct
import numpy as np

_LEVELS = np.array([31.0, 63.0, 31.0])
_CHUNK = 256


def _expand(q):
    """5/6/5-bit levels -> 0..255 as the card expands them (bit replication)."""
    r, g, b = q[..., 0], q[..., 1], q[..., 2]
    return np.stack([(r * 8 + r // 4), (g * 4 + g // 16), (b * 8 + b // 4)], -1).astype(np.float32)


def _pack(q):
    return (q[..., 0].astype(np.uint32) << 11) | (q[..., 1].astype(np.uint32) << 5) | q[..., 2].astype(np.uint32)


def encode_blocks(px):
    """px: (n, 16, 3) float 0..255 -> (n, 8) uint8 DXT1 blocks (always the four-colour mode)."""
    n = len(px)
    out = np.zeros((n, 8), np.uint8)
    weight = np.ones(3, np.float32)           # every colour alike: weighing by brightness let blue drift and
                                               # the light came out in purple and green blocks
    # Blocks are encoded in chunks: the candidate search holds (chunk, 64, 16, 4, 3) float32 arrays, about
    # 49 KB a block, so 256 blocks keep the peak near 13 MB per array (2048 needed about 100 MB)
    for s in range(0, n, _CHUNK):
        p = px[s:s + _CHUNK].astype(np.float32)
        m = len(p)
        mean = p.mean(1, keepdims=True)
        d = p - mean
        cov = np.einsum('npi,npj->nij', d, d)
        axis = np.tile(np.array([1.0, 1.0, 1.0], np.float32) / np.sqrt(3), (m, 1))
        for _ in range(8):                                    # power iteration: the block's main direction
            axis = np.einsum('nij,nj->ni', cov, axis) + 1e-6 * axis
            axis /= np.linalg.norm(axis, axis=1, keepdims=True) + 1e-12
        t = np.einsum('npi,ni->np', d, axis)
        lo = mean[:, 0] + axis * t.min(1, keepdims=True)
        hi = mean[:, 0] + axis * t.max(1, keepdims=True)
        # candidates: each end, each channel rounded down or up -> 8 x 8 pairs
        flo = np.floor(np.clip(lo, 0, 255) / 255 * _LEVELS)
        fhi = np.floor(np.clip(hi, 0, 255) / 255 * _LEVELS)
        bits = np.array([[(k >> c) & 1 for c in range(3)] for k in range(8)], np.float32)    # (8, 3)
        cand_lo = np.minimum(flo[:, None, :] + bits[None], _LEVELS)                          # (m, 8, 3)
        cand_hi = np.minimum(fhi[:, None, :] + bits[None], _LEVELS)
        a = np.repeat(cand_lo, 8, 1)                                                         # (m, 64, 3)
        b = np.tile(cand_hi, (1, 8, 1))
        ea, eb = _expand(a.astype(np.int32)), _expand(b.astype(np.int32))
        pal = np.stack([ea, eb, (2 * ea + eb) / 3, (ea + 2 * eb) / 3], 2)                    # (m, 64, 4, 3)
        diff = (p[:, None, :, None, :] - pal[:, :, None, :, :]) * weight                       # (m, 64, 16, 4, 3)
        err = (diff * diff).sum(-1)                                                          # (m, 64, 16, 4)
        del diff
        idx = err.argmin(-1)                                                                 # (m, 64, 16)
        total = np.take_along_axis(err, idx[..., None], -1)[..., 0].sum(-1)                  # (m, 64)
        best = total.argmin(1)
        rows = np.arange(m)
        qa, qb = a[rows, best].astype(np.int32), b[rows, best].astype(np.int32)
        ix = idx[rows, best]                                                                 # 0 a, 1 b, 2 2/3a, 3 1/3a
        c0, c1 = _pack(qa), _pack(qb)
        # the four-colour mode needs colour0 > colour1: swap ends (and their indices) where needed
        swap = c0 < c1
        c0, c1 = np.where(swap, c1, c0), np.where(swap, c0, c1)
        ix = np.where(swap[:, None], np.array([1, 0, 3, 2])[ix], ix)
        same = c0 == c1                       # one colour: every texel colour0, and colour1 one below it so the
        c1 = np.where(same & (c0 > 0), c0 - 1, c1)   # card stays in four-colour mode (black: index 0 is black anyway)
        ix = np.where(same[:, None], 0, ix)
        code = np.array([0, 1, 2, 3])[ix]     # palette order on the card: c0, c1, 2/3 c0 + 1/3 c1, 1/3 c0 + 2/3 c1
        word = (code.astype(np.uint32) << (2 * np.arange(16, dtype=np.uint32))).sum(1).astype(np.uint32)
        blk = np.zeros((m, 8), np.uint8)
        blk[:, 0], blk[:, 1] = c0 & 0xFF, c0 >> 8
        blk[:, 2], blk[:, 3] = c1 & 0xFF, c1 >> 8
        for k in range(4):
            blk[:, 4 + k] = (word >> (8 * k)) & 0xFF
        out[s:s + m] = blk
    return out


def decode_blocks(blocks):
    """(n, 8) DXT1 four-colour blocks -> (n, 16, 3) 0..255, as the card shows them."""
    c0 = blocks[:, 0].astype(np.int32) | (blocks[:, 1].astype(np.int32) << 8)
    c1 = blocks[:, 2].astype(np.int32) | (blocks[:, 3].astype(np.int32) << 8)
    q = lambda c: np.stack([c >> 11, (c >> 5) & 63, c & 31], -1)
    e0, e1 = _expand(q(c0)), _expand(q(c1))
    pal = np.stack([e0, e1, (2 * e0 + e1) / 3, (e0 + 2 * e1) / 3], 1)
    word = blocks[:, 4:8].astype(np.uint32) @ (np.uint32(1) << (8 * np.arange(4, dtype=np.uint32)))
    idx = (word[:, None] >> (2 * np.arange(16, dtype=np.uint32))) & 3
    return np.take_along_axis(pal, idx[..., None].astype(np.int64), 1)


def _to_blocks(img):
    h, w, _ = img.shape
    return img.reshape(h // 4, 4, w // 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(-1, 16, 3)


def _from_blocks(blocks, h, w):
    return blocks.reshape(h // 4, w // 4, 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(h, w, 3)


def _bayer(h, w):
    """An 8 x 8 ordered-dither pattern over (h, w), values in -0.5..0.5."""
    m = np.array([[0]])
    for _ in range(3):
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    m = (m + 0.5) / 64.0 - 0.5
    return np.tile(m, (max(h // 8, 1), max(w // 8, 1)))[:h, :w].astype(np.float32)


# A DXT1 block can show steps of about a third of a 16-bit level (255 / 31 / 3 = 2.7 of 255): a slow change of
# light over a wall comes out in soft bands that far apart (a lightmap's dim gradients). An ordered dither one
# step either way, the same in each colour, breaks most of them up (on a dim ramp: flat rows 96 % -> 28 %) for
# texel-to-texel noise of 1.3 of 255 - a third of a 16-bit dither's.
DITHER = 2 * 255.0 / 31 / 3


def _dithered(img, dither):
    if not dither:
        return img
    h, w, _ = img.shape
    return np.clip(img + _bayer(h, w)[..., None] * DITHER, 0, 255)


def roundtrip(img, dither=False):
    """What the card shows of img (h, w, 3, 0..255, sides a multiple of 4) once DXT1-encoded."""
    h, w, _ = img.shape
    return _from_blocks(decode_blocks(encode_blocks(_to_blocks(_dithered(img, dither)))), h, w)


def write_dds(path, img, dither=False):  # dither: the full-size level only
    """img: (h, w, 3) float 0..255, row 0 at the TOP (a .bmp's last row); sides powers of two, at least 4. A DXT1
    .dds with every mip level down to 1 x 1 like the game's own (each half the size, averaged from the one above;
    those under 4 x 4 fill one block). Returns the file's size."""
    h, w, _ = img.shape
    data, cur = [], img.astype(np.float32)
    while True:
        hh, ww, _ = cur.shape
        block = cur if hh >= 4 and ww >= 4 else np.tile(cur, (4 // hh, 4 // ww, 1))
        block = _dithered(block, dither and not data)   # the full size only: on a small copy each dithered
        #                                                  texel is a patch of wall, and the pattern a checkerboard
        data.append(encode_blocks(_to_blocks(block)).tobytes())
        if hh == 1 and ww == 1:
            break
        cur = cur.reshape(max(hh // 2, 1), hh // max(hh // 2, 1), max(ww // 2, 1), ww // max(ww // 2, 1), 3).mean((1, 3))
    DDSD_CAPS, DDSD_HEIGHT, DDSD_WIDTH, DDSD_PIXELFORMAT, DDSD_MIPMAPCOUNT, DDSD_LINEARSIZE = 1, 2, 4, 0x1000, 0x20000, 0x80000
    flags = DDSD_CAPS | DDSD_HEIGHT | DDSD_WIDTH | DDSD_PIXELFORMAT | DDSD_MIPMAPCOUNT | DDSD_LINEARSIZE
    caps = 0x1000 | 0x8 | 0x400000                       # TEXTURE | COMPLEX | MIPMAP
    pf = struct.pack('<II4sIIIII', 32, 0x4, b'DXT1', 0, 0, 0, 0, 0)
    header = struct.pack('<4sIIIIII', b'DDS ', 124, flags, h, w, len(data[0]), 0) + struct.pack('<I', len(data)) \
        + b'\0' * 44 + pf + struct.pack('<IIIII', caps, 0, 0, 0, 0)
    assert len(header) == 128
    with open(path, 'wb') as f:
        f.write(header + b''.join(data))
    return sum(len(d) for d in data) + 128
