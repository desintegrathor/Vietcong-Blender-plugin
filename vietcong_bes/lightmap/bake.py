# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""Bake a scene's light into lightmaps the game draws (experimental): Cycles works the light out, the game only
shows it.

How the game uses it: a PteroMat material's texture slot
'LightMap Engine Lights' (flag 0x400000), with the model's second UV set, is drawn multiplied over the textures;
the plain 'LightMap' slot (0x080000) is read and ignored. The game multiplies it with the object's own engine
light as well, so a baked object gets 'Lighting=' with a white colour and no sector light - its engine light held
at one - and then each face shows exactly its lightmap.

The level's sky and sun come from its world sector (sector.py) and are matched to the engine: a test block is
baked out in the open, far from everything, and the bake's sky and sun are scaled, per colour, until its sides
come out as the engine lights a face that has no lightmap (ambient + sun x cos). So a baked house stands in the
level like the unbaked things round it, only with shadows and light bouncing off the walls. Lamps are the
scene's own light objects (points, spots, areas), as bright as Blender renders them, times lamp_gain.

Every object gets a lightmap of its own (a 24-bit .bmp by default, or a DXT1 .dds - see dxt1.py), a UV map 'LightMap' (made if it
has none: an unwrap of a welded copy, so the pieces of one flat surface share one patch and no seam runs through
it) and its own copies of its materials with the lightmap set. The bake is grainy where little light reaches;
each light's bake is smoothed within each patch, keeping shadow edges (a cross bilateral filter).
"""
import math
import os
import re
import struct
import time
from dataclasses import dataclass, field

import bmesh
import bpy
import mathutils.kdtree
import numpy as np
from mathutils import Vector

from . import dxt1
from .sector import NEW_SCENE, engine_light

UV_NAME = 'LightMap'
GAMMA = 2.2                                  # the bake is physical light; the picture is shown as it is
_FAR = Vector((10000.0, 10000.0, 0.0))       # where the test block stands, far from any level
_SIDES = [Vector(v) for v in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1))]


@dataclass
class BakeSettings:
    texel: float = 0.038        # metres one lightmap texel covers; sets each object's size. 3.8 cm: a 4 x 3.6 m
    #                             room in 512 x 512, which looks as good as twice that for soft light
    size: int = 0               # one size for every lightmap instead (a power of two); 0: from texel
    min_size: int = 64
    max_size: int = 1024        # a 1024 .bmp is 5.3 MB in the game with its mipmaps (2048: 21 MB) - a map's memory
    samples: int = 0            # Cycles samples per light; 0: 4096 on a graphics card, 1024 on the CPU
    margin: int = 8             # texels the bake spills over each patch's edge (the game's filtering reads them)
    denoise: bool = True
    lamp_gain: float = 1.0      # the lamps' light times this
    fmt: str = 'bmp'            # 'bmp' (24-bit: smooth with 32-bit textures, as VCStarter sets them) or 'dds'
    #                             (DXT1: a sixth of the memory, but a dim wall's fade shows its steps as bands)
    dither: bool = False        # a .dds: ordered dither against those bands (dxt1.DITHER); usually looks worse
    prefix: str = 'lm_'         # lightmap file name: prefix + object name


@dataclass
class BakeResult:
    file: str                   # the lightmap's file name, as the materials name it
    size: int
    shown: np.ndarray           # (size, size, 3) 0..255 as the game will show it, row 0 at the bottom
    faces: np.ndarray           # (size, size) the face each texel lies in, -1 for none
    seconds: float = 0.0
    extra: dict = field(default_factory=dict)


# ── Small helpers ─────────────────────────────────────────────────────────────

def _cycles_prefs():
    addon = bpy.context.preferences.addons.get('cycles')
    return addon.preferences if addon is not None else None


def save_device_prefs():
    """The Cycles device preferences use_gpu changes: (compute device type, {device id: use}), or None."""
    prefs = _cycles_prefs()
    if prefs is None:
        return None
    return prefs.compute_device_type, {d.id: d.use for d in prefs.devices}


def restore_device_prefs(saved):
    """Put back what save_device_prefs saved (the user's preferences are not changed by a bake)."""
    prefs = _cycles_prefs()
    if prefs is None or saved is None:
        return
    kind, used = saved
    try:
        prefs.compute_device_type = kind
    except TypeError:
        pass
    try:
        prefs.refresh_devices()
    except Exception:
        pass
    for d in prefs.devices:
        if d.id in used:
            d.use = used[d.id]


def use_gpu(scene, log=print):
    """Cycles on the graphics card if Blender finds one, else the CPU; True for the card. Changes the Cycles
    device preferences: callers save them first (save_device_prefs) and restore them afterwards."""
    prefs = _cycles_prefs()
    if prefs is None:
        scene.cycles.device = 'CPU'
        log('  baking on the CPU')
        return False
    for kind in ('OPTIX', 'CUDA', 'HIP', 'ONEAPI', 'METAL'):
        try:
            prefs.compute_device_type = kind
        except TypeError:
            continue
        prefs.refresh_devices()
        cards = [d for d in prefs.devices if d.type == kind]
        if cards:
            for d in prefs.devices:
                d.use = d.type == kind
            scene.cycles.device = 'GPU'
            log(f'  baking on {", ".join(d.name for d in cards)} ({kind})')
            return True
    scene.cycles.device = 'CPU'
    log('  baking on the CPU')
    return False


def file_stem(prefix, name):
    """A lightmap's file name without extension: letters, digits and _ only (the game's texture lookup)."""
    return prefix + re.sub(r'[^A-Za-z0-9_]+', '_', name).strip('_').lower()


def write_bmp(path, rgb):
    """24-bit .bmp from (h, w, 3) 0..255, row 0 the bottom one (as a .bmp stores them)."""
    rgb = np.clip(np.round(rgb), 0, 255).astype(np.uint8)
    h, w, _ = rgb.shape
    pad = (4 - (w * 3) % 4) % 4
    data = b''.join(row[:, ::-1].tobytes() + b'\0' * pad for row in rgb)
    with open(path, 'wb') as f:
        f.write(struct.pack('<2sIHHI', b'BM', 54 + len(data), 0, 0, 54)
                + struct.pack('<IiiHHIIiiII', 40, w, h, 1, 24, 0, len(data), 2835, 2835, 0, 0) + data)


def max_size_of(obj, s):
    """s.max_size, or the object's own smaller cap: its custom property 'lm_max_size' (a power of two) - for objects
    seen only from afar, whose texels need not be as fine as the rest's."""
    return min(s.max_size, int(obj.get('lm_max_size', s.max_size)))


def lightmap_size(obj, s):
    """Each side a power of two, about texel metres a texel when the patches fill 55 % of the picture."""
    scale = obj.matrix_world.to_scale()
    area = sum(p.area for p in obj.data.polygons) * abs(scale.x * scale.y * scale.z) ** (2 / 3)
    side = math.sqrt(max(area, 1e-6) / 0.55) / s.texel
    return int(min(max(2 ** math.ceil(math.log2(max(side, 1))), s.min_size), max_size_of(obj, s)))


def texels_per_metre(obj, size):
    """How many lightmap texels a metre of obj's surface gets, its LightMap UVs laid out in size x size."""
    lm = obj.data.uv_layers[UV_NAME].data
    uv_area = world_area = 0.0
    m = obj.matrix_world
    for p in obj.data.polygons:
        pts = [lm[i].uv for i in p.loop_indices]
        uv_area += abs(sum(a.x * b.y - b.x * a.y for a, b in zip(pts, pts[1:] + pts[:1]))) / 2
        cs = [m @ obj.data.vertices[v].co for v in p.vertices]
        world_area += sum(((cs[k] - cs[0]).cross(cs[k + 1] - cs[0])).length / 2 for k in range(1, len(cs) - 1))
    return size * math.sqrt(uv_area / max(world_area, 1e-9))


def _select_only(obj):
    for ob in bpy.context.view_layer.objects:
        ob.select_set(ob == obj)
    bpy.context.view_layer.objects.active = obj


# ── The second UV map ─────────────────────────────────────────────────────────

def unwrap(obj, size, margin=8, log=print):
    """A UV map 'LightMap' for obj, packed with room for the bake's margin. Unwrapped on a welded copy: a model
    whose faces have their own corners (boxes) would get a patch per face, and two patches never agree along an
    edge - a seam of dots. Welded, the pieces of one flat surface share one patch. The model keeps its own
    corners; each face takes the patch of the welded face where it lies (faces welding drops - two on the same
    corners, back to back inside a wall - borrow their twin's)."""
    me = obj.data
    keep = me.uv_layers.active.name if me.uv_layers.active else None
    tmp = me.copy()
    bm = bmesh.new()
    bm.from_mesh(tmp)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bm.to_mesh(tmp)
    bm.free()
    tob = bpy.data.objects.new('vc_lm_unwrap', tmp)
    bpy.context.scene.collection.objects.link(tob)
    tmp.uv_layers.active = tmp.uv_layers.new(name=UV_NAME)
    _select_only(tob)
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    # 3 texels between patches: the bake's margin fills only empty texels, and fill_empty the rest, so wider gaps
    # only cost room - a model of many small parts filled only 8 % of its picture with 6
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=3.0 / size)
    bpy.ops.object.mode_set(mode='OBJECT')
    src = tmp.uv_layers[UV_NAME]
    lm = me.uv_layers.get(UV_NAME) or me.uv_layers.new(name=UV_NAME)
    tree = mathutils.kdtree.KDTree(len(tmp.polygons))
    for pb in tmp.polygons:
        tree.insert(pb.center, pb.index)
    tree.balance()
    for pa in me.polygons:
        near = [tmp.polygons[i] for _, i, _ in tree.find_range(pa.center, 1e-3)]
        if not near:
            raise RuntimeError(f'{obj.name}: face {pa.index} at {tuple(pa.center)} has no welded face')
        pb = max(near, key=lambda f: f.normal.dot(pa.normal))
        corners = [(tmp.vertices[tmp.loops[lb].vertex_index].co, src.data[lb].uv) for lb in pb.loop_indices]
        for la in pa.loop_indices:
            co = me.vertices[me.loops[la].vertex_index].co
            lm.data[la].uv = min(corners, key=lambda c: (c[0] - co).length_squared)[1]
    log(f'  {obj.name}: lightmap UVs from {len(tmp.polygons)} welded faces ({len(me.polygons) - len(tmp.polygons)} '
        f'back-to-back twins borrowed)')
    bpy.data.objects.remove(tob)
    bpy.data.meshes.remove(tmp)
    if keep:
        me.uv_layers.active = me.uv_layers[keep]


def _fill_triangle(mask, tri):
    (ax, ay), (bx, by), (cx, cy) = tri
    x0, x1 = max(int(math.floor(min(ax, bx, cx))), 0), min(int(math.ceil(max(ax, bx, cx))), mask.shape[1])
    y0, y1 = max(int(math.floor(min(ay, by, cy))), 0), min(int(math.ceil(max(ay, by, cy))), mask.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    py, px = np.mgrid[y0:y1, x0:x1] + 0.5
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(d) < 1e-12:
        return
    w0 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / d
    w1 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / d
    mask[y0:y1, x0:x1] |= (w0 >= -1e-6) & (w1 >= -1e-6) & (1 - w0 - w1 >= -1e-6)


def island_ids(obj, size):
    """(island of each texel, grown over the margin; texels inside a face; the face of each texel), -1 for none.
    Faces whose patches touch in the lightmap are one island."""
    lm = obj.data.uv_layers[UV_NAME]
    faces = np.full((size, size), -1, np.int32)
    for p in obj.data.polygons:                     # each face on its own few texels (a model may have 10 000s)
        pts = [(lm.data[i].uv.x * size, lm.data[i].uv.y * size) for i in p.loop_indices]
        x0 = max(int(math.floor(min(q[0] for q in pts))), 0)
        y0 = max(int(math.floor(min(q[1] for q in pts))), 0)
        x1 = min(int(math.ceil(max(q[0] for q in pts))), size)
        y1 = min(int(math.ceil(max(q[1] for q in pts))), size)
        if x1 <= x0 or y1 <= y0:
            continue
        mask = np.zeros((y1 - y0, x1 - x0), bool)
        local = [(q[0] - x0, q[1] - y0) for q in pts]
        for k in range(1, len(local) - 1):
            _fill_triangle(mask, (local[0], local[k], local[k + 1]))
        region = faces[y0:y1, x0:x1]
        region[mask & (region < 0)] = p.index
    inside = faces >= 0
    parent = list(range(len(obj.data.polygons)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b in ((faces[:, :-1], faces[:, 1:]), (faces[:-1, :], faces[1:, :])):
        touch = (a >= 0) & (b >= 0) & (a != b)
        for i, j in set(zip(a[touch].tolist(), b[touch].tolist())):
            parent[root(i)] = root(j)
    lookup = np.array([root(i) for i in range(len(parent))] + [-1], np.int32)
    ids = lookup[faces]
    for _ in range(8):
        for axis, step in ((0, 1), (0, -1), (1, 1), (1, -1)):
            moved = np.roll(ids, step, axis)
            ids = np.where((ids < 0) & (moved >= 0), moved, ids)
    return ids, inside, faces


def denoise(rgb, ids, radius=5, spread=2.5, edge=0.12):
    """Smooth a bake's grain within each island only, keeping steps bigger than `edge` of the brightness (shadow
    edges) sharp: a cross bilateral filter."""
    r = radius
    lum = rgb.max(axis=2)
    pad = lambda a, v: np.pad(a, ((r, r), (r, r)) + ((0, 0),) * (a.ndim - 2), constant_values=v)
    prgb, plum, pids = pad(rgb, 0.0), pad(lum, 0.0), pad(ids, -2)
    h, w = lum.shape
    total, weight = np.zeros_like(rgb), np.zeros_like(lum)
    scale = edge * (lum + 0.02)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            q = (slice(r + dy, r + dy + h), slice(r + dx, r + dx + w))
            wgt = np.exp(-(dx * dx + dy * dy) / (2 * spread ** 2) - 0.5 * ((plum[q] - lum) / scale) ** 2)
            wgt = wgt * (pids[q] == ids)
            total += prgb[q] * wgt[..., None]
            weight += wgt
    return np.where((ids >= 0)[..., None], total / np.maximum(weight, 1e-6)[..., None], rgb).astype(np.float32)


def fill_empty(rgb, known):
    """Fill every texel outside the patches (and their margins) with the colour of the nearest patch - pulled up
    from ever smaller averages of the known texels (push-pull). The smaller copies the game draws far away or at a
    slant (mipmaps) average texels together; with black round the patches - and in a window's hole - the black
    bled into the walls' edges and drew boxes there."""
    h, w, _ = rgb.shape
    levels, c, wt = [], rgb * known[..., None], known.astype(np.float32)
    while c.shape[0] > 1 and c.shape[1] > 1:
        levels.append((c, wt))
        hh, ww = c.shape[0] // 2, c.shape[1] // 2
        c = c.reshape(hh, 2, ww, 2, 3).sum((1, 3))
        wt = wt.reshape(hh, 2, ww, 2).sum((1, 3))
    fill = c / np.maximum(wt, 1e-9)[..., None]
    for c, wt in reversed(levels):
        up = np.repeat(np.repeat(fill, 2, 0), 2, 1)
        fill = np.where((wt > 0)[..., None], c / np.maximum(wt, 1e-9)[..., None], up)
    return np.where(known[..., None], rgb, fill).astype(np.float32)


# ── Light ─────────────────────────────────────────────────────────────────────

class _Lights:
    """Light the scene one way at a time - the sky alone, the sun alone, the lamps alone - and put everything back
    afterwards. The scene's own suns and world are not used: the level's sky and sun are."""

    def __init__(self, scene):
        self.scene = scene
        lights = [o for o in scene.objects if o.type == 'LIGHT' and not o.hide_render]
        self.lamps = [o for o in lights if o.data.type != 'SUN']
        self.hidden = lights
        self.world = scene.world
        self.sky = bpy.data.worlds.new('vc_bake_sky')
        if self.sky.node_tree is None:               # Blender 4.x; 5.x worlds always have nodes
            self.sky.use_nodes = True
        self.bg = next(n for n in self.sky.node_tree.nodes if n.type == 'BACKGROUND')
        self.bg.inputs['Strength'].default_value = 1.0
        scene.world = self.sky
        self.sun = bpy.data.objects.new('vc_bake_sun', bpy.data.lights.new('vc_bake_sun', 'SUN'))
        self.sun.data.energy, self.sun.data.angle = 1.0, math.radians(1.5)
        scene.collection.objects.link(self.sun)

    def only(self, kind, travel=None):
        self.bg.inputs['Color'].default_value = (1.0, 1.0, 1.0, 1.0) if kind == 'sky' else (0.0, 0.0, 0.0, 1.0)
        self.sun.hide_render = kind != 'sun'
        if travel is not None:
            self.sun.rotation_euler = Vector(travel).normalized().to_track_quat('-Z', 'Y').to_euler()
        for o in self.hidden:
            o.hide_render = not (kind == 'lamps' and o in self.lamps)

    def restore(self):
        for o in self.hidden:
            o.hide_render = False
        self.scene.world = self.world
        bpy.data.worlds.remove(self.sky)
        lamp = self.sun.data
        bpy.data.objects.remove(self.sun)
        bpy.data.lights.remove(lamp)


def _bake_pass(obj, size, samples, margin):
    """obj's diffuse light (no colour of its own) into one float image in its LightMap UVs: (h, w, 3), row 0 at
    the bottom."""
    img = bpy.data.images.new('vc_bake', size, size, alpha=True, float_buffer=True)
    nodes = []
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None or any(m is mat for m, _ in nodes):
            continue
        if mat.node_tree is None:
            mat.use_nodes = True
        node = mat.node_tree.nodes.new('ShaderNodeTexImage')
        node.image = img
        for n in mat.node_tree.nodes:
            n.select = False
        node.select = True
        mat.node_tree.nodes.active = node
        nodes.append((mat, node))
    me = obj.data
    keep = me.uv_layers.active.name if me.uv_layers.active else None
    me.uv_layers.active = me.uv_layers[UV_NAME]
    bpy.context.scene.cycles.samples = samples
    _select_only(obj)
    try:
        res = bpy.ops.object.bake(type='DIFFUSE', pass_filter={'DIRECT', 'INDIRECT'}, margin=margin,
                                  margin_type='EXTEND', use_clear=True, target='IMAGE_TEXTURES', uv_layer=UV_NAME)
        if res != {'FINISHED'}:
            raise RuntimeError(f'{obj.name}: bake {res}')
        px = np.array(img.pixels[:], np.float32).reshape(size, size, 4)[..., :3]
    finally:
        for mat, node in nodes:
            mat.node_tree.nodes.remove(node)
        if keep:
            me.uv_layers.active = me.uv_layers[keep]
        bpy.data.images.remove(img)
    return px


def calibrate(lights, sector, samples, log=print):
    """(sky gain, sun gain), each per colour: what the bake's white sky and white sun of strength one must be
    times so that the sides of a block standing in the open come out - through GAMMA - as the engine lights them
    (least squares over its four sides and top)."""
    amb, travel, sun = sector
    scene = bpy.context.scene
    made = []

    def thing(name, size, middle, grey):
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.scale(bm, vec=size, verts=bm.verts)
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        mat = bpy.data.materials.new(name)
        if mat.node_tree is None:
            mat.use_nodes = True
        next(n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED').inputs['Base Color'].default_value = \
            (grey, grey, grey, 1.0)
        me.materials.append(mat)
        ob = bpy.data.objects.new(name, me)
        ob.location = middle
        scene.collection.objects.link(ob)
        made.append((ob, me, mat))
        return ob
    thing('vc_bake_ground', Vector((80.0, 80.0, 1.0)), _FAR - Vector((0, 0, 0.5)), 0.15)
    block = thing('vc_bake_block', Vector((2.0, 2.0, 2.0)), _FAR + Vector((0, 0, 1.0)), 0.5)
    try:
        size = 64
        block.data.uv_layers.new(name='UVMap')
        unwrap(block, size, margin=4, log=lambda *a: None)
        _, _, faces = island_ids(block, size)
        bakes = {}
        for kind in ('sky', 'sun'):
            lights.only(kind, travel)
            bakes[kind] = _bake_pass(block, size, samples, 4)
        rows, want, names = [], [], []
        for n in _SIDES:
            idx = [p.index for p in block.data.polygons if p.normal.dot(n) > 0.99]
            m = np.isin(faces, idx)
            rows.append((np.median(bakes['sky'][m], axis=0), np.median(bakes['sun'][m], axis=0)))
            want.append(np.array(engine_light(tuple(n), amb, travel, sun)))
            names.append(tuple(int(c) for c in n))
        gains = np.zeros((2, 3))
        for c in range(3):
            a = np.array([[sk[c], su[c]] for sk, su in rows])
            y = np.array([t[c] for t in want]) ** GAMMA
            best = None
            for cols in ((0, 1), (0,), (1,)):            # both, or one alone if the pair needs a negative light
                g, *_ = np.linalg.lstsq(a[:, cols], y, rcond=None)
                if (g >= 0).all():
                    full = np.zeros(2)
                    full[list(cols)] = g
                    err = float(np.sum((a @ full - y) ** 2))
                    if best is None or err < best[0]:
                        best = (err, full)
            gains[:, c] = best[1]
        log(f'  the level\'s light in the bake: sky x {gains[0].round(3)}, sun x {gains[1].round(3)} (r, g, b)')
        for name, (sk, su), w in zip(names, rows, want):
            got = np.clip(sk * gains[0] + su * gains[1], 0, 1) ** (1 / GAMMA)
            log(f'    test block side {name}: engine {w.mean():.2f}, bake {got.mean():.2f}')
        return gains
    finally:
        for ob, me, mat in made:
            bpy.data.objects.remove(ob)
            bpy.data.meshes.remove(me)
            bpy.data.materials.remove(mat)


# ── Materials ─────────────────────────────────────────────────────────────────

def assign(obj, file, key, log=print):
    """obj's own copies of its materials with the lightmap in the slot 'LightMap Engine Lights', and its engine light
    held at plain white (Lighting= with a token ambient: the add-on writes no Lighting line when both multipliers
    are 0). `key` (1-255) is the lightmap's own number: the game shares one material between PteroMats it finds
    equal and does not compare their lightmaps, so materials with different lightmaps must differ in something it
    does compare - the exporter puts the key in unused bits of the diffuse texture's coord word."""
    tag = re.sub(r'[^A-Za-z0-9_]+', '_', obj.name)
    used = {p.material_index for p in obj.data.polygons}
    for index, slot in enumerate(obj.material_slots):
        mat = slot.material
        if mat is None or index not in used:        # a slot no face uses: left as it is (a copy would be
            continue                                # written to the file for nothing)
        if mat.get('bes_material_type', 'pteromat') != 'pteromat':
            log(f'  {obj.name}: material {mat.name} is not a PteroMat - its lightmap will not be written')
        if mat.get('bes_lightmap_owner') != obj.name:
            mat = mat.copy()
            mat.name = f'{slot.material.name[:62 - len(tag)]}_{tag}'
            slot.material = mat
        mat['bes_lightmap'] = file
        mat['bes_lightmap_engine_lights'] = True
        mat['bes_lightmap_uv'] = UV_NAME
        mat['bes_lightmap_owner'] = obj.name
        mat['bes_lightmap_key'] = key
    obj.bes.has_lighting = True
    obj.bes.light_ambient_mult = 0.001
    obj.bes.light_direct_mult = 0.0
    obj.bes.light_color = (1.0, 1.0, 1.0)


# ── The bake ──────────────────────────────────────────────────────────────────

def lightmap_keys():
    """{lightmap file: key} of the lightmaps the scene's materials already have."""
    return {m['bes_lightmap']: int(m['bes_lightmap_key']) for m in bpy.data.materials
            if m.get('bes_lightmap') and m.get('bes_lightmap_key')}


def new_key(keys, file):
    """file's key: the one it has, or the smallest no other lightmap has (1-255)."""
    if file in keys:
        return keys[file]
    free = sorted(set(range(1, 256)) - set(keys.values()))
    if not free:
        raise RuntimeError('more than 255 lightmaps in one scene: the game could not tell their materials apart')
    keys[file] = free[0]
    return free[0]


def bake_lightmaps(objects, out_dir, sector=None, settings=None, log=print, occluders=None):
    """See _bake_lightmaps. The scene's Cycles device and the Cycles device preferences (which use_gpu changes)
    are put back afterwards, also when the bake fails."""
    scene = bpy.context.scene
    keep_device = scene.cycles.device
    device_prefs = save_device_prefs()
    try:
        return _bake_lightmaps(objects, out_dir, sector, settings, log, occluders)
    finally:
        restore_device_prefs(device_prefs)
        scene.cycles.device = keep_device


def _bake_lightmaps(objects, out_dir, sector=None, settings=None, log=print, occluders=None):
    """Bake each of `objects` (mesh objects) into a lightmap of its own in out_dir (the level's tex folder) and set
    its materials up for it. The whole scene casts shadows and bounces light - or, given `occluders`, only those
    mesh objects and `objects` (the rest is hidden from the bake, e.g. glass that should not cast
    shadows); the level's sky and sun are `sector` (ambient rgb, sun travel xyz, sun rgb - sector.read_sector_light;
    a new scene's if None); the scene's lamps add their light. Returns
    {object name: BakeResult}."""
    s = settings or BakeSettings()
    sector = sector or NEW_SCENE
    scene = bpy.context.scene
    keep = (scene.render.engine, scene.cycles.samples, scene.cycles.use_adaptive_sampling,
            scene.cycles.sample_clamp_indirect, bpy.context.view_layer.objects.active)
    scene.render.engine = 'CYCLES'
    gpu = use_gpu(scene, log)
    samples = s.samples or (4096 if gpu else 1024)
    scene.cycles.use_adaptive_sampling = False
    scene.cycles.sample_clamp_indirect = 10.0            # no single bright speck from a lucky bounce
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    hidden = []
    if occluders is not None:
        seen = {o.name for o in [*objects, *occluders]}
        hidden = [o for o in scene.objects if o.type == 'MESH' and o.name not in seen and not o.hide_render]
        for o in hidden:
            o.hide_render = True
        log(f'  {len(seen)} objects in the bake, {len(hidden)} hidden from it')
    lights = _Lights(scene)
    log(f'  {len(lights.lamps)} lamps; sky and sun from the level: ambient {tuple(round(c, 3) for c in sector[0])}, '
        f'sun {tuple(round(c, 3) for c in sector[2])} travelling {tuple(round(c, 3) for c in sector[1])}')
    out = {}
    keys = lightmap_keys()
    try:
        gains = calibrate(lights, sector, min(samples, 1024), log)
        for obj in objects:
            t = time.time()
            size = s.size or lightmap_size(obj, s)
            if UV_NAME not in obj.data.uv_layers:
                unwrap(obj, size, s.margin, log)
                if not s.size:                      # sized from the layout it got: many small patches need more
                    want = (1.0 / s.texel) / max(texels_per_metre(obj, 1), 1e-9)
                    better = int(min(max(2 ** math.ceil(math.log2(max(want, 1))), s.min_size), max_size_of(obj, s)))
                    if better != size:
                        log(f'  {obj.name}: {texels_per_metre(obj, size) / 100:.2f} texels a cm at {size}; '
                            f'unwrapped again for {better}')
                        obj.data.uv_layers.remove(obj.data.uv_layers[UV_NAME])
                        size = better
                        unwrap(obj, size, s.margin, log)
            log(f'  {obj.name}: {size} x {size}, {100 / max(texels_per_metre(obj, size), 1e-9):.1f} cm a texel')
            ids, inside, faces = island_ids(obj, size)
            parts = {}
            for kind in ('sky', 'sun', 'lamps'):
                if kind == 'lamps' and not lights.lamps:
                    parts[kind] = np.zeros((size, size, 3), np.float32)
                    continue
                lights.only(kind, sector[1])
                raw = _bake_pass(obj, size, samples, s.margin)
                parts[kind] = denoise(raw, ids) if s.denoise else raw
            light = parts['sky'] * gains[0] + parts['sun'] * gains[1] + parts['lamps'] * s.lamp_gain
            rgb = fill_empty(np.clip(light, 0.0, 1.0) ** (1 / GAMMA) * 255, ids >= 0)
            stem = file_stem(s.prefix, obj.name)
            os.makedirs(out_dir, exist_ok=True)
            if s.fmt == 'dds':
                file = stem + '.dds'
                dxt1.write_dds(os.path.join(out_dir, file), rgb[::-1], s.dither)   # a .dds: rows top first
                shown = dxt1.roundtrip(rgb[::-1], s.dither)[::-1]
            else:
                file = stem + '.bmp'
                write_bmp(os.path.join(out_dir, file), rgb)
                shown = np.round(rgb)
            assign(obj, file, new_key(keys, file), log)
            out[obj.name] = BakeResult(file, size, shown, faces, time.time() - t)
            log(f'  {obj.name}: {file}, {size} x {size}, {inside.mean() * 100:.0f} % inside faces, '
                f'{time.time() - t:.0f} s')
    finally:
        lights.restore()
        for o in hidden:
            o.hide_render = False
        (scene.render.engine, scene.cycles.samples, scene.cycles.use_adaptive_sampling,
         scene.cycles.sample_clamp_indirect, active) = keep
        if active is not None and active.name in bpy.context.view_layer.objects:
            bpy.context.view_layer.objects.active = active
    return out
