"""Euler/quaternion and bone-space round trips (pure Python, no Blender)."""

import math
import random
import unittest

import _plugin  # noqa: F401
from vietcong_bes.core import anim_math as am
from vietcong_bes.core.stg_parser import euler_to_quaternion
from vietcong_bes.core.stg_writer import quaternion_to_euler


def reference_euler_quaternion(angles):
    """Independent transcription of logs.dll EulerQuaternion 0x1008d2a0."""
    def mul(a, b):  # Fn1008d150
        return [a[0] * b[0] - b[1] * a[1] - b[2] * a[2] - b[3] * a[3],
                a[1] * b[0] + b[1] * a[0] + b[3] * a[2] - b[2] * a[3],
                a[2] * b[0] + b[2] * a[0] + b[1] * a[3] - b[3] * a[1],
                a[3] * b[0] + b[3] * a[0] + b[2] * a[1] - b[1] * a[2]]
    pitch = angles[1] * -0.008726646
    yaw = angles[0] * 0.008726646
    roll = angles[2] * -0.008726646
    x = [math.cos(pitch), math.sin(pitch), 0.0, 0.0]
    y = [math.cos(yaw), 0.0, math.sin(yaw), 0.0]
    z = [math.cos(roll), 0.0, 0.0, math.sin(roll)]
    out = mul(mul(z, x), y)
    return [0.0 if -0.0001 < c < 0.0001 else c for c in out]


def same_rotation(a, b, tol=1e-6):
    d1 = max(abs(i - j) for i, j in zip(a, b))
    d2 = max(abs(i + j) for i, j in zip(a, b))
    return min(d1, d2) < tol


def random_unit_quat(rng):
    q = [rng.gauss(0, 1) for _ in range(4)]
    return am.quat_normalize(q)


class EulerTest(unittest.TestCase):

    def test_forward_matches_engine(self):
        rng = random.Random(1)
        for _ in range(5000):
            a = [rng.uniform(-360, 360) for _ in range(3)]
            self.assertTrue(same_rotation(euler_to_quaternion(*a), reference_euler_quaternion(a), 1e-9), a)

    def test_inverse_round_trip(self):
        rng = random.Random(2)
        for _ in range(5000):
            a = [rng.uniform(-360, 360) for _ in range(3)]
            q = reference_euler_quaternion(a)
            back = quaternion_to_euler(*q)
            # The engine zeroes components below 1e-4, so compare loosely
            self.assertTrue(same_rotation(reference_euler_quaternion(back), q, 2e-4), (a, back))

    def test_inverse_of_arbitrary_quaternion(self):
        rng = random.Random(3)
        for _ in range(5000):
            q = random_unit_quat(rng)
            e = am.engine_quat_to_euler(q)
            self.assertTrue(same_rotation(reference_euler_quaternion(e), q, 2e-4), q)

    def test_single_axis_examples(self):
        # a0 rotates about engine Y with +, a1 about X with -, a2 about Z with -
        for a in ((30, 0, 0), (0, 30, 0), (0, 0, 30), (10, 20, 30)):
            back = quaternion_to_euler(*euler_to_quaternion(*a))
            for x, y in zip(a, back):
                self.assertAlmostEqual(x, y, places=4)


class BoneSpaceTest(unittest.TestCase):

    def test_pose_basis_round_trip(self):
        rng = random.Random(4)
        for _ in range(2000):
            rest = random_unit_quat(rng)
            a = [rng.uniform(-170, 170) for _ in range(3)]
            q_engine = am.engine_euler_to_quat(*a)
            basis = am.local_to_pose_basis(am.engine_to_armature_quat(q_engine), rest)
            local = am.pose_basis_to_local(basis, rest)
            q_back = am.armature_to_engine_quat(local)
            self.assertTrue(same_rotation(q_back, q_engine, 1e-9))
            e = am.engine_quat_to_euler(q_back)
            self.assertTrue(same_rotation(am.engine_euler_to_quat(*e), q_engine, 2e-4))

    def test_basis_reproduces_armature_rotation(self):
        # rest * basis == local * rest (bone keeps its rest orientation offset)
        rng = random.Random(5)
        for _ in range(500):
            rest = random_unit_quat(rng)
            local = random_unit_quat(rng)
            basis = am.local_to_pose_basis(local, rest)
            self.assertTrue(same_rotation(am.quat_mul(rest, basis), am.quat_mul(local, rest), 1e-9))

    def test_position_round_trip(self):
        rng = random.Random(6)
        for _ in range(500):
            v = [rng.uniform(-200, 200) for _ in range(3)]
            p = am.stream_to_skeleton_position(v, am.DEFAULT_SKELETON_SCALE)
            back = am.skeleton_to_stream_position(p, am.DEFAULT_SKELETON_SCALE)
            for x, y in zip(v, back):
                self.assertAlmostEqual(x, y, places=6)
        # PoseNode::Evaluate: type0 -> +x, type1 -> +z, type2 -> -y
        self.assertEqual(am.stream_to_skeleton_position((1.0, 2.0, 3.0), 1.0), (1.0, -3.0, 2.0))


if __name__ == '__main__':
    unittest.main()
