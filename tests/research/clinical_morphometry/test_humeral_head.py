import math
import random
import unittest

from research.clinical_morphometry import (
    GeometricQuality,
    MeasurementStatus,
    MorphometryValidationError,
    compute_humeral_head_subluxation,
    extract_humeral_articular_roi,
    fit_humeral_head_sphere,
)
from research.round9_ate_ablation import AnatomicalSide, ScapularFrame, ScapularLandmarks


def _sample_sphere_cap(
    center: tuple[float, float, float],
    radius: float,
    *,
    max_polar_deg: float = 180.0,
    polar_angles_deg: tuple[float, ...] = (15.0, 35.0, 55.0, 75.0, 105.0, 135.0, 165.0),
    n_az: int = 8,
    radial_sigma_mm: float = 0.0,
    seed: int = 123,
) -> list[tuple[float, float, float]]:
    rng = random.Random(seed)
    pts = []
    thetas = [math.radians(a) for a in polar_angles_deg if a <= max_polar_deg]
    for theta in thetas:
        for k in range(n_az):
            phi = 2.0 * math.pi * k / float(n_az)
            rr = radius + (rng.gauss(0.0, radial_sigma_mm) if radial_sigma_mm > 0.0 else 0.0)
            pts.append(
                (
                    center[0] + rr * math.sin(theta) * math.cos(phi),
                    center[1] + rr * math.sin(theta) * math.sin(phi),
                    center[2] + rr * math.cos(theta),
                )
            )
    return pts


class TestHumeralHeadMorphometry(unittest.TestCase):
    def test_exact_sphere_and_shallow_noisy_caps_far_from_origin(self) -> None:
        true_center = (185.25, -242.5, 912.75)
        true_radius = 23.4
        full_pts = _sample_sphere_cap(true_center, true_radius, max_polar_deg=180.0)
        res = fit_humeral_head_sphere(full_pts)
        self.assertEqual(res.status, MeasurementStatus.COMPUTED)
        self.assertEqual(res.quality, GeometricQuality.GOOD)
        self.assertAlmostEqual(res.radius_mm, true_radius, places=8)
        self.assertAlmostEqual(res.diameter_mm, 2.0 * true_radius, places=8)
        self.assertAlmostEqual(res.rms_residual_mm, 0.0, places=9)
        for a, b in zip(res.center_lps_mm, true_center):
            self.assertAlmostEqual(a, b, places=8)

        # Shallow 30 deg cap exact recovery
        cap_30 = _sample_sphere_cap(
            true_center,
            true_radius,
            polar_angles_deg=(10.0, 20.0, 30.0),
            max_polar_deg=30.0,
            n_az=10,
        )
        res_30 = fit_humeral_head_sphere(cap_30)
        self.assertEqual(res_30.status, MeasurementStatus.COMPUTED)
        self.assertAlmostEqual(res_30.radius_mm, true_radius, places=7)
        for a, b in zip(res_30.center_lps_mm, true_center):
            self.assertAlmostEqual(a, b, places=7)

        # Noisy 50 deg partial cap (sigma = 0.25 mm) recovers within sub-millimetre tolerance
        noisy_cap = _sample_sphere_cap(
            true_center,
            true_radius,
            polar_angles_deg=(12.0, 25.0, 38.0, 50.0),
            max_polar_deg=50.0,
            n_az=12,
            radial_sigma_mm=0.25,
            seed=99,
        )
        res_noisy = fit_humeral_head_sphere(noisy_cap)
        self.assertIn(res_noisy.status, (MeasurementStatus.COMPUTED, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS))
        self.assertAlmostEqual(res_noisy.radius_mm, true_radius, delta=0.6)
        self.assertLess(math.dist(res_noisy.center_lps_mm, true_center), 0.7)

    def test_rejects_whole_humerus_even_without_radius_bounds_and_rejects_outliers_degenerate(self) -> None:
        head = _sample_sphere_cap((-24.0, 0.0, 0.0), 22.0, max_polar_deg=140.0)
        shaft = [
            (-24.0 + 10.0 * math.cos(phi), 10.0 * math.sin(phi), float(-z))
            for z in range(25, 175, 10)
            for phi in (0.0, math.pi / 2, math.pi, 3 * math.pi / 2)
        ]
        whole_humerus = head + shaft
        res_whole = fit_humeral_head_sphere(whole_humerus, enforce_anatomical_radius_bounds=True)
        self.assertEqual(res_whole.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertEqual(res_whole.quality, GeometricQuality.DEGENERATE)
        self.assertIsNone(res_whole.radius_mm)

        # Even with enforce_anatomical_radius_bounds=False, whole humerus shaft must NOT return a fake 50m sphere!
        res_whole_unbounded = fit_humeral_head_sphere(whole_humerus, enforce_anatomical_radius_bounds=False)
        self.assertEqual(res_whole_unbounded.status, MeasurementStatus.NOT_COMPUTABLE)

        # Severe non-articular spike outlier exceeding max/R > 0.30 rejected cleanly
        corrupted = list(head)
        corrupted[0] = (corrupted[0][0] + 15.0, corrupted[0][1], corrupted[0][2])
        res_outlier = fit_humeral_head_sphere(corrupted)
        self.assertEqual(res_outlier.status, MeasurementStatus.NOT_COMPUTABLE)

        # Coplanar, collinear, insufficient (< 6)
        planar = [(float(x), float(y), 5.0) for x in (-10, 0, 10) for y in (-10, 0, 10)]
        self.assertEqual(fit_humeral_head_sphere(planar).status, MeasurementStatus.NOT_COMPUTABLE)

        collinear = [(float(x), 0.0, 0.0) for x in range(10)]
        self.assertEqual(fit_humeral_head_sphere(collinear).status, MeasurementStatus.NOT_COMPUTABLE)

        self.assertEqual(fit_humeral_head_sphere(head[:5]).status, MeasurementStatus.NOT_COMPUTABLE)

    def test_heuristic_roi_extraction_thresholds_and_assumptions(self) -> None:
        head = _sample_sphere_cap((-25.0, 0.0, 0.0), 22.0, max_polar_deg=140.0)
        shaft = [
            (-25.0 + 9.0 * math.cos(phi), 9.0 * math.sin(phi), float(-z))
            for z in range(55, 185, 15)
            for phi in (0.0, math.pi / 2, math.pi, 3 * math.pi / 2)
        ]
        whole = head + shaft

        pts_empty, _, err = extract_humeral_articular_roi(whole)
        self.assertEqual(pts_empty, ())
        self.assertIsNotNone(err)

        with self.assertRaises(MorphometryValidationError):
            extract_humeral_articular_roi(whole, max_distance_from_glenoid_mm=-5.0)
        with self.assertRaises(MorphometryValidationError):
            extract_humeral_articular_roi(whole, humeral_head_center_hint_mm=(-25.0, 0.0, 0.0), max_radius_around_hint_mm=0.0)

        lm = ScapularLandmarks(
            side=AnatomicalSide.right,
            glenoid_center_mm=(0.0, 0.0, 0.0),
            glenoid_superior_mm=(0.0, 0.0, 15.0),
            glenoid_inferior_mm=(0.0, 0.0, -15.0),
            trigonum_scapulae_mm=(90.0, 0.0, 0.0),
        )
        frame = ScapularFrame.from_landmarks(lm)
        roi, assumptions, err = extract_humeral_articular_roi(
            whole,
            scapular_frame=frame,
            max_distance_from_glenoid_mm=48.0,
        )
        self.assertIsNone(err)
        self.assertGreaterEqual(len(roi), 12)
        fit = fit_humeral_head_sphere(roi, region_is_preisolated=False, extra_assumptions=assumptions)
        self.assertEqual(fit.status, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertAlmostEqual(fit.radius_mm, 22.0, places=5)

    def test_humeral_head_subluxation_centered_anterior_posterior_and_extreme(self) -> None:
        # Right scapula: +X_scap=(-1,0,0), +Y_scap=Anterior=(0,-1,0), +Z_scap=(0,0,1)
        lm_r = ScapularLandmarks(
            side=AnatomicalSide.right,
            glenoid_center_mm=(0.0, 0.0, 0.0),
            glenoid_superior_mm=(0.0, 0.0, 15.0),
            glenoid_inferior_mm=(0.0, 0.0, -15.0),
            trigonum_scapulae_mm=(90.0, 0.0, 0.0),
        )
        frame_r = ScapularFrame.from_landmarks(lm_r)

        # 1. Centered (d_ant = 0) -> exactly 50%
        fit_center = fit_humeral_head_sphere(_sample_sphere_cap((-25.0, 0.0, 0.0), 25.0))
        sub_center = compute_humeral_head_subluxation(fit_center, frame_r)
        self.assertEqual(sub_center.status, MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertAlmostEqual(sub_center.friedman_posterior_subluxation_pct, 50.0, places=8)
        self.assertFalse(sub_center.extreme_translation_flag)

        # 2. Posterior (+5 mm LPS = -5 mm anterior) -> diameter posterior = (25 - (-5)) / 50 = 60%
        fit_post = fit_humeral_head_sphere(_sample_sphere_cap((-25.0, 5.0, 2.0), 25.0))
        sub_post = compute_humeral_head_subluxation(fit_post, frame_r)
        self.assertAlmostEqual(sub_post.anterior_offset_mm, -5.0, places=7)
        self.assertAlmostEqual(sub_post.superior_offset_mm, 2.0, places=7)
        self.assertAlmostEqual(sub_post.friedman_posterior_subluxation_pct, 60.0, places=7)
        self.assertFalse(sub_post.extreme_translation_flag)

        # 3. Anterior (-7.5 mm LPS = +7.5 mm anterior) -> diameter posterior = (25 - 7.5) / 50 = 35%
        fit_ant = fit_humeral_head_sphere(_sample_sphere_cap((-25.0, -7.5, -1.0), 25.0))
        sub_ant = compute_humeral_head_subluxation(fit_ant, frame_r)
        self.assertAlmostEqual(sub_ant.anterior_offset_mm, 7.5, places=7)
        self.assertAlmostEqual(sub_ant.friedman_posterior_subluxation_pct, 35.0, places=7)
        self.assertFalse(sub_ant.extreme_translation_flag)

        # 4. Left-side mirror symmetry for anterior subluxation (+X -> -X leaves Y_lps same anterior/posterior)
        lm_l = ScapularLandmarks(
            side=AnatomicalSide.left,
            glenoid_center_mm=(0.0, 0.0, 0.0),
            glenoid_superior_mm=(0.0, 0.0, 15.0),
            glenoid_inferior_mm=(0.0, 0.0, -15.0),
            trigonum_scapulae_mm=(-90.0, 0.0, 0.0),
        )
        frame_l = ScapularFrame.from_landmarks(lm_l)
        fit_ant_l = fit_humeral_head_sphere(_sample_sphere_cap((25.0, -7.5, -1.0), 25.0))
        sub_ant_l = compute_humeral_head_subluxation(fit_ant_l, frame_l)
        self.assertAlmostEqual(sub_ant_l.anterior_offset_mm, 7.5, places=7)
        self.assertAlmostEqual(sub_ant_l.friedman_posterior_subluxation_pct, 35.0, places=7)

        # 5. Extreme posterior dislocation (+30 mm LPS with R=25 mm -> 110% and extreme_translation_flag=True)
        fit_ext = fit_humeral_head_sphere(_sample_sphere_cap((-25.0, 30.0, 0.0), 25.0))
        sub_ext = compute_humeral_head_subluxation(fit_ext, frame_r)
        self.assertAlmostEqual(sub_ext.friedman_posterior_subluxation_pct, 110.0, places=7)
        self.assertTrue(sub_ext.extreme_translation_flag)

        # 6. Missing ScapularFrame -> NOT_COMPUTABLE
        sublux_missing = compute_humeral_head_subluxation(fit_post, None)
        self.assertEqual(sublux_missing.status, MeasurementStatus.NOT_COMPUTABLE)
        self.assertIn("validated_scapular_frame", sublux_missing.missing_inputs)


if __name__ == "__main__":
    unittest.main()
