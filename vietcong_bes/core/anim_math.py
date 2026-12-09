# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
Engine animation math (Ptero-Engine-II, logs.dll), pure Python.

Sources (byte-matched logs.dll reconstruction):
- EulerQuaternion 0x1008d2a0: STG Euler triplet (degrees) -> quaternion
  q = Qz(-a2) * Qx(-a1) * Qy(+a0), quaternion layout (w, x, y, z).
- Fn1008d150: Hamilton product a * b.
- PoseNode::Evaluate 0x10105ea0: rot(node) = q_channel * rot(parent) and
  position channels type 0 -> x += v, type 1 -> z += v, type 2 -> y -= v
  (BVH Y-up stream into the Z-up skeleton/mesh space).

Blender armature space equals the skeleton/mesh space of the BES file
(the importer uses raw coordinates), so only the rotation convention, the
bind pose of the skeleton (engine_to_bind_relative) and the rest
orientation of each Blender bone have to be converted.
"""

import math
from typing import Sequence, Tuple

Quat = Tuple[float, float, float, float]
Vec3 = Tuple[float, float, float]

# Unproven, see report (anim_plugin_report.md, D1): PoseRotateVector 0x1008d3f0
# is byte-matched only as assembly ("asm_quat_transposed"). The engine combines
# rotations as local * parent, i.e. row-vector (transposed) convention, so a
# Blender (column-vector) rotation is the conjugate of the engine quaternion.
# This is also the only choice consistent with the BVH Z,X,Y channel order.
ENGINE_QUAT_IS_TRANSPOSED = True

# Unproven, see report (D2): the engine adds the raw stream position (BVH
# units, Hips ~100 high) to the bind offset without a visible scale. We assume
# the skeleton scale of chunk 0x51 (the factor applied to the bone offsets).
def stream_position_scale(skeleton_scale: float) -> float:
    """Factor from STG position units to skeleton units (unproven, see report)."""
    return skeleton_scale


# Skeleton scale of the shipped characters (0x51 of CCP_T01(BAHNAR).BES,
# "kostra_new.bvh"); used only when an armature carries no stored scale.
DEFAULT_SKELETON_SCALE = 0.009666570462286472

_HALF_DEG = 0.008726646  # pi / 360 as used by EulerQuaternion


def quat_mul(a: Sequence[float], b: Sequence[float]) -> Quat:
    """Hamilton product a * b (logs.dll Fn1008d150)."""
    return (
        a[0] * b[0] - b[1] * a[1] - b[2] * a[2] - b[3] * a[3],
        a[1] * b[0] + b[1] * a[0] + b[3] * a[2] - b[2] * a[3],
        a[2] * b[0] + b[2] * a[0] + b[1] * a[3] - b[3] * a[1],
        a[3] * b[0] + b[3] * a[0] + b[2] * a[1] - b[1] * a[2],
    )


def quat_conj(q: Sequence[float]) -> Quat:
    return (q[0], -q[1], -q[2], -q[3])


def quat_normalize(q: Sequence[float]) -> Quat:
    n = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3])
    if n == 0.0:
        return (1.0, 0.0, 0.0, 0.0)
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def quat_rotate(q: Sequence[float], v: Sequence[float]) -> Vec3:
    """Rotate v by unit q in column-vector convention (q v q*)."""
    r = quat_mul(quat_mul(q, (0.0, v[0], v[1], v[2])), quat_conj(q))
    return (r[1], r[2], r[3])


def engine_euler_to_quat(a0: float, a1: float, a2: float) -> Quat:
    """STG Euler triplet (degrees) to engine quaternion, exactly as 0x1008d2a0."""
    pitch = a1 * -_HALF_DEG
    yaw = a0 * _HALF_DEG
    roll = a2 * -_HALF_DEG
    qx = (math.cos(pitch), math.sin(pitch), 0.0, 0.0)
    qy = (math.cos(yaw), 0.0, math.sin(yaw), 0.0)
    qz = (math.cos(roll), 0.0, 0.0, math.sin(roll))
    out = quat_mul(quat_mul(qz, qx), qy)
    return tuple(0.0 if -0.0001 < c < 0.0001 else c for c in out)


def engine_quat_to_euler(q: Sequence[float]) -> Vec3:
    """Exact inverse of engine_euler_to_quat (degrees, each in -180..180).

    R(q) = Rz(alpha) Rx(beta) Ry(gamma) with alpha = -a2, beta = -a1, gamma = a0.
    """
    w, x, y, z = quat_normalize(q)
    r01 = 2.0 * (x * y - w * z)
    r11 = 1.0 - 2.0 * (x * x + z * z)
    r20 = 2.0 * (x * z - w * y)
    r21 = 2.0 * (y * z + w * x)
    r22 = 1.0 - 2.0 * (x * x + y * y)
    r00 = 1.0 - 2.0 * (y * y + z * z)
    r10 = 2.0 * (x * y + w * z)
    beta = math.asin(max(-1.0, min(1.0, r21)))
    if abs(r21) < 0.9999999:
        gamma = math.atan2(-r20, r22)
        alpha = math.atan2(-r01, r11)
    else:
        gamma = 0.0
        alpha = math.atan2(r10, r00)
    deg = 180.0 / math.pi
    return (gamma * deg, -beta * deg, -alpha * deg)


def engine_to_armature_quat(q: Sequence[float]) -> Quat:
    """Engine local rotation -> column-vector rotation in armature axes."""
    return quat_conj(q) if ENGINE_QUAT_IS_TRANSPOSED else tuple(q)


def armature_to_engine_quat(q: Sequence[float]) -> Quat:
    return quat_conj(q) if ENGINE_QUAT_IS_TRANSPOSED else tuple(q)


def matrix3_to_quat(m: Sequence[float]) -> Quat:
    """Quaternion (w, x, y, z) of the rotation in a row-major 4x4 (16 floats)
    or 3x3 (9 floats) BES matrix, normalized.

    A 0x52 bind matrix stores the engine rotation the same way an engine
    quaternion builds its matrix: the root of AGQ_KRYSA.BES has matrix1 rows
    (1 0 0)(0 0 -1)(0 1 0), the matrix of EulerQuaternion(0, 270, 0), which
    is the root channel of the animal's animations.
    """
    if len(m) >= 16:
        r = [[m[0], m[1], m[2]], [m[4], m[5], m[6]], [m[8], m[9], m[10]]]
    else:
        r = [[m[0], m[1], m[2]], [m[3], m[4], m[5]], [m[6], m[7], m[8]]]
    trace = r[0][0] + r[1][1] + r[2][2]
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        q = (0.25 * s, (r[2][1] - r[1][2]) / s, (r[0][2] - r[2][0]) / s, (r[1][0] - r[0][1]) / s)
    elif r[0][0] > r[1][1] and r[0][0] > r[2][2]:
        s = math.sqrt(1.0 + r[0][0] - r[1][1] - r[2][2]) * 2.0
        q = ((r[2][1] - r[1][2]) / s, 0.25 * s, (r[0][1] + r[1][0]) / s, (r[0][2] + r[2][0]) / s)
    elif r[1][1] > r[2][2]:
        s = math.sqrt(1.0 + r[1][1] - r[0][0] - r[2][2]) * 2.0
        q = ((r[0][2] - r[2][0]) / s, (r[0][1] + r[1][0]) / s, 0.25 * s, (r[1][2] + r[2][1]) / s)
    else:
        s = math.sqrt(1.0 + r[2][2] - r[0][0] - r[1][1]) * 2.0
        q = ((r[1][0] - r[0][1]) / s, (r[0][2] + r[2][0]) / s, (r[1][2] + r[2][1]) / s, 0.25 * s)
    return quat_normalize(q)


IDENTITY: Quat = (1.0, 0.0, 0.0, 0.0)


def engine_to_bind_relative(q: Sequence[float], bind_local: Sequence[float] = IDENTITY,
                            bind_parent: Sequence[float] = IDENTITY) -> Quat:
    """Engine channel rotation of a bone -> its rotation away from the bind
    pose, as a column-vector rotation in armature axes.

    A channel is the bone's whole local rotation (PoseNode::Evaluate:
    rot(node) = q * rot(parent)); the skinned mesh was made in the bind pose,
    whose local rotation is matrix1 of the bone (bind_local) under the parent's
    world bind rotation matrix2 (bind_parent), both as engine quaternions
    (matrix3_to_quat). The characters' bind is all identity, so this is
    engine_to_armature_quat(q) for them; the hands and the animals were bound
    in a pose ("bez animace.bvh", "Kostra ruk.bvh").
    """
    parent = engine_to_armature_quat(bind_parent)
    relative = quat_mul(engine_to_armature_quat(q), quat_conj(engine_to_armature_quat(bind_local)))
    return quat_mul(quat_mul(parent, relative), quat_conj(parent))


def bind_relative_to_engine(local: Sequence[float], bind_local: Sequence[float] = IDENTITY,
                            bind_parent: Sequence[float] = IDENTITY) -> Quat:
    """Exact inverse of engine_to_bind_relative."""
    parent = engine_to_armature_quat(bind_parent)
    relative = quat_mul(quat_mul(quat_conj(parent), local), parent)
    return armature_to_engine_quat(quat_mul(relative, engine_to_armature_quat(bind_local)))


def local_to_pose_basis(q_local: Sequence[float], rest_q: Sequence[float]) -> Quat:
    """Armature-axis rotation away from the bind pose -> Blender pose bone
    rotation_quaternion: basis = rest^-1 * local * rest, rest =
    bone.matrix_local rotation (the Blender bone's own display orientation).
    """
    return quat_mul(quat_mul(quat_conj(rest_q), q_local), rest_q)


def pose_basis_to_local(q_basis: Sequence[float], rest_q: Sequence[float]) -> Quat:
    return quat_mul(quat_mul(rest_q, q_basis), quat_conj(rest_q))


def stream_to_skeleton_position(v: Sequence[float], skeleton_scale: float) -> Vec3:
    """STG position triplet (BVH, Y-up) -> skeleton-space offset (PoseNode::Evaluate)."""
    s = stream_position_scale(skeleton_scale)
    return (v[0] * s, -v[2] * s, v[1] * s)


def skeleton_to_stream_position(p: Sequence[float], skeleton_scale: float) -> Vec3:
    s = stream_position_scale(skeleton_scale)
    return (p[0] / s, p[2] / s, -p[1] / s)
