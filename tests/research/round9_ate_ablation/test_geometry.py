"""
Isolated unit tests for research/round9_ate_ablation (se3.py and geometry.py).

Uses Python stdlib unittest so the suite runs cleanly both under `python3 -m unittest`
and `pytest`, with zero clinical API, database, or third-party dependencies.
"""

from __future__ import annotations

import math
import os
import sys
import unittest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from research.round9_ate_ablation import (
    CANONICAL_EULER_ORDER,
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    AnatomicalSide,
    CylindricalHardwareSpec,
    GeometryValidationError,
    HardwareKind,
    LandmarkCovarianceSpec,
    RadialClearanceStatus,
    SE3Transform,
    SE3ValidationError,
    ScapularFrame,
    ScapularLandmarks,
    SolidSamplingConfig,
    SyntheticGlenoidVault,
    compose_se3,
    compute_glenoid_orientation,
    euler_xyz_deg_to_so3,
    euler_xyz_rad_to_so3,
    evaluate_hardware_clearance,
    exp_se3,
    exp_so3,
    geodesic_distance_so3,
    identity_so3,
    invert_se3,
    log_se3,
    log_so3,
    se3_error,
    so3_to_euler_xyz_rad,
    validate_covariance_matrix,
    validate_so3,
)
from research.round9_ate_ablation.se3 import mat3_det, mat3_mul, mat3_transpose, vec_norm, vec_sub


class TestSE3Operations(unittest.TestCase):
    def assertVecClose(self, actual, expected, tol=1e-11, msg=""):
        self.assertEqual(len(actual), len(expected), msg)
        for i, (a, e) in enumerate(zip(actual, expected)):
            self.assertLessEqual(abs(a - e), tol, f"{msg}[{i}]: {a} vs {e}")

    def assertMatClose(self, actual, expected, tol=1e-11, msg=""):
        self.assertEqual(len(actual), len(expected), msg)
        for r in range(len(actual)):
            self.assertVecClose(actual[r], expected[r], tol=tol, msg=f"{msg}[{r}]")

    def test_so3_validation_and_euler_xyz_round_trips(self):
        self.assertEqual(CANONICAL_EULER_ORDER, "XYZ")
        self.assertEqual(COORDINATE_SYSTEM, "DICOM_LPS")
        self.assertEqual(LENGTH_UNIT, "mm")

        # Matches three@0.186.1 mixed_neg_trans golden rotation
        rot = euler_xyz_deg_to_so3((-17.5, 42.25, -110.0))
        expected_r = (
            (-0.2531695100553044, 0.6955775121713388, 0.672366807434668),
            (-0.827049575617032, -0.5161817833304647, 0.22258788383348377),
            (0.5018906241902157, -0.4997282172534507, 0.7059585754353039),
        )
        self.assertMatClose(rot, expected_r, tol=1e-12)
        validate_so3(rot, tol=1e-12)

        # Round-trip including both gimbal-lock poles (+pi/2 and -pi/2)
        for angles_rad in (
            (0.0, 0.0, 0.0),
            (0.3, -0.7, 1.2),
            (0.5, math.pi / 2.0, -0.35),
            (-0.4, -math.pi / 2.0, 0.8),
        ):
            with self.subTest(angles_rad=angles_rad):
                r_mat = euler_xyz_rad_to_so3(angles_rad)
                recovered_angles = so3_to_euler_xyz_rad(r_mat)
                r_rebuilt = euler_xyz_rad_to_so3(recovered_angles)
                self.assertMatClose(r_rebuilt, r_mat, tol=1e-12)

        # Improper / non-orthonormal / non-finite rejections
        with self.assertRaises(SE3ValidationError):
            validate_so3(((-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))  # reflection
        with self.assertRaises(SE3ValidationError):
            validate_so3(((2.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))  # scale
        with self.assertRaises(SE3ValidationError):
            validate_so3(((float("nan"), 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))

    def test_near_zero_and_near_pi_rotation_handling(self):
        axes = (
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
            (1.0 / math.sqrt(14.0), -2.0 / math.sqrt(14.0), 3.0 / math.sqrt(14.0)),
        )
        angles = (
            0.0,
            1e-12,
            1e-7,
            1e-4,
            0.75,
            math.pi - 1e-4,
            math.pi - 1e-8,
            math.pi - 1e-12,
            math.pi,
        )
        for axis in axes:
            for theta in angles:
                with self.subTest(axis=axis, theta=theta):
                    omega = tuple(theta * c for c in axis)
                    r = exp_so3(omega)
                    validate_so3(r, tol=1e-11)
                    omega_back = log_so3(r, tol=1e-11)
                    r_back = exp_so3(omega_back)
                    self.assertMatClose(r_back, r, tol=1e-11)
                    self.assertAlmostEqual(vec_norm(omega_back), theta, delta=1e-10)
                    # Note: at exact theta == pi, +pi*u and -pi*u represent the same SO(3) rotation
                    if theta < math.pi - 1e-11:
                        self.assertVecClose(omega_back, omega, tol=1e-10)

    def test_se3_composition_inverse_and_exp_log_round_trip(self):
        t1 = SE3Transform.from_euler_xyz_deg((15.25, -28.5, 102.75), (-17.5, 42.25, -110.0))
        t2 = SE3Transform.from_euler_xyz_deg((-4.5, 19.0, 7.25), (65.0, -88.0, 15.5))
        t3 = SE3Transform.from_euler_xyz_deg((0.0, 0.0, -12.0), (180.0, 0.0, 0.0))

        # Inverse identities
        i1 = compose_se3(t1, invert_se3(t1))
        i2 = compose_se3(invert_se3(t1), t1)
        self.assertMatClose(i1.rotation, identity_so3(), tol=1e-12)
        self.assertVecClose(i1.translation, (0.0, 0.0, 0.0), tol=1e-12)
        self.assertMatClose(i2.rotation, identity_so3(), tol=1e-12)
        self.assertVecClose(i2.translation, (0.0, 0.0, 0.0), tol=1e-12)

        # Associativity & point action parity
        left = compose_se3(compose_se3(t1, t2), t3)
        right = compose_se3(t1, compose_se3(t2, t3))
        rot_err, trans_err = se3_error(left, right)
        self.assertLess(rot_err, 1e-11)
        self.assertLess(trans_err, 1e-11)

        p = (12.3, -4.5, 6.7)
        self.assertVecClose(left.transform_point(p), t1.transform_point(t2.transform_point(t3.transform_point(p))), tol=1e-11)
        self.assertVecClose(t1.inverse_transform_point(t1.transform_point(p)), p, tol=1e-11)

        # exp_se3 / log_se3 across zero, small, general, and near-pi twists
        twists = (
            (0.0, 0.0, 0.0, 4.0, -7.5, 11.2),
            (1e-9, -2e-9, 1.5e-9, -3.0, 8.0, 2.5),
            (0.3, -0.5, 0.9, 12.0, -6.5, 31.0),
            (math.pi - 1e-7, 0.0, 0.0, 5.0, -9.0, 14.0),
            (0.0, math.pi, 0.0, 5.0, -9.0, 14.0),
        )
        for tw in twists:
            with self.subTest(twist=tw):
                tr = exp_se3(tw)
                tw_back = log_se3(tr)
                tr_back = exp_se3(tw_back)
                r_err, t_err = se3_error(tr, tr_back)
                self.assertLess(r_err, 1e-11)
                self.assertLess(t_err, 1e-11)

        # Unverified metadata composition guard
        unverified = SE3Transform.identity(unit_verified=False)
        with self.assertRaises(SE3ValidationError):
            compose_se3(t1, unverified)
        with self.assertRaises(SE3ValidationError):
            unverified.require_verified_mm()

    def test_covariance_validation(self):
        valid_3x3 = ((1.0, 0.2, 0.0), (0.2, 0.8, -0.1), (0.0, -0.1, 0.5))
        cov = validate_covariance_matrix(valid_3x3, dim=3)
        self.assertEqual(len(cov), 3)

        # Singular PSD rank-deficient covariance allowed when require_positive_definite=False
        psd_rank1 = ((1.0, 1.0, 0.0), (1.0, 1.0, 0.0), (0.0, 0.0, 0.0))
        validate_covariance_matrix(psd_rank1, dim=3, require_positive_definite=False)
        with self.assertRaises(SE3ValidationError):
            validate_covariance_matrix(psd_rank1, dim=3, require_positive_definite=True)

        # Indefinite (negative eigenvalue), asymmetric, non-finite, wrong dim rejected
        with self.assertRaises(SE3ValidationError):
            validate_covariance_matrix(((1.0, 2.0, 0.0), (2.0, 1.0, 0.0), (0.0, 0.0, 1.0)), dim=3)
        with self.assertRaises(SE3ValidationError):
            validate_covariance_matrix(((1.0, 0.5, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), dim=3)
        with self.assertRaises(SE3ValidationError):
            validate_covariance_matrix(((1.0, 0.0), (0.0, 1.0)), dim=3)

        # Geodesic sanity
        sample_rot = euler_xyz_deg_to_so3((-17.5, 42.25, -110.0))
        self.assertAlmostEqual(geodesic_distance_so3(sample_rot, sample_rot), 0.0, delta=1e-12)


class TestScapularFrameAndGeometry(unittest.TestCase):
    def _right_landmarks(self, scale: float = 1.0) -> ScapularLandmarks:
        return ScapularLandmarks(
            side=AnatomicalSide.right,
            glenoid_center_mm=(-100.0 * scale, 0.0, 0.0),
            glenoid_superior_mm=(-100.0 * scale, 0.0, 18.0 * scale),
            glenoid_inferior_mm=(-100.0 * scale, 0.0, -18.0 * scale),
            trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            inferior_angle_mm=(0.0, 0.0, -110.0 * scale),
        )

    def _left_mirrored_landmarks(self, scale: float = 1.0) -> ScapularLandmarks:
        return ScapularLandmarks(
            side=AnatomicalSide.left,
            glenoid_center_mm=(100.0 * scale, 0.0, 0.0),
            glenoid_superior_mm=(100.0 * scale, 0.0, 18.0 * scale),
            glenoid_inferior_mm=(100.0 * scale, 0.0, -18.0 * scale),
            trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            inferior_angle_mm=(0.0, 0.0, -110.0 * scale),
        )

    def test_collinearity_and_scale_independent_angular_validation(self):
        # Exact collinearity fails at both standard and huge scales
        for scale in (0.1, 1.0, 100.0):
            with self.subTest(scale=scale):
                with self.assertRaises(GeometryValidationError):
                    ScapularLandmarks(
                        side=AnatomicalSide.right,
                        glenoid_center_mm=(-100.0 * scale, 0.0, 0.0),
                        glenoid_superior_mm=(-110.0 * scale, 0.0, 0.0),
                        glenoid_inferior_mm=(-90.0 * scale, 0.0, 0.0),
                        trigonum_scapulae_mm=(0.0, 0.0, 0.0),
                    )
                # Near-collinear (~2 deg < 5 deg threshold) also rejected regardless of scale
                dz = math.tan(math.radians(2.0)) * 20.0 * scale
                with self.assertRaises(GeometryValidationError):
                    ScapularLandmarks(
                        side=AnatomicalSide.right,
                        glenoid_center_mm=(-100.0 * scale, 0.0, 0.0),
                        glenoid_superior_mm=(-110.0 * scale, 0.0, dz),
                        glenoid_inferior_mm=(-90.0 * scale, 0.0, -dz),
                        trigonum_scapulae_mm=(0.0, 0.0, 0.0),
                    )
                # Well-conditioned 90-deg landmarks pass at 0.05x, 1x, 50x scale
                lm = self._right_landmarks(scale=scale)
                frame = ScapularFrame.from_landmarks(lm)
                self.assertAlmostEqual(frame.sin_landmark_angle, 1.0, delta=1e-12)

    def test_scapular_frame_handedness_inverse_and_laterality_invariance(self):
        for builder in (self._right_landmarks, self._left_mirrored_landmarks):
            frame = ScapularFrame.from_landmarks(builder())
            frame.verify_inverse_consistency(tol=1e-12)
            self.assertAlmostEqual(mat3_det(frame.t_lps_from_scap.rotation), 1.0, delta=1e-12)

            p_lps = (-95.0, -4.2, 11.7)
            p_scap = frame.point_to_scap(p_lps)
            p_back = frame.point_to_lps(p_scap)
            for a, b in zip(p_back, p_lps):
                self.assertAlmostEqual(a, b, delta=1e-12)

        # Arbitrary SE(3) rigid transformation covariance & glenoid version/inclination invariance
        rigid = SE3Transform.from_euler_xyz_deg((24.0, -13.5, 48.0), (22.0, -31.0, 57.0))
        base_right = self._right_landmarks()
        frame_base = ScapularFrame.from_landmarks(base_right)
        # 10 deg retroversion (tilted toward +Y posterior in LPS), 6 deg superior inclination
        v_rad = math.radians(-10.0)
        i_rad = math.radians(6.0)
        normal_base = frame_base.direction_to_lps((1.0, math.tan(v_rad), math.tan(i_rad)))
        orient_base = compute_glenoid_orientation(frame_base, normal_base)
        self.assertAlmostEqual(orient_base.version_deg, -10.0, delta=1e-11)
        self.assertAlmostEqual(orient_base.inclination_deg, 6.0, delta=1e-11)

        moved_right = ScapularLandmarks(
            side=AnatomicalSide.right,
            glenoid_center_mm=rigid.transform_point(base_right.glenoid_center_mm),
            glenoid_superior_mm=rigid.transform_point(base_right.glenoid_superior_mm),
            glenoid_inferior_mm=rigid.transform_point(base_right.glenoid_inferior_mm),
            trigonum_scapulae_mm=rigid.transform_point(base_right.trigonum_scapulae_mm),
            inferior_angle_mm=rigid.transform_point(base_right.inferior_angle_mm),  # type: ignore[arg-type]
        )
        frame_moved = ScapularFrame.from_landmarks(moved_right)
        orient_moved = compute_glenoid_orientation(frame_moved, rigid.transform_direction(normal_base))
        self.assertAlmostEqual(orient_moved.version_deg, orient_base.version_deg, delta=1e-11)
        self.assertAlmostEqual(orient_moved.inclination_deg, orient_base.inclination_deg, delta=1e-11)

        # Left mirrored scapula with identical 10 deg retroversion (+Y posterior in LPS) & 6 deg superior inclination
        frame_left = ScapularFrame.from_landmarks(self._left_mirrored_landmarks())
        # In left neutral frame, lateral = +X_LPS, posterior = +Y_LPS, superior = +Z_LPS
        normal_left = (1.0, math.tan(math.radians(10.0)), math.tan(i_rad))
        orient_left = compute_glenoid_orientation(frame_left, normal_left)
        self.assertAlmostEqual(orient_left.version_deg, -10.0, delta=1e-11)
        self.assertAlmostEqual(orient_left.inclination_deg, 6.0, delta=1e-11)

    def test_invalid_and_non_finite_geometry_inputs_rejected(self):
        # Unverified units / wrong unit / wrong coordinate system / non-finite / flipped inferior angle
        with self.assertRaises(GeometryValidationError):
            ScapularLandmarks(
                side=AnatomicalSide.right,
                glenoid_center_mm=(-100.0, 0.0, 0.0),
                glenoid_superior_mm=(-100.0, 0.0, 18.0),
                glenoid_inferior_mm=(-100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
                unit_verified=False,
            )
        with self.assertRaises(GeometryValidationError):
            ScapularLandmarks(
                side=AnatomicalSide.right,
                glenoid_center_mm=(-100.0, float("nan"), 0.0),
                glenoid_superior_mm=(-100.0, 0.0, 18.0),
                glenoid_inferior_mm=(-100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            )
        with self.assertRaises(GeometryValidationError):
            ScapularLandmarks(
                side=AnatomicalSide.right,
                glenoid_center_mm=(-100.0, 0.0, 0.0),
                glenoid_superior_mm=(-100.0, 0.0, 18.0),
                glenoid_inferior_mm=(-100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
                inferior_angle_mm=(0.0, 0.0, 90.0),  # superior to trigonum -> invalid
            )
        with self.assertRaises(GeometryValidationError):
            SyntheticGlenoidVault(vault_depth_mm=0.0, entry_radius_ap_mm=12.0, entry_radius_si_mm=15.0)
        with self.assertRaises(GeometryValidationError):
            SyntheticGlenoidVault(vault_depth_mm=25.0, entry_radius_ap_mm=12.0, entry_radius_si_mm=15.0, taper_ap=1.0)
        with self.assertRaises(GeometryValidationError):
            CylindricalHardwareSpec(
                component_id="peg_bad_exemption",
                kind=HardwareKind.peg,
                entry_point_local_mm=(0.0, 0.0, 0.0),
                axis_local=(-1.0, 0.0, 0.0),
                length_mm=15.0,
                radius_mm=3.0,
                entry_exemption_depth_mm=1.0,  # forbidden on pegs
            )
        with self.assertRaises(GeometryValidationError):
            SolidSamplingConfig(n_axial=1, n_angular=8)
        with self.assertRaises(GeometryValidationError):
            SolidSamplingConfig(n_axial=5, n_angular=8, radial_fractions=(0.0, 0.5))  # must include 1.0
        with self.assertRaises(GeometryValidationError):
            LandmarkCovarianceSpec(se3_tangent_cov=((-0.1, 0, 0, 0, 0, 0),) + ((0,) * 6,) * 5)


class TestHardwareClearanceAndExemptions(unittest.TestCase):
    def setUp(self) -> None:
        self.frame_right = ScapularFrame.from_landmarks(
            ScapularLandmarks(
                side=AnatomicalSide.right,
                glenoid_center_mm=(-100.0, 0.0, 0.0),
                glenoid_superior_mm=(-100.0, 0.0, 18.0),
                glenoid_inferior_mm=(-100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            )
        )
        self.vault = SyntheticGlenoidVault(
            vault_depth_mm=28.0,
            entry_radius_ap_mm=12.0,
            entry_radius_si_mm=16.0,
            taper_ap=0.25,
            taper_si=0.25,
        )
        self.sampling = SolidSamplingConfig(n_axial=11, n_angular=16, radial_fractions=(0.0, 0.5, 1.0))

    def test_peg_length_endpoint_consistency_and_sampling_limitations(self):
        entry = (0.0, 1.5, -2.0)
        tip = (-16.0, 1.5, -2.0)
        peg = CylindricalHardwareSpec.from_endpoints(
            component_id="central_peg",
            kind=HardwareKind.peg,
            entry_point_local_mm=entry,
            tip_point_local_mm=tip,
            radius_mm=3.5,
        )
        self.assertAlmostEqual(peg.length_mm, 16.0, delta=1e-12)
        for a, b in zip(peg.tip_point_local_mm, tip):
            self.assertAlmostEqual(a, b, delta=1e-12)

        # Arbitrary non-trivial pose in scapular frame
        pose_scap = SE3Transform.from_euler_xyz_deg((-1.0, 0.5, 1.0), (5.0, -3.0, 2.0))
        res = evaluate_hardware_clearance(peg, pose_scap, self.vault, self.frame_right, self.sampling)

        expected_entry = pose_scap.transform_point(entry)
        expected_tip = pose_scap.transform_point(tip)
        self.assertEqual(res.radial_status, RadialClearanceStatus.evaluated)
        self.assertEqual(res.exempt_radial_points, 0)
        self.assertAlmostEqual(res.sampled_centerline_length_mm, peg.length_mm, delta=1e-12)
        for a, b in zip(res.sampled_entry_center_scap_mm, expected_entry):
            self.assertAlmostEqual(a, b, delta=1e-12)
        for a, b in zip(res.sampled_tip_center_scap_mm, expected_tip):
            self.assertAlmostEqual(a, b, delta=1e-12)
        self.assertFalse(res.limitations.is_continuous_containment_proof)
        self.assertGreater(res.limitations.axial_step_mm, 0.0)
        self.assertGreater(res.limitations.angular_chord_mm, 0.0)
        self.assertTrue(res.overall_contained)

        # Peg near entry rim must NOT be exempted if it breaches radially
        breaching_peg = CylindricalHardwareSpec.from_endpoints(
            component_id="rim_breach_peg",
            kind=HardwareKind.peg,
            entry_point_local_mm=(0.0, 10.5, 0.0),
            tip_point_local_mm=(-10.0, 10.5, 0.0),
            radius_mm=3.0,  # 10.5 + 3.0 = 13.5 > 12.0 entry radius
        )
        breach_res = evaluate_hardware_clearance(
            breaching_peg, SE3Transform.identity(), self.vault, self.frame_right, self.sampling
        )
        self.assertFalse(breach_res.radial_contained)
        self.assertLess(breach_res.min_radial_clearance_mm, 0.0)
        self.assertFalse(breach_res.overall_contained)

    def test_screw_radial_exemption_vs_full_depth_checks(self):
        # Screw angled inward from medialized lateral rim seat: at d <= 3.5 mm it extends radially
        # beyond the 12.0 mm vault wall, so radial breach occurs ONLY inside entry exemption zone,
        # while deeper shaft (d > 3.5 mm) stays strictly inside vault and entry cap has d >= 0.
        inward_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="sup_screw",
            kind=HardwareKind.screw,
            entry_point_local_mm=(-1.5, 10.7, 0.0),
            tip_point_local_mm=(-21.5, 0.0, 0.0),
            radius_mm=2.0,
            entry_exemption_depth_mm=4.0,
        )
        res = evaluate_hardware_clearance(
            inward_screw, SE3Transform.identity(), self.vault, self.frame_right, self.sampling
        )
        self.assertEqual(res.radial_status, RadialClearanceStatus.evaluated)
        self.assertGreater(res.exempt_radial_points, 0)
        self.assertTrue(res.radial_contained)
        self.assertGreater(res.min_radial_clearance_mm, 0.0)
        self.assertTrue(res.depth_contained)
        self.assertTrue(res.overall_contained)

        # If exemption is removed (0.0), the exact same screw fails radial clearance!
        no_exempt_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="sup_screw_no_exempt",
            kind=HardwareKind.screw,
            entry_point_local_mm=(-1.5, 10.7, 0.0),
            tip_point_local_mm=(-21.5, 0.0, 0.0),
            radius_mm=2.0,
            entry_exemption_depth_mm=0.0,
        )
        res_no_ex = evaluate_hardware_clearance(
            no_exempt_screw, SE3Transform.identity(), self.vault, self.frame_right, self.sampling
        )
        self.assertFalse(res_no_ex.radial_contained)
        self.assertLess(res_no_ex.min_radial_clearance_mm, 0.0)

        # CRITICAL RULE: Depth MUST apply to EVERY screw point, even inside entry_exemption_depth_mm!
        shallow_vault = SyntheticGlenoidVault(
            vault_depth_mm=2.0,
            entry_radius_ap_mm=12.0,
            entry_radius_si_mm=16.0,
        )
        short_deep_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="shallow_vault_breach_screw",
            kind=HardwareKind.screw,
            entry_point_local_mm=(0.0, 12.5, 0.0),  # radially outside too, AND exempt!
            tip_point_local_mm=(-3.0, 12.5, 0.0),   # max depth 3.0 <= exemption 4.0, BUT > vault_depth 2.0!
            radius_mm=1.5,
            entry_exemption_depth_mm=4.0,
        )
        depth_fail_res = evaluate_hardware_clearance(
            short_deep_screw, SE3Transform.identity(), shallow_vault, self.frame_right, self.sampling
        )
        self.assertEqual(depth_fail_res.radial_status, RadialClearanceStatus.not_applicable_all_exempt)
        self.assertIsNone(depth_fail_res.min_radial_clearance_mm)
        self.assertFalse(depth_fail_res.depth_contained)
        self.assertAlmostEqual(depth_fail_res.min_depth_clearance_mm, -1.0, delta=1e-12)
        self.assertFalse(depth_fail_res.overall_contained)

        # Proud lateral protrusion (d < 0) inside exemption zone must ALSO fail depth_contained
        proud_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="proud_screw",
            kind=HardwareKind.screw,
            entry_point_local_mm=(1.5, 0.0, 0.0),  # d = -1.5 mm (lateral to glenoid face)
            tip_point_local_mm=(-2.5, 0.0, 0.0),   # d = +2.5 mm <= exemption 4.0
            radius_mm=1.5,
            entry_exemption_depth_mm=4.0,
        )
        proud_res = evaluate_hardware_clearance(
            proud_screw, SE3Transform.identity(), self.vault, self.frame_right, self.sampling
        )
        self.assertLess(proud_res.min_entry_axial_mm, 0.0)
        self.assertFalse(proud_res.depth_contained)
        self.assertFalse(proud_res.overall_contained)

    def test_all_exempt_radial_na_behavior(self):
        # Screw wholly inside entry_exemption_depth_mm and safely within vault depth:
        short_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="short_all_exempt",
            kind=HardwareKind.screw,
            entry_point_local_mm=(0.0, 0.0, 0.0),
            tip_point_local_mm=(-2.5, 0.0, 0.0),
            radius_mm=2.0,
            entry_exemption_depth_mm=3.0,
        )
        res = evaluate_hardware_clearance(
            short_screw, SE3Transform.identity(), self.vault, self.frame_right, self.sampling
        )
        self.assertEqual(res.radial_status, RadialClearanceStatus.not_applicable_all_exempt)
        self.assertEqual(res.evaluated_radial_points, 0)
        self.assertEqual(res.exempt_radial_points, res.total_sampled_points)
        self.assertIsNone(res.min_radial_clearance_mm)
        self.assertIsNone(res.radial_contained)
        self.assertTrue(res.depth_contained)
        self.assertAlmostEqual(res.min_depth_clearance_mm, 25.5, delta=1e-12)
        self.assertTrue(res.overall_contained)


class TestPartAGeometryHardening(unittest.TestCase):
    def test_malformed_manual_scapular_frame_rejected(self):
        valid = ScapularFrame.from_landmarks(
            ScapularLandmarks(
                side=AnatomicalSide.right,
                glenoid_center_mm=(-100.0, 0.0, 0.0),
                glenoid_superior_mm=(-100.0, 0.0, 18.0),
                glenoid_inferior_mm=(-100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            )
        )

        # Non-unit axis rejected
        with self.assertRaises(GeometryValidationError):
            ScapularFrame(
                side=valid.side,
                origin_lps_mm=valid.origin_lps_mm,
                lateral_axis_lps=(-2.0, 0.0, 0.0),
                superior_axis_lps=valid.superior_axis_lps,
                frame_y_axis_lps=valid.frame_y_axis_lps,
                anterior_axis_lps=valid.anterior_axis_lps,
                anterior_sign=valid.anterior_sign,
                t_lps_from_scap=valid.t_lps_from_scap,
                t_scap_from_lps=valid.t_scap_from_lps,
                sin_landmark_angle=valid.sin_landmark_angle,
            )

        # Left-handed frame_y_axis_lps rejected
        with self.assertRaises(GeometryValidationError):
            ScapularFrame(
                side=valid.side,
                origin_lps_mm=valid.origin_lps_mm,
                lateral_axis_lps=valid.lateral_axis_lps,
                superior_axis_lps=valid.superior_axis_lps,
                frame_y_axis_lps=(0.0, 1.0, 0.0),
                anterior_axis_lps=(0.0, 1.0, 0.0),
                anterior_sign=valid.anterior_sign,
                t_lps_from_scap=valid.t_lps_from_scap,
                t_scap_from_lps=valid.t_scap_from_lps,
                sin_landmark_angle=valid.sin_landmark_angle,
            )

        # Mismatched anterior_sign for right side or bool rejected
        with self.assertRaises(GeometryValidationError):
            ScapularFrame(
                side=valid.side,
                origin_lps_mm=valid.origin_lps_mm,
                lateral_axis_lps=valid.lateral_axis_lps,
                superior_axis_lps=valid.superior_axis_lps,
                frame_y_axis_lps=valid.frame_y_axis_lps,
                anterior_axis_lps=valid.anterior_axis_lps,
                anterior_sign=-1.0,
                t_lps_from_scap=valid.t_lps_from_scap,
                t_scap_from_lps=valid.t_scap_from_lps,
                sin_landmark_angle=valid.sin_landmark_angle,
            )
        with self.assertRaises(GeometryValidationError):
            ScapularFrame(
                side=valid.side,
                origin_lps_mm=valid.origin_lps_mm,
                lateral_axis_lps=valid.lateral_axis_lps,
                superior_axis_lps=valid.superior_axis_lps,
                frame_y_axis_lps=valid.frame_y_axis_lps,
                anterior_axis_lps=valid.anterior_axis_lps,
                anterior_sign=True,  # type: ignore[arg-type]
                t_lps_from_scap=valid.t_lps_from_scap,
                t_scap_from_lps=valid.t_scap_from_lps,
                sin_landmark_angle=valid.sin_landmark_angle,
            )

        # Inconsistent t_scap_from_lps inverse rejected
        bad_inv = SE3Transform.from_euler_xyz_deg((0.0, 0.0, 0.0), (10.0, 0.0, 0.0))
        with self.assertRaises(GeometryValidationError):
            ScapularFrame(
                side=valid.side,
                origin_lps_mm=valid.origin_lps_mm,
                lateral_axis_lps=valid.lateral_axis_lps,
                superior_axis_lps=valid.superior_axis_lps,
                frame_y_axis_lps=valid.frame_y_axis_lps,
                anterior_axis_lps=valid.anterior_axis_lps,
                anterior_sign=valid.anterior_sign,
                t_lps_from_scap=valid.t_lps_from_scap,
                t_scap_from_lps=bad_inv,
                sin_landmark_angle=valid.sin_landmark_angle,
            )

    def test_evaluator_entrypoints_and_tolerance_validation(self):
        frame = ScapularFrame.from_landmarks(
            ScapularLandmarks(
                side=AnatomicalSide.right,
                glenoid_center_mm=(-100.0, 0.0, 0.0),
                glenoid_superior_mm=(-100.0, 0.0, 18.0),
                glenoid_inferior_mm=(-100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            )
        )
        vault = SyntheticGlenoidVault(28.0, 12.0, 16.0)
        peg = CylindricalHardwareSpec.from_endpoints("peg", HardwareKind.peg, (0.0, 0.0, 0.0), (-15.0, 0.0, 0.0), 3.0)

        # Invalid types rejected at evaluator entry points
        with self.assertRaises(GeometryValidationError):
            evaluate_hardware_clearance(peg, SE3Transform.identity(), vault, "not_a_frame")  # type: ignore[arg-type]
        with self.assertRaises(GeometryValidationError):
            evaluate_hardware_clearance(peg, SE3Transform.identity(), "not_a_vault", frame)  # type: ignore[arg-type]
        with self.assertRaises(GeometryValidationError):
            evaluate_hardware_clearance("not_a_spec", SE3Transform.identity(), vault, frame)  # type: ignore[arg-type]
        with self.assertRaises(GeometryValidationError):
            evaluate_hardware_clearance(peg, SE3Transform.identity(unit_verified=False), vault, frame)
        with self.assertRaises(GeometryValidationError):
            evaluate_hardware_clearance(peg, SE3Transform.identity(), vault, frame, "bad_cfg")  # type: ignore[arg-type]
        with self.assertRaises(GeometryValidationError):
            compute_glenoid_orientation("not_a_frame", (1.0, 0.0, 0.0))  # type: ignore[arg-type]

        # Boolean anterior_sign rejected (since True == 1.0 in Python!)
        with self.assertRaises(GeometryValidationError):
            vault.cross_section_at_depth(5.0, True)  # type: ignore[arg-type]
        with self.assertRaises(GeometryValidationError):
            vault.radial_clearance_mm((-5.0, 0.0, 0.0), True)  # type: ignore[arg-type]

        # Boolean / non-positive / non-finite tolerances rejected consistently
        with self.assertRaises(SE3ValidationError):
            validate_so3(identity_so3(), tol=True)  # type: ignore[arg-type]
        with self.assertRaises(SE3ValidationError):
            validate_so3(identity_so3(), tol=0.0)
        with self.assertRaises(SE3ValidationError):
            validate_so3(identity_so3(), tol=float("nan"))
        with self.assertRaises(SE3ValidationError):
            validate_covariance_matrix(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), 3, sym_tol=True)  # type: ignore[arg-type]
        with self.assertRaises(GeometryValidationError):
            frame.verify_inverse_consistency(tol=True)  # type: ignore[arg-type]
        with self.assertRaises(GeometryValidationError):
            frame.verify_inverse_consistency(tol=0.0)

    def test_left_right_anatomical_lps_coordinate_assumptions(self):
        # LPS: +X = Left, +Y = Posterior, +Z = Superior; Anterior = -Y_LPS
        right = ScapularFrame.from_landmarks(
            ScapularLandmarks(
                side=AnatomicalSide.right,
                glenoid_center_mm=(-100.0, 0.0, 0.0),
                glenoid_superior_mm=(-100.0, 0.0, 18.0),
                glenoid_inferior_mm=(-100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            )
        )
        left = ScapularFrame.from_landmarks(
            ScapularLandmarks(
                side=AnatomicalSide.left,
                glenoid_center_mm=(100.0, 0.0, 0.0),
                glenoid_superior_mm=(100.0, 0.0, 18.0),
                glenoid_inferior_mm=(100.0, 0.0, -18.0),
                trigonum_scapulae_mm=(0.0, 0.0, 0.0),
            )
        )
        # Right lateral is -X_LPS; Left lateral is +X_LPS
        self.assertEqual(right.lateral_axis_lps, (-1.0, 0.0, 0.0))
        self.assertEqual(left.lateral_axis_lps, (1.0, 0.0, 0.0))
        # Both sides point anatomical anterior along -Y_LPS while keeping det(R)=+1
        self.assertEqual(right.anterior_sign, 1.0)
        self.assertEqual(left.anterior_sign, -1.0)
        self.assertEqual(right.anterior_axis_lps, (0.0, -1.0, 0.0))
        self.assertEqual(left.anterior_axis_lps, (0.0, -1.0, 0.0))
        self.assertEqual(right.frame_y_axis_lps, (0.0, -1.0, 0.0))
        self.assertEqual(left.frame_y_axis_lps, (0.0, 1.0, 0.0))

        # Positive anterior vault center offset (+3.0 mm) maps to Anterior (-Y_LPS) on both sides
        ant_vault = SyntheticGlenoidVault(28.0, 12.0, 16.0, center_anterior_mm=3.0)
        cy_r, _, _, _ = ant_vault.cross_section_at_depth(0.0, right.anterior_sign)
        cy_l, _, _, _ = ant_vault.cross_section_at_depth(0.0, left.anterior_sign)
        center_r_lps = right.point_to_lps((0.0, cy_r, 0.0))
        center_l_lps = left.point_to_lps((0.0, cy_l, 0.0))
        self.assertAlmostEqual(center_r_lps[1], -3.0, delta=1e-12)
        self.assertAlmostEqual(center_l_lps[1], -3.0, delta=1e-12)


if __name__ == "__main__":
    unittest.main()
