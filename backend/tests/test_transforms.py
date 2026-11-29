"""
Phase 1B Transform Parity, SE(3) Invariant, Kabsch, and API Tests.

Verifies exact parity between backend SE(3) rigid transforms and Three.js
(three@0.186.1) intrinsic Euler 'XYZ' transforms:

    p_world = R_XYZ @ p_local + t
    p_local = R_XYZ^T @ (p_world - t)

Note on tolerances:
- Exact float64 trigonometric/matrix operations match within 1e-12.
- Three.js golden vectors generated via Euler('XYZ') -> Quaternion -> Matrix4
  match within 1e-12 (double-precision IEEE-754 rounding).
- API response comparisons allow 1e-6 where values may be rounded on display.
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.app.services.transforms import (
    CANONICAL_EULER_ORDER,
    compose_se3_from_transform,
    euler_xyz_to_matrix,
    inverse_transform_point_se3,
    transform_local_point_xyz,
    transform_point_se3,
    validate_rotation_matrix,
)

# Independently generated using three@0.186.1:
#   const e = new THREE.Euler(rx*pi/180, ry*pi/180, rz*pi/180, 'XYZ');
#   const m = new THREE.Matrix4().compose(new THREE.Vector3(...t), new THREE.Quaternion().setFromEuler(e), new THREE.Vector3(1,1,1));
#   const world = new THREE.Vector3(...p).applyMatrix4(m).toArray();
THREEJS_GOLDEN_VECTORS = [
    {
        "name": "zero",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [0.0, 0.0, 0.0],
        "world": [12.3, -4.5, 6.7],
        "R": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
    },
    {
        "name": "single_x",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [25.0, 0.0, 0.0],
        "world": [12.3, -6.909927395327611, 4.170479995312408],
        "R": [
            [1.0, 0.0, 0.0],
            [0.0, 0.9063077870366499, -0.42261826174069944],
            [0.0, 0.42261826174069944, 0.9063077870366499],
        ],
    },
    {
        "name": "single_y",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [0.0, 35.0, 0.0],
        "world": [13.91853226830661, -4.5, -1.566671470381622],
        "R": [
            [0.8191520442889918, 0.0, 0.573576436351046],
            [0.0, 1.0, 0.0],
            [-0.573576436351046, 0.0, 0.8191520442889918],
        ],
    },
    {
        "name": "single_z",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [0.0, 0.0, 45.0],
        "world": [11.879393923934, 5.515432893255071, 6.7],
        "R": [
            [0.7071067811865475, -0.7071067811865476, 0.0],
            [0.7071067811865476, 0.7071067811865475, 0.0],
            [0.0, 0.0, 1.0],
        ],
    },
    {
        "name": "two_xy",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [25.0, 35.0, 0.0],
        "world": [13.91853226830661, -3.416281068133498, -3.3216687311681676],
        "R": [
            [0.8191520442889918, -1.3877787807814457e-17, 0.573576436351046],
            [0.242403876506104, 0.9063077870366499, -0.34618861305875415],
            [-0.5198367907256845, 0.4226182617406994, 0.7424038765061041],
        ],
    },
    {
        "name": "two_xz",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [25.0, 0.0, 45.0],
        "world": [11.879393923934, 2.1671374263724648, 8.40318483524049],
        "R": [
            [0.7071067811865475, -0.7071067811865476, 0.0],
            [0.6408563820557885, 0.6408563820557885, -0.42261826174069944],
            [0.29883623873011983, 0.29883623873011983, 0.9063077870366499],
        ],
    },
    {
        "name": "two_yz",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [0.0, 35.0, 45.0],
        "world": [13.573991941256772, 5.5154328932550705, -1.3254217361640865],
        "R": [
            [0.5792279653395692, -0.5792279653395691, 0.573576436351046],
            [0.7071067811865475, 0.7071067811865476, -2.7755575615628914e-17],
            [-0.4055797876726388, 0.4055797876726388, 0.8191520442889918],
        ],
    },
    {
        "name": "three_xyz",
        "p": [12.3, -4.5, 6.7],
        "t": [0.0, 0.0, 0.0],
        "rotDeg": [25.0, 35.0, 45.0],
        "world": [13.573991941256772, 5.5588272102461564, 1.129682621501788],
        "R": [
            [0.5792279653395692, -0.5792279653395692, 0.573576436351046],
            [0.8122618069191611, 0.4694509571924159, -0.34618861305875415],
            [-0.06874388110226376, 0.6664163585625034, 0.7424038765061041],
        ],
    },
    {
        "name": "mixed_neg_trans",
        "p": [12.3, -4.5, 6.7],
        "t": [15.25, -28.5, 102.75],
        "rotDeg": [-17.5, 42.25, -110.0],
        "world": [13.510773831361007, -34.85855293341806, 115.90195411059672],
        "R": [
            [-0.2531695100553044, 0.6955775121713388, 0.672366807434668],
            [-0.827049575617032, -0.5161817833304647, 0.22258788383348377],
            [0.5018906241902157, -0.4997282172534507, 0.7059585754353039],
        ],
    },
    {
        "name": "gimbal_pos90",
        "p": [12.3, -4.5, 6.7],
        "t": [-5.0, 12.0, 3.0],
        "rotDeg": [30.0, 90.0, -20.0],
        "world": [1.700000000000002, 9.704237696748306, -9.89455216155135],
        "R": [
            [0.0, 5.551115123125783e-17, 1.0000000000000002],
            [0.1736481776669303, 0.984807753012208, -8.326672684688674e-17],
            [-0.9848077530122082, 0.1736481776669303, 0.0],
        ],
    },
]


def _assert_vec_close(test_case: unittest.TestCase, actual, expected, tol: float = 1e-12, msg: str = "") -> None:
    test_case.assertEqual(len(actual), len(expected), msg)
    for i, (a, e) in enumerate(zip(actual, expected)):
        test_case.assertLessEqual(
            abs(a - e),
            tol,
            f"{msg} index={i}: actual={a}, expected={e}, diff={abs(a - e)}",
        )


def _assert_mat_close(test_case: unittest.TestCase, actual, expected, tol: float = 1e-12, msg: str = "") -> None:
    test_case.assertEqual(len(actual), 3, msg)
    for r in range(3):
        _assert_vec_close(test_case, actual[r], expected[r], tol=tol, msg=f"{msg} row={r}")


class TestSE3TransformParity(unittest.TestCase):
    def test_threejs_golden_vectors_and_matrices(self):
        """Verify exact parity with three@0.186.1 across zero, single, two, three-axis, mixed/negative, and gimbal-lock poses."""
        for vec in THREEJS_GOLDEN_VECTORS:
            with self.subTest(case=vec["name"]):
                rot = euler_xyz_to_matrix(vec["rotDeg"])
                _assert_mat_close(self, rot, vec["R"], tol=1e-12, msg=vec["name"])

                transform = {
                    "translation": vec["t"],
                    "rotationDeg": vec["rotDeg"],
                    "coordinateUnit": "unknown",
                    "unitVerified": False,
                }
                world = transform_local_point_xyz(vec["p"], transform)
                _assert_vec_close(self, world, vec["world"], tol=1e-12, msg=vec["name"])

    def test_rotation_matrix_orthonormality_and_determinant_plus_one(self):
        angle_sets = [
            [0.0, 0.0, 0.0],
            [25.0, 0.0, 0.0],
            [0.0, 35.0, 0.0],
            [0.0, 0.0, 45.0],
            [25.0, 35.0, 0.0],
            [25.0, 0.0, 45.0],
            [0.0, 35.0, 45.0],
            [25.0, 35.0, 45.0],
            [-17.5, 42.25, -110.0],
            [30.0, 90.0, -20.0],
        ]
        for angles in angle_sets:
            with self.subTest(angles=angles):
                rot = euler_xyz_to_matrix(angles)
                validated = validate_rotation_matrix(rot, tol=1e-12)
                # Explicit R^T @ R == I check
                for i in range(3):
                    for j in range(3):
                        dot = sum(validated[k][i] * validated[k][j] for k in range(3))
                        expected = 1.0 if i == j else 0.0
                        self.assertAlmostEqual(dot, expected, delta=1e-12)
                det = (
                    validated[0][0] * (validated[1][1] * validated[2][2] - validated[1][2] * validated[2][1])
                    - validated[0][1] * (validated[1][0] * validated[2][2] - validated[1][2] * validated[2][0])
                    + validated[0][2] * (validated[1][0] * validated[2][1] - validated[1][1] * validated[2][0])
                )
                self.assertAlmostEqual(det, 1.0, delta=1e-12)

    def test_local_world_local_round_trip(self):
        points = [
            [0.0, 0.0, 0.0],
            [12.3, -4.5, 6.7],
            [-50.25, 18.75, -9.125],
        ]
        for vec in THREEJS_GOLDEN_VECTORS:
            rot, trans = compose_se3_from_transform({"translation": vec["t"], "rotationDeg": vec["rotDeg"]})
            for p_local in points:
                with self.subTest(case=vec["name"], point=p_local):
                    p_world = transform_point_se3(p_local, rot, trans)
                    p_recovered = inverse_transform_point_se3(p_world, rot, trans)
                    _assert_vec_close(self, p_recovered, p_local, tol=1e-12, msg=vec["name"])

                    # Re-project recovered point back to world
                    p_world_2 = transform_point_se3(p_recovered, rot, trans)
                    _assert_vec_close(self, p_world_2, p_world, tol=1e-12, msg=vec["name"])

    def test_rejects_improper_or_non_canonical_transforms(self):
        # Unsupported Euler order
        with self.assertRaises(ValueError):
            compose_se3_from_transform({"translation": [0, 0, 0], "rotationDeg": [10, 20, 30], "eulerOrder": "ZYX"})

        # Reflection matrix (det = -1) rejected
        with self.assertRaises(ValueError):
            validate_rotation_matrix([[-1, 0, 0], [0, 1, 0], [0, 0, 1]])

        # Non-orthonormal matrix rejected
        with self.assertRaises(ValueError):
            validate_rotation_matrix([[2, 0, 0], [0, 1, 0], [0, 0, 1]])

    def test_canonical_euler_constant_and_legacy_dict_compatibility(self):
        self.assertEqual(CANONICAL_EULER_ORDER, "XYZ")
        # Legacy dict without eulerOrder or rotationMatrix must default cleanly to R_XYZ
        legacy = {"translation": [15.25, -28.5, 102.75], "rotationDeg": [-17.5, 42.25, -110.0]}
        world = transform_local_point_xyz([12.3, -4.5, 6.7], legacy)
        _assert_vec_close(self, world, THREEJS_GOLDEN_VECTORS[8]["world"], tol=1e-12)


class TestKabschAndAPITransformParity(unittest.TestCase):
    def test_kabsch_se3_consistency_with_euler_xyz(self):
        """Verify calculate_rigid_registration recovers exact canonical R_XYZ + t from SE(3)-transformed landmarks."""
        from backend.app.services.registration import apply_rigid_transform, calculate_rigid_registration

        rot_deg = [-17.5, 42.25, -110.0]
        trans = [15.25, -28.5, 102.75]
        rot = euler_xyz_to_matrix(rot_deg)

        source = [
            [0.0, 0.0, 0.0],
            [12.3, -4.5, 6.7],
            [-14.0, 22.0, -8.5],
            [5.5, 11.2, 31.4],
        ]
        target = [transform_point_se3(pt, rot, trans) for pt in source]

        reg = calculate_rigid_registration(source, target)
        self.assertLess(reg["rmseMm"], 1e-11)
        _assert_mat_close(self, reg["rotation"], rot, tol=1e-11, msg="Kabsch R vs R_XYZ")
        _assert_vec_close(self, reg["translation"], trans, tol=1e-11, msg="Kabsch t vs SE(3) t")

        for pt, expected in zip(source, target):
            _assert_vec_close(self, apply_rigid_transform(pt, reg), expected, tol=1e-11)

    def test_api_multi_axis_reference_point_measurement_and_unit_preservation(self):
        """
        Verify /implant-planning, /implant-reference-points, /measurements, and /implant-analysis
        compute world reference points matching Three.js XYZ parity and preserve unverified unit metadata.
        """
        from fastapi.testclient import TestClient
        from backend.app.main import app
        from backend.app.storage.sqlite import SqliteCaseStore
        import backend.app.storage as storage_module
        from backend.app.config import settings

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            temp_db_path = tf.name
        tmp_dir = tempfile.mkdtemp()

        test_store = SqliteCaseStore(db_path=temp_db_path)
        test_store.initialize()
        prev_store = storage_module.set_case_store(test_store)
        orig_data_dir = settings.DATA_DIR
        try:
            settings.DATA_DIR = tmp_dir

            client = TestClient(app)
            doc = test_store.get_user_by_email("doctor@shouldertwin.org")
            token, _ = test_store.create_session(user_id=doc["id"])
            headers = {"Authorization": f"Bearer {token}"}

            case = client.post(
                "/api/cases",
                json={
                    "name": "SE3 Parity Subject",
                    "demographics": {
                        "researchSubjectId": "PARITY-001",
                        "ageBand": "41-60",
                        "biologicalSex": "undisclosed",
                        "indication": "Research Normative",
                        "affectedSide": "right",
                    },
                },
                headers=headers,
            ).json()

            model = client.post(
                f"/api/cases/{case['id']}/models",
                files={"file": ("bone.obj", b"v 0 0 0\nv 40 0 0\nv 0 40 0\nv 0 0 40\nf 1 2 3\n", "text/plain")},
                headers=headers,
            ).json()["model"]
            self.assertEqual(model["unit"], "unknown")
            self.assertFalse(model["unitVerified"])

            implant = client.post(
                f"/api/cases/{case['id']}/implants",
                files={"file": ("stem.obj", b"v 0 0 0\nv 10 0 0\nv 0 10 0\nf 1 2 3\n", "text/plain")},
                data={"metadata": json.dumps({"unit": "unknown", "unitVerified": False})},
                headers=headers,
            ).json()["implant"]

            golden = THREEJS_GOLDEN_VECTORS[8]  # mixed_neg_trans: t=[15.25,-28.5,102.75], rot=[-17.5,42.25,-110]
            plan_payload = {
                "patientModelId": model["id"],
                "patientModelVersion": model["version"],
                "implantAssetId": implant["id"],
                "implantAssetVersion": implant["version"],
                "implantTransform": {
                    "translation": golden["t"],
                    "rotationDeg": golden["rotDeg"],
                    "coordinateUnit": "unknown",
                    "unitVerified": False,
                },
            }
            saved_plan = client.put(
                f"/api/cases/{case['id']}/implant-planning",
                json=plan_payload,
                headers=headers,
            )
            self.assertEqual(saved_plan.status_code, 200, saved_plan.text)
            saved_transform = saved_plan.json()["implantTransform"]
            self.assertEqual(saved_transform["eulerOrder"], "XYZ")
            self.assertEqual(saved_transform["coordinateUnit"], "unknown")
            self.assertFalse(saved_transform["unitVerified"])
            _assert_mat_close(self, saved_transform["rotationMatrix"], golden["R"], tol=1e-12)

            # Unsupported eulerOrder must fail cleanly
            bad_order = client.put(
                f"/api/cases/{case['id']}/implant-planning",
                json={
                    **plan_payload,
                    "implantTransform": {**plan_payload["implantTransform"], "eulerOrder": "ZYX"},
                },
                headers=headers,
            )
            self.assertEqual(bad_order.status_code, 422)

            # Landmark at [20, 0, 0] + implant reference at golden['p'] = [12.3, -4.5, 6.7]
            lm_point = [20.0, 0.0, 0.0]
            landmark = client.post(
                f"/api/cases/{case['id']}/landmarks",
                json={
                    "name": "Target LM",
                    "coordinatesMm": lm_point,
                    "modelId": model["id"],
                    "modelVersion": model["version"],
                    "coordinateUnit": "unknown",
                    "unitVerified": False,
                },
                headers=headers,
            ).json()

            ref = client.post(
                f"/api/cases/{case['id']}/implant-reference-points",
                json={
                    "implantAssetId": implant["id"],
                    "implantAssetVersion": implant["version"],
                    "name": "Tip",
                    "coordinatesLocal": golden["p"],
                    "coordinateUnit": "unknown",
                    "unitVerified": False,
                },
                headers=headers,
            ).json()

            meas = client.post(
                f"/api/cases/{case['id']}/measurements",
                json={
                    "type": "point_to_point",
                    "modelId": model["id"],
                    "modelVersion": model["version"],
                    "pointRefs": [
                        {"kind": "implant_reference", "id": ref["id"]},
                        {"kind": "landmark", "id": landmark["id"]},
                    ],
                    "implantAssetId": implant["id"],
                    "displayUnit": "unknown",
                    "label": "Multi-axis parity check",
                },
                headers=headers,
            )
            self.assertEqual(meas.status_code, 201, meas.text)
            meas_json = meas.json()
            _assert_vec_close(self, meas_json["pointA"], golden["world"], tol=1e-9, msg="API world reference point")
            self.assertEqual(meas_json["displayUnit"], "unknown")
            self.assertFalse(meas_json["scaleVerified"])
            expected_dist = math.sqrt(sum((golden["world"][i] - lm_point[i]) ** 2 for i in range(3)))
            self.assertAlmostEqual(meas_json["rawDistance"], expected_dist, delta=1e-9)

            # Spatial AABB bounds check with multi-axis rotation
            analysis = client.post(
                f"/api/cases/{case['id']}/implant-analysis",
                json=plan_payload,
                headers=headers,
            )
            self.assertEqual(analysis.status_code, 200, analysis.text)
            self.assertEqual(analysis.json()["status"], "current")
        finally:
            storage_module.set_case_store(prev_store)
            test_store.close()
            settings.DATA_DIR = orig_data_dir
            for path in (temp_db_path, f"{temp_db_path}.migration.lock"):
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            for root_dir, dirs, files in os.walk(tmp_dir, topdown=False):
                for f in files:
                    os.remove(os.path.join(root_dir, f))
                for d in dirs:
                    os.rmdir(os.path.join(root_dir, d))
            if os.path.exists(tmp_dir):
                os.rmdir(tmp_dir)
