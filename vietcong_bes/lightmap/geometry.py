# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""Model clean-up before a bake: cracks and buried faces, both of which a lightmap shows up.

A model made of boxes that touch has two kinds of trouble a plain texture hides:

- **T-junctions**: an edge of one face with a corner of another face lying on it (a wall's band cut where the band
  beside it is not). The card draws the two edges a hair apart, and single pixels of whatever lies behind show
  through in a row - with a bake, the black inside of the wall. seal() splits such edges.
- **Buried faces**: faces pressed flat against another part, never seen (an armrest's side against the seat's end,
  the top of a wall's lower band under the band above). They get no light in a bake, so they are black, and
  where one touches a seen face along a line it wins a pixel there now and then - a row of dark dots.
  remove_buried_faces() deletes them; they also take lightmap room and triangles for nothing.
"""
import bmesh
import bpy
import mathutils
import mathutils.kdtree
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree


def seal(bm, eps=1e-5, log=print):
    """Close the cracks between faces in a bmesh, keeping each face's own corners, normals and UVs:
    1. corners closer than eps get one position, bit for bit (boxes that work their corners out from their own
       middles differ in the last bits);
    2. an edge with another corner lying on it is split there, and each face that gained corners is fanned from
       its middle into triangles, so the faces on both sides of every seam end at the same points."""
    bm.verts.index_update()
    bm.verts.ensure_lookup_table()
    tree = mathutils.kdtree.KDTree(len(bm.verts))
    for v in bm.verts:
        tree.insert(v.co, v.index)
    tree.balance()
    done, snapped = set(), 0
    for v in bm.verts:
        if v.index in done:
            continue
        for _, i, _ in tree.find_range(v.co, eps):
            if i not in done:
                snapped += bm.verts[i].co != v.co
                bm.verts[i].co = v.co.copy()
                done.add(i)

    def t_junctions():
        pts = np.unique(np.array([v.co[:] for v in bm.verts], np.float64), axis=0)
        for e in list(bm.edges):
            a, b = (np.array(v.co[:], np.float64) for v in e.verts)
            length = np.linalg.norm(b - a)
            if length < 2 * eps:
                continue
            d = (b - a) / length
            t = (pts - a) @ d
            off = np.linalg.norm(pts - a - np.outer(t, d), axis=1)
            on = (off < eps) & (t > eps) & (t < length - eps)
            if on.any():
                yield e, pts[on][np.argsort(t[on])]
    split, faces = 0, set()
    for e, pts in list(t_junctions()):
        faces.update(e.link_faces)
        start, edge = e.verts[0], e
        for p in pts:
            end = edge.other_vert(start)
            p = Vector(p)
            _, mid = bmesh.utils.edge_split(edge, start, (p - start.co).length / (end.co - start.co).length)
            mid.co = p
            edge = next(x for x in mid.link_edges if end in x.verts)
            start = mid
            split += 1
    left = sum(1 for _ in t_junctions())
    if left:
        raise RuntimeError(f'{left} T-junctions left after sealing')
    bmesh.ops.poke(bm, faces=[f for f in faces if f.is_valid], center_mode='MEAN')
    log(f'  sealed: {snapped} corners snapped, {split} T-junctions split, {len(faces)} faces fanned')
    return split


def _world_bvh(objects, depsgraph):
    verts, polys, owner = [], [], []
    for ob in objects:
        if ob.type != 'MESH':
            continue
        me = ob.evaluated_get(depsgraph).to_mesh()
        m = ob.matrix_world
        base = len(verts)
        verts.extend(m @ v.co for v in me.vertices)
        for p in me.polygons:
            polys.append([base + i for i in p.vertices])
            owner.append((ob.name, p.index))
        ob.evaluated_get(depsgraph).to_mesh_clear()
    return BVHTree.FromPolygons(verts, polys, epsilon=0.0), owner


def buried_faces(obj, others=(), depth=0.002, log=print):
    """Indices of obj's faces pressed flat against the inside of a part (of obj or of `others`): every sample
    point of the face (its middle and towards each corner), moved `depth` out along its normal, lies just behind
    another face - one within depth and a half whose outside it is not on."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    tree, owner = _world_bvh([obj, *others], depsgraph)
    m = obj.matrix_world
    nm = m.to_3x3().inverted_safe().transposed()
    out = []
    for p in obj.data.polygons:
        n = (nm @ p.normal).normalized()
        corners = [m @ obj.data.vertices[i].co for i in p.vertices]
        middle = sum(corners, Vector()) / len(corners)
        samples = [middle] + [c.lerp(middle, 0.25) for c in corners]
        buried = True
        for s in samples:
            q = s + n * depth
            behind = False
            for co, normal, index, dist in tree.find_nearest_range(q, depth * 1.5):
                if owner[index] == (obj.name, p.index):
                    continue
                off = q - co
                # q lies on the inside of that face, straight behind it - not just near its edge (a strip of floor
                # along the foot of a wall is near the wall's bottom face but not under it)
                if off.dot(normal) < -1e-7 and (off - normal * off.dot(normal)).length < 1e-5:
                    behind = True
                    break
            if not behind:
                buried = False
                break
        if buried:
            out.append(p.index)
    return out


def remove_buried_faces(obj, others=(), depth=0.002, log=print):
    """Delete obj's buried faces (buried_faces); returns how many went."""
    idx = set(buried_faces(obj, others, depth, log))
    if not idx:
        log(f'  {obj.name}: no buried faces')
        return 0
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.faces[i] for i in sorted(idx)], context='FACES')
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    log(f'  {obj.name}: {len(idx)} buried faces removed, {len(obj.data.polygons)} left')
    return len(idx)

