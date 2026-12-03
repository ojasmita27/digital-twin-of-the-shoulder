import math
import unittest

from research.clinical_morphometry import (
    AnatomicalLandmarkSet,
    ExpertWalchAnnotation,
    GlenoidErosionFeatures,
    MeasurementStatus,
    MorphometryValidationError,
    ShoulderMorphometryBridge,
    bridge_implant_candidate_frame,
    load_mesh_bytes_as_lps_mm,
)
from research.round9_ate_ablation.se3 import SE3Transform


def _build_full_synthetic_case():
    # Right scapula landmarks: glenoid center = (0, 0, 0), lateral = (-1, 0, 0) in LPS
    # Inclination = +6 deg superior, Version = -9 deg retroversion
    v_rad = math.radians(-9.0)
    i_rad = math.radians(6.0)
    lm = AnatomicalLandmarkSet(
        side="right",
        glenoid_center_mm=(0.0, 0.0, 0.0),
        glenoid_superior_mm=(15.0 * math.sin(i_rad), 0.0, 15.0 * math.cos(i_rad)),
        glenoid_inferior_mm=(-15.0 * math.sin(i_rad), 0.0, -15.0 * math.cos(i_rad)),
        trigonum_scapulae_mm=(95.0, 0.0, 0.0),
        glenoid_anterior_mm=(10.0 * math.sin(v_rad), -10.0 * math.cos(v_rad), 0.0),
        glenoid_posterior_mm=(-10.0 * math.sin(v_rad), 10.0 * math.cos(v_rad), 0.0),
        supraspinatus_fossa_medial_mm=(70.0, 4.0, 12.0),
        supraspinatus_fossa_lateral_mm=(10.0, 4.0, 12.0),
        humeral_head_center_mm=(-24.0, 4.0, 1.5),
    )
    frame, _, _ = lm.build_scapular_frame()
    assert frame is not None

    nx = 1.0
    ny = frame.anterior_sign * math.tan(v_rad)
    nz = math.tan(i_rad)
    nn = math.sqrt(nx * nx + ny * ny + nz * nz)
    n_scap = (nx / nn, ny / nn, nz / nn)
    ref = (0.0, 1.0, 0.0)
    u = (
        n_scap[1] * ref[2] - n_scap[2] * ref[1],
        n_scap[2] * ref[0] - n_scap[0] * ref[2],
        n_scap[0] * ref[1] - n_scap[1] * ref[0],
    )
    nu = math.sqrt(sum(c * c for c in u))
    u = tuple(c / nu for c in u)
    v = (
        n_scap[1] * u[2] - n_scap[2] * u[1],
        n_scap[2] * u[0] - n_scap[0] * u[2],
        n_scap[0] * u[1] - n_scap[1] * u[0],
    )
    glenoid_pts = [
        frame.point_to_lps((iu * u[0] + iv * v[0], iu * u[1] + iv * v[1], iu * u[2] + iv * v[2]))
        for iu in (-8.0, -4.0, 0.0, 4.0, 8.0)
        for iv in (-10.0, -5.0, 0.0, 5.0, 10.0)
    ]

    hc = (-24.0, 4.0, 1.5)
    hr = 24.0
    hum_pts = [
        (
            hc[0] + hr * math.sin(th) * math.cos(ph),
            hc[1] + hr * math.sin(th) * math.sin(ph),
            hc[2] + hr * math.cos(th),
        )
        for th in (math.radians(20), math.radians(50), math.radians(80), math.radians(120), math.radians(150))
        for ph in [2.0 * math.pi * k / 8.0 for k in range(8)]
    ]

    # Candidate implant pose placed at (-3, 1, 2) mm rotated by XYZ=(5, -8, 12) deg in LPS
    implant_se3 = SE3Transform.from_euler_xyz_deg((-3.0, 1.0, 2.0), (5.0, -8.0, 12.0))
    return lm, glenoid_pts, hum_pts, implant_se3


class TestClassificationsAndGeometryBridge(unittest.TestCase):
    def test_rigid_se3_transform_invariance_end_to_end(self) -> None:
        lm, glenoid_pts, hum_pts, implant_se3 = _build_full_synthetic_case()

        base_report = ShoulderMorphometryBridge.evaluate(
            landmarks=lm,
            glenoid_surface_points=glenoid_pts,
            humeral_head_points=hum_pts,
            implant_transform=implant_se3,
            implant_axis_local=(1.0, 0.0, 0.0),
            implant_axis_direction_sense="inward",
        )

        repeat_report = ShoulderMorphometryBridge.evaluate(
            landmarks=lm,
            glenoid_surface_points=glenoid_pts,
            humeral_head_points=hum_pts,
            implant_transform=implant_se3,
            implant_axis_local=(1.0, 0.0, 0.0),
            implant_axis_direction_sense="inward",
        )
        self.assertEqual(base_report.to_dict(), repeat_report.to_dict())

        # Apply an arbitrary rigid SE(3) transformation (rotation + large CT scanner offset) to EVERYTHING
        rigid = SE3Transform.from_euler_xyz_deg((145.0, -280.0, 620.0), (27.5, -42.0, 118.0))
        lm_rot = AnatomicalLandmarkSet(
            side=lm.side,
            glenoid_center_mm=rigid.transform_point(lm.glenoid_center_mm),
            glenoid_superior_mm=rigid.transform_point(lm.glenoid_superior_mm),
            glenoid_inferior_mm=rigid.transform_point(lm.glenoid_inferior_mm),
            trigonum_scapulae_mm=rigid.transform_point(lm.trigonum_scapulae_mm),
            glenoid_anterior_mm=rigid.transform_point(lm.glenoid_anterior_mm),
            glenoid_posterior_mm=rigid.transform_point(lm.glenoid_posterior_mm),
            supraspinatus_fossa_medial_mm=rigid.transform_point(lm.supraspinatus_fossa_medial_mm),
            supraspinatus_fossa_lateral_mm=rigid.transform_point(lm.supraspinatus_fossa_lateral_mm),
            humeral_head_center_mm=rigid.transform_point(lm.humeral_head_center_mm),
        )
        glenoid_rot = [rigid.transform_point(p) for p in glenoid_pts]
        hum_rot = [rigid.transform_point(p) for p in hum_pts]
        implant_rot = rigid.compose(implant_se3)

        rot_report = ShoulderMorphometryBridge.evaluate(
            landmarks=lm_rot,
            glenoid_surface_points=glenoid_rot,
            humeral_head_points=hum_rot,
            implant_transform=implant_rot,
            implant_axis_local=(1.0, 0.0, 0.0),
            implant_axis_direction_sense="inward",
        )

        self.assertAlmostEqual(
            base_report.glenoid.plane_version_deg.value,
            rot_report.glenoid.plane_version_deg.value,
            places=8,
        )
        self.assertAlmostEqual(
            base_report.glenoid.plane_inclination_deg.value,
            rot_report.glenoid.plane_inclination_deg.value,
            places=8,
        )
        self.assertAlmostEqual(
            base_report.glenoid.friedman_version_deg.value,
            rot_report.glenoid.friedman_version_deg.value,
            places=8,
        )
        self.assertAlmostEqual(
            base_report.glenoid.maurer_beta_deg.value,
            rot_report.glenoid.maurer_beta_deg.value,
            places=8,
        )
        self.assertAlmostEqual(base_report.humeral_head.radius_mm, rot_report.humeral_head.radius_mm, places=8)
        self.assertAlmostEqual(
            base_report.humeral_subluxation.friedman_posterior_subluxation_pct,
            rot_report.humeral_subluxation.friedman_posterior_subluxation_pct,
            places=8,
        )
        self.assertAlmostEqual(
            base_report.implant_bridge.medial_seating_depth_mm,
            rot_report.implant_bridge.medial_seating_depth_mm,
            places=8,
        )
        self.assertAlmostEqual(
            base_report.implant_bridge.candidate_version_deg,
            rot_report.implant_bridge.candidate_version_deg,
            places=8,
        )
        self.assertAlmostEqual(
            base_report.implant_bridge.angular_deviation_from_glenoid_normal_deg,
            rot_report.implant_bridge.angular_deviation_from_glenoid_normal_deg,
            places=8,
        )

    def test_bridge_inward_vs_outward_axis_and_coordinate_mismatch_gates(self) -> None:
        lm, glenoid_pts, _, _ = _build_full_synthetic_case()
        frame, _, _ = lm.build_scapular_frame()
        report = ShoulderMorphometryBridge.evaluate(landmarks=lm, glenoid_surface_points=glenoid_pts)

        # Place implant centered at glenoid, aligned with ScapularFrame (t_lps_from_implant == frame.t_lps_from_scap)
        # In implant local coordinates: +X_local points laterally, -X_local points medially (peg depth axis).
        br_out = bridge_implant_candidate_frame(
            frame.t_lps_from_scap,
            scapular_frame=frame,
            glenoid=report.glenoid,
            implant_axis_local=(1.0, 0.0, 0.0),
            axis_direction_sense="outward",
        )
        self.assertEqual(br_out.status, MeasurementStatus.COMPUTED)
        self.assertAlmostEqual(br_out.candidate_version_deg, 0.0, places=9)
        self.assertAlmostEqual(br_out.candidate_inclination_deg, 0.0, places=9)
        self.assertAlmostEqual(br_out.angular_deviation_from_friedman_axis_deg, 0.0, places=9)

        # Inward central peg axis (-1, 0, 0) with axis_direction_sense='inward' -> 0 deg deviation, NOT 180 deg!
        br_in = bridge_implant_candidate_frame(
            frame.t_lps_from_scap,
            scapular_frame=frame,
            glenoid=report.glenoid,
            implant_axis_local=(-1.0, 0.0, 0.0),
            axis_direction_sense="inward",
        )
        self.assertEqual(br_in.status, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertAlmostEqual(br_in.candidate_version_deg, 0.0, places=9)
        self.assertAlmostEqual(br_in.candidate_inclination_deg, 0.0, places=9)
        self.assertAlmostEqual(br_in.angular_deviation_from_friedman_axis_deg, 0.0, places=9)

        # Passing inward (-1, 0, 0) while claiming 'outward' fails closed cleanly (NOT_COMPUTABLE) instead of wrapping 180 deg
        br_wrong_sense = bridge_implant_candidate_frame(
            frame.t_lps_from_scap,
            scapular_frame=frame,
            glenoid=report.glenoid,
            implant_axis_local=(-1.0, 0.0, 0.0),
            axis_direction_sense="outward",
        )
        self.assertEqual(br_wrong_sense.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertIsNone(br_wrong_sense.candidate_version_deg)

        # Contradictory SE3Transform with transform_coordinate_system='RAS' raises MorphometryValidationError
        with self.assertRaises(MorphometryValidationError):
            bridge_implant_candidate_frame(
                frame.t_lps_from_scap,
                scapular_frame=frame,
                glenoid=report.glenoid,
                implant_axis_local=(1.0, 0.0, 0.0),
                transform_coordinate_system="RAS",
            )

    def test_walch_never_auto_inferred_and_separates_expert_annotation(self) -> None:
        lm, glenoid_pts, hum_pts, _ = _build_full_synthetic_case()
        expert = ExpertWalchAnnotation(
            walch_label="B2",
            reviewer_id="dr_orthopaedics_01",
            reviewed_at_iso="2026-12-03T00:00:00Z",
            notes="Verified on multi-planar axial CT slices",
        )
        report = ShoulderMorphometryBridge.evaluate(
            landmarks=lm,
            glenoid_surface_points=glenoid_pts,
            humeral_head_points=hum_pts,
            erosion_features=GlenoidErosionFeatures(biconcave_neoglenoid_present=None),
            expert_walch=expert,
        )
        self.assertEqual(report.walch.algorithmic_status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertIsNone(report.walch.algorithmic_label)
        self.assertIn("paleoglenoid_neoglenoid_biconcavity_flag", report.walch.missing_requirements)
        self.assertEqual(report.walch.expert_confirmed.walch_label, "B2")

        with self.assertRaises(MorphometryValidationError):
            GlenoidErosionFeatures(biconcave_neoglenoid_present="yes")  # type: ignore[arg-type]
        with self.assertRaises(MorphometryValidationError):
            GlenoidErosionFeatures(central_erosion_depth_mm=-2.0)

    def test_bridge_omitting_implant_axis_does_not_guess_orientation(self) -> None:
        lm, glenoid_pts, hum_pts, implant_se3 = _build_full_synthetic_case()
        report = ShoulderMorphometryBridge.evaluate(
            landmarks=lm,
            glenoid_surface_points=glenoid_pts,
            humeral_head_points=hum_pts,
            implant_transform=implant_se3,
            implant_axis_local=None,
        )
        self.assertIsNotNone(report.implant_bridge)
        self.assertEqual(report.implant_bridge.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertIsNone(report.implant_bridge.candidate_version_deg)
        self.assertIn("implant_axis_local", report.implant_bridge.missing_inputs)

    def test_ate_handoff_transform_direction_ras_conversion_and_validation(self) -> None:
        lm, glenoid_pts, _, implant_se3 = _build_full_synthetic_case()
        report = ShoulderMorphometryBridge.evaluate(landmarks=lm, glenoid_surface_points=glenoid_pts)

        # 1. Exact SE(3) composition check & roundtrip in DICOM_LPS mm
        handoff = ShoulderMorphometryBridge.to_ate_handoff(
            lm,
            glenoid_outward_normal_lps=report.glenoid.plane.outward_normal_lps,
            humeral_head_center_lps_mm=lm.humeral_head_center_mm,
            implant_transform=implant_se3,
        )
        self.assertAlmostEqual(handoff.glenoid_orientation.version_deg, -9.0, places=8)
        self.assertAlmostEqual(handoff.glenoid_orientation.inclination_deg, 6.0, places=8)

        # Verify handoff.t_scap_from_implant maps implant_local -> scap_local identically to LPS -> scapular_frame
        probe_local = (4.5, -7.25, 11.0)
        via_handoff = handoff.t_scap_from_implant.transform_point(probe_local)
        via_lps_then_scap = handoff.scapular_frame.point_to_scap(implant_se3.transform_point(probe_local))
        for a, b in zip(via_handoff, via_lps_then_scap):
            self.assertAlmostEqual(a, b, places=10)

        # Humeral head center roundtrip back to LPS matches exact landmark
        hum_roundtrip_lps = handoff.scapular_frame.point_to_lps(handoff.humeral_head_center_scap_mm)
        for a, b in zip(hum_roundtrip_lps, lm.humeral_head_center_mm):
            self.assertAlmostEqual(a, b, places=10)

        # 2. RAS cm inputs convert identically to LPS mm handoff
        n_lps = report.glenoid.plane.outward_normal_lps
        n_ras = (-n_lps[0], -n_lps[1], n_lps[2])
        hc = lm.humeral_head_center_mm
        hc_ras_cm = (-hc[0] / 10.0, -hc[1] / 10.0, hc[2] / 10.0)
        handoff_ras = ShoulderMorphometryBridge.to_ate_handoff(
            lm,
            glenoid_outward_normal_lps=n_ras,
            humeral_head_center_lps_mm=hc_ras_cm,
            input_coordinate_system="RAS",
            coordinate_unit="cm",
            unit_verified=True,
        )
        self.assertAlmostEqual(handoff_ras.glenoid_orientation.version_deg, -9.0, places=8)
        self.assertAlmostEqual(handoff_ras.glenoid_orientation.inclination_deg, 6.0, places=8)
        for a, b in zip(handoff_ras.humeral_head_center_scap_mm, handoff.humeral_head_center_scap_mm):
            self.assertAlmostEqual(a, b, places=10)
        self.assertIsNone(handoff_ras.t_scap_from_implant)

        # 3. Fail-closed validation checks
        with self.assertRaises(MorphometryValidationError):
            ShoulderMorphometryBridge.to_ate_handoff(lm, unit_verified=False)
        with self.assertRaises(MorphometryValidationError):
            ShoulderMorphometryBridge.to_ate_handoff(
                lm,
                implant_transform=implant_se3,
                transform_coordinate_system="RAS",
            )
        with self.assertRaises(MorphometryValidationError):
            ShoulderMorphometryBridge.to_ate_handoff(
                lm,
                humeral_head_center_lps_mm=(True, 0.0, 0.0),
            )
        with self.assertRaises(MorphometryValidationError):
            # Medial-pointing normal rejected cleanly via MorphometryValidationError
            ShoulderMorphometryBridge.to_ate_handoff(
                lm,
                glenoid_outward_normal_lps=(1.0, 0.0, 0.0),  # +X LPS is medial on right scapula
            )

    def test_mesh_loader_reuses_backend_mesh_quality(self) -> None:
        ascii_stl = (
            "solid glenoid\n"
            "  facet normal 1 0 0\n"
            "    outer loop\n"
            "      vertex 0 -1 -1\n"
            "      vertex 0 1 -1\n"
            "      vertex 0 1 1\n"
            "    endloop\n"
            "  endfacet\n"
            "endsolid glenoid\n"
        ).encode("utf-8")
        mesh = load_mesh_bytes_as_lps_mm(ascii_stl, "stl", coordinate_system="RAS", coordinate_unit="cm")
        self.assertEqual(len(mesh.vertices_lps_mm), 3)
        self.assertEqual(mesh.vertices_lps_mm[0], (0.0, 10.0, -10.0))


if __name__ == "__main__":
    unittest.main()
