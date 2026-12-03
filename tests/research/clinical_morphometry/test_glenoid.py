import math
import unittest

from research.clinical_morphometry import (
    AnatomicalLandmarkSet,
    GeometricQuality,
    MeasurementStatus,
    MorphometryValidationError,
    analyze_glenoid_morphometry,
    compute_friedman_version,
    compute_maurer_beta_angle,
    fit_glenoid_plane,
)


def _right_scapula_landmarks(
    *,
    include_ap_rim: bool = True,
    ap_version_deg: float = 0.0,
    include_fossa: bool = True,
    glenoid_sup_tilt_deg: float = 0.0,
    fossa_tilt_deg: float = 0.0,
    concavity_recess_mm: float = 0.0,
) -> AnatomicalLandmarkSet:
    """
    Construct explicit right-scapula landmarks in DICOM_LPS mm:
    +X_scap = lateral = (-1, 0, 0) LPS
    +Z_scap = superior = (0, 0, +1) LPS
    +Y_scap = anterior = (0, -1, 0) LPS
    """
    gc = (concavity_recess_mm, 0.0, 0.0)
    ts = (90.0, 0.0, 0.0)
    sin_t = math.sin(math.radians(glenoid_sup_tilt_deg))
    cos_t = math.cos(math.radians(glenoid_sup_tilt_deg))
    gs = (15.0 * sin_t, 0.0, 15.0 * cos_t)
    gi = (-15.0 * sin_t, 0.0, -15.0 * cos_t)

    ga = None
    gp = None
    if include_ap_rim:
        rad = math.radians(ap_version_deg)
        ga = (10.0 * math.sin(rad), -10.0 * math.cos(rad), 0.0)
        gp = (-10.0 * math.sin(rad), 10.0 * math.cos(rad), 0.0)

    fm = None
    fl = None
    if include_fossa:
        ft_rad = math.radians(fossa_tilt_deg)
        fl = (10.0, 5.0, 12.0)
        fm = (10.0 + 60.0 * math.cos(ft_rad), 5.0, 12.0 + 60.0 * math.sin(ft_rad))

    return AnatomicalLandmarkSet(
        side="right",
        glenoid_center_mm=gc,
        glenoid_superior_mm=gs,
        glenoid_inferior_mm=gi,
        trigonum_scapulae_mm=ts,
        glenoid_anterior_mm=ga,
        glenoid_posterior_mm=gp,
        supraspinatus_fossa_medial_mm=fm,
        supraspinatus_fossa_lateral_mm=fl,
    )


def _planar_glenoid_grid(version_deg: float, inclination_deg: float, frame) -> list[tuple[float, float, float]]:
    vr = math.radians(version_deg)
    ir = math.radians(inclination_deg)
    nx = 1.0
    ny = frame.anterior_sign * math.tan(vr)
    nz = math.tan(ir)
    norm_n = math.sqrt(nx * nx + ny * ny + nz * nz)
    n_scap = (nx / norm_n, ny / norm_n, nz / norm_n)

    ref = (0.0, 1.0, 0.0) if abs(n_scap[1]) < 0.8 else (0.0, 0.0, 1.0)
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
    pts_lps = []
    for iu in (-10.0, -5.0, 0.0, 5.0, 10.0):
        for iv in (-12.0, -6.0, 0.0, 6.0, 12.0):
            p_scap = (
                iu * u[0] + iv * v[0],
                iu * u[1] + iv * v[1],
                iu * u[2] + iv * v[2],
            )
            pts_lps.append(frame.point_to_lps(p_scap))
    return pts_lps


class TestGlenoidMorphometry(unittest.TestCase):
    def test_known_plane_normal_version_and_inclination_recovery_pos_and_neg(self) -> None:
        lm = _right_scapula_landmarks()
        frame, missing, err = lm.build_scapular_frame()
        self.assertIsNotNone(frame)
        self.assertEqual(missing, ())
        self.assertIsNone(err)

        for v_deg, i_deg in ((-11.5, 7.25), (8.75, -9.5)):
            pts = _planar_glenoid_grid(version_deg=v_deg, inclination_deg=i_deg, frame=frame)
            res = analyze_glenoid_morphometry(lm, frame, glenoid_surface_points_lps_mm=pts)
            self.assertEqual(res.plane.status, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS)
            self.assertEqual(res.plane.quality, GeometricQuality.GOOD)
            self.assertAlmostEqual(res.plane.rms_residual_mm, 0.0, places=10)
            self.assertAlmostEqual(res.plane_version_deg.value, v_deg, places=8)
            self.assertAlmostEqual(res.plane_inclination_deg.value, i_deg, places=8)

    def test_area_weighted_triangle_mesh_centroid_and_zero_signed_residual_bias(self) -> None:
        lm = _right_scapula_landmarks()
        frame, _, _ = lm.build_scapular_frame()

        # Non-planar skewed concave quad subdivided asymmetrically toward corner (+10, +10):
        # Verify area-weighted centroid and area-weighted signed_residual_bias_mm == 0.0!
        quad_pts_scap = [
            (0.0, -10.0, -10.0),
            (0.0, 10.0, -10.0),
            (0.0, 10.0, 10.0),
            (0.0, -10.0, 10.0),
            (1.2, 8.0, 8.0),
        ]
        faces = [
            (0, 1, 4),
            (1, 2, 4),
            (2, 3, 4),
            (3, 0, 4),
        ]
        pts_lps = [frame.point_to_lps(p) for p in quad_pts_scap]
        plane = fit_glenoid_plane(pts_lps, faces=faces, scapular_frame=frame)
        self.assertTrue(plane.area_weighted)
        self.assertEqual(plane.quality, GeometricQuality.FAIR)
        self.assertEqual(plane.status, MeasurementStatus.COMPUTED)
        # Signed residual bias over continuous area-weighted triangle surface MUST vanish identically
        self.assertAlmostEqual(plane.signed_residual_bias_mm, 0.0, places=12)

        # Flat square with skewed interior vertex recovers exact centroid (0, 0, 0)
        flat_pts_scap = [
            (0.0, -10.0, -10.0),
            (0.0, 10.0, -10.0),
            (0.0, 10.0, 10.0),
            (0.0, -10.0, 10.0),
            (0.0, 9.0, 9.0),
        ]
        flat_plane = fit_glenoid_plane([frame.point_to_lps(p) for p in flat_pts_scap], faces=faces, scapular_frame=frame)
        for coord in flat_plane.centroid_lps_mm:
            self.assertAlmostEqual(coord, 0.0, places=9)

        # Zero-area degenerate triangles rejected cleanly
        collinear_pts = [(0.0, 0.0, 0.0), (0.0, 5.0, 0.0), (0.0, 10.0, 0.0)]
        deg_plane = fit_glenoid_plane(collinear_pts, faces=[(0, 1, 2)], scapular_frame=frame)
        self.assertEqual(deg_plane.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertEqual(deg_plane.quality, GeometricQuality.DEGENERATE)

    def test_discrete_rim_fallback_excludes_recessed_glenoid_center(self) -> None:
        # Rim sits in x=0 plane while glenoid_center is recessed 3.5 mm medially (+X_lps for right arm)
        lm = _right_scapula_landmarks(concavity_recess_mm=3.5)
        frame, _, _ = lm.build_scapular_frame()
        res = analyze_glenoid_morphometry(lm, frame)
        self.assertEqual(res.plane.status, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertEqual(res.plane.point_count, 4)  # 4 rim poles only, never 5
        self.assertAlmostEqual(res.plane.centroid_lps_mm[0], 0.0, places=10)
        self.assertAlmostEqual(res.plane.landmark_centroid_discrepancy_mm, 3.5, places=10)

    def test_friedman_version_left_right_symmetry_and_boundary_gates(self) -> None:
        lm_r = _right_scapula_landmarks(ap_version_deg=-8.4)
        frame_r, _, _ = lm_r.build_scapular_frame()
        fv_r = compute_friedman_version(lm_r, frame_r)
        self.assertEqual(fv_r.status, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertAlmostEqual(fv_r.value, -8.4, places=8)

        # Anteversion +11.2 deg
        lm_ante = _right_scapula_landmarks(ap_version_deg=11.2)
        f_ante, _, _ = lm_ante.build_scapular_frame()
        fv_ante = compute_friedman_version(lm_ante, f_ante)
        self.assertAlmostEqual(fv_ante.value, 11.2, places=8)

        def _mirror_x(pt):
            return (-pt[0], pt[1], pt[2]) if pt is not None else None

        lm_l = AnatomicalLandmarkSet(
            side="left",
            glenoid_center_mm=_mirror_x(lm_r.glenoid_center_mm),
            glenoid_superior_mm=_mirror_x(lm_r.glenoid_superior_mm),
            glenoid_inferior_mm=_mirror_x(lm_r.glenoid_inferior_mm),
            trigonum_scapulae_mm=_mirror_x(lm_r.trigonum_scapulae_mm),
            glenoid_anterior_mm=_mirror_x(lm_r.glenoid_anterior_mm),
            glenoid_posterior_mm=_mirror_x(lm_r.glenoid_posterior_mm),
        )
        frame_l, _, _ = lm_l.build_scapular_frame()
        fv_l = compute_friedman_version(lm_l, frame_l)
        self.assertEqual(fv_l.status, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertAlmostEqual(fv_l.value, -8.4, places=8)

        # Missing AP rim -> NOT_COMPUTABLE
        lm_no_rim = _right_scapula_landmarks(include_ap_rim=False)
        frame_nr, _, _ = lm_no_rim.build_scapular_frame()
        fv_missing = compute_friedman_version(lm_no_rim, frame_nr)
        self.assertEqual(fv_missing.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertIn("glenoid_anterior_mm", fv_missing.missing_inputs)

        # Inverted AP landmarks (c_ant <= 0) -> NOT_COMPUTABLE
        lm_flipped = AnatomicalLandmarkSet(
            side="right",
            glenoid_center_mm=lm_r.glenoid_center_mm,
            glenoid_superior_mm=lm_r.glenoid_superior_mm,
            glenoid_inferior_mm=lm_r.glenoid_inferior_mm,
            trigonum_scapulae_mm=lm_r.trigonum_scapulae_mm,
            glenoid_anterior_mm=lm_r.glenoid_posterior_mm,
            glenoid_posterior_mm=lm_r.glenoid_anterior_mm,
        )
        self.assertEqual(compute_friedman_version(lm_flipped, frame_r).status, MeasurementStatus.NOT_COMPUTABLE)

        # Tiny sub-threshold axial AP span -> NOT_COMPUTABLE
        lm_tiny = AnatomicalLandmarkSet(
            side="right",
            glenoid_center_mm=lm_r.glenoid_center_mm,
            glenoid_superior_mm=lm_r.glenoid_superior_mm,
            glenoid_inferior_mm=lm_r.glenoid_inferior_mm,
            trigonum_scapulae_mm=lm_r.trigonum_scapulae_mm,
            glenoid_anterior_mm=(0.0, -0.5, 0.0),
            glenoid_posterior_mm=(0.0, 0.5, 0.0),
        )
        self.assertEqual(compute_friedman_version(lm_tiny, frame_r).status, MeasurementStatus.NOT_COMPUTABLE)
        with self.assertRaises(MorphometryValidationError):
            compute_friedman_version(lm_r, frame_r, min_ap_span_mm=-1.0)

    def test_maurer_beta_angle_experimental_status_independent_trig_and_gates(self) -> None:
        # Neutral: fossa horizontal, glenoid vertical -> 90 deg
        lm_0 = _right_scapula_landmarks(glenoid_sup_tilt_deg=0.0)
        f_0, _, _ = lm_0.build_scapular_frame()
        beta_0 = compute_maurer_beta_angle(lm_0, f_0)
        self.assertEqual(beta_0.status, MeasurementStatus.EXPERIMENTAL)
        self.assertAlmostEqual(beta_0.value, 90.0, places=8)

        # Oblique: glenoid tilted superiorly +12 deg, fossa floor tilted +5 deg upward medially.
        # In (X_scap, Z_scap):
        #   u = (-cos 5, sin 5)
        #   v = (-sin 12, cos 12)
        # Independent dot product: (-cos 5)(-sin 12) + (sin 5)(cos 12) = sin(12 + 5) = sin(17) = cos(90 - 17) = cos(73 deg)
        lm_oblique = _right_scapula_landmarks(glenoid_sup_tilt_deg=12.0, fossa_tilt_deg=5.0)
        f_ob, _, _ = lm_oblique.build_scapular_frame()
        beta_ob = compute_maurer_beta_angle(lm_oblique, f_ob)
        self.assertEqual(beta_ob.status, MeasurementStatus.EXPERIMENTAL)
        self.assertAlmostEqual(beta_ob.value, 73.0, places=8)

        # Inferior glenoid tilt -8 deg -> beta = 90 + 8 = 98 deg
        lm_inf = _right_scapula_landmarks(glenoid_sup_tilt_deg=-8.0)
        f_inf, _, _ = lm_inf.build_scapular_frame()
        beta_inf = compute_maurer_beta_angle(lm_inf, f_inf)
        self.assertAlmostEqual(beta_inf.value, 98.0, places=8)

        # Out-of-coronal-plane fossa landmarks (> 60 deg out of coronal plane) -> NOT_COMPUTABLE
        lm_oop = AnatomicalLandmarkSet(
            side="right",
            glenoid_center_mm=lm_0.glenoid_center_mm,
            glenoid_superior_mm=lm_0.glenoid_superior_mm,
            glenoid_inferior_mm=lm_0.glenoid_inferior_mm,
            trigonum_scapulae_mm=lm_0.trigonum_scapulae_mm,
            supraspinatus_fossa_medial_mm=(15.0, 50.0, 12.0),
            supraspinatus_fossa_lateral_mm=(10.0, 0.0, 12.0),
        )
        self.assertEqual(compute_maurer_beta_angle(lm_oop, f_0).status, MeasurementStatus.NOT_COMPUTABLE)

        lm_no_fossa = _right_scapula_landmarks(include_fossa=False)
        f_nf, _, _ = lm_no_fossa.build_scapular_frame()
        beta_missing = compute_maurer_beta_angle(lm_no_fossa, f_nf)
        self.assertEqual(beta_missing.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertIn("supraspinatus_fossa_medial_mm", beta_missing.missing_inputs)

    def test_degeneracy_near_parallel_and_unoriented_normal_gates(self) -> None:
        lm = _right_scapula_landmarks()
        frame, _, _ = lm.build_scapular_frame()

        res_2 = fit_glenoid_plane([(0.0, 0.0, 0.0), (0.0, 5.0, 0.0)], scapular_frame=frame)
        self.assertEqual(res_2.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertEqual(res_2.quality, GeometricQuality.DEGENERATE)

        collinear = [(0.0, float(i), 0.0) for i in range(-10, 11, 2)]
        res_col = fit_glenoid_plane(collinear, scapular_frame=frame)
        self.assertEqual(res_col.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertEqual(res_col.quality, GeometricQuality.DEGENERATE)

        cube = [(float(x), float(y), float(z)) for x in (-10, 10) for y in (-10, 10) for z in (-10, 10)]
        res_cube = fit_glenoid_plane(cube, scapular_frame=frame)
        self.assertEqual(res_cube.status, MeasurementStatus.NOT_COMPUTABLE)

        # Plane whose normal is orthogonal to Friedman lateral axis (e.g. horizontal z=0 plane) -> NOT_COMPUTABLE
        horiz_plane = [(float(x), float(y), 0.0) for x in (-10, 0, 10) for y in (-10, 0, 10)]
        res_ortho = fit_glenoid_plane(horiz_plane, scapular_frame=frame)
        self.assertEqual(res_ortho.status, MeasurementStatus.NOT_COMPUTABLE)

        # Valid planar points WITHOUT ScapularFrame and WITHOUT outward_reference_point -> NOT_COMPUTABLE
        pts = _planar_glenoid_grid(0.0, 0.0, frame)
        res_no_sign = fit_glenoid_plane(pts)
        self.assertEqual(res_no_sign.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertIsNone(res_no_sign.outward_normal_lps)


if __name__ == "__main__":
    unittest.main()
