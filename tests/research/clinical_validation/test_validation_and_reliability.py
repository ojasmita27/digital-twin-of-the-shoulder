"""
Non-circular analytical verification tests for morphometry validation, circular angle
differences, Bland-Altman LoA, balanced two-way ICC(2,1)/ICC(3,1), and status preservation.
"""

from __future__ import annotations

import math
import unittest

from research.clinical_morphometry import MeasurementStatus
from research.clinical_validation import (
    AnnotationValidationError,
    CaseAnnotationBundle,
    LandmarkAnnotation,
    LandmarkType,
    ROIAnnotation,
    ROIType,
    circular_signed_difference_deg,
    compute_bland_altman,
    compute_icc_two_way,
    evaluate_bundle_with_clinical_morphometry,
    evaluate_rater_reliability,
    extract_expert_reference_geometry,
    validate_circular_angles,
    validate_geometry,
    validate_landmarks,
    validate_subluxation,
    verify_report_compatibility,
)
from research.round9_ate_ablation.geometry import AnatomicalSide


class TestValidationAndReliabilityEngine(unittest.TestCase):
    def test_landmark_error_statistics_match_hand_calculation(self) -> None:
        algo = [
            {"glenoid_center": (0.0, 0.0, 0.0)},
            {"glenoid_center": (3.0, 4.0, 0.0)},  # err = 5.0
            {"glenoid_center": (0.0, 0.0, 5.0)},  # err = 5.0
            {"glenoid_center": (1.0, 2.0, 2.0)},  # err = 3.0
            {"glenoid_center": None},
        ]
        ref = [{"glenoid_center": (0.0, 0.0, 0.0)} for _ in range(5)]

        res = validate_landmarks(algo, ref, landmark_types=("glenoid_center",))
        s = res.per_landmark["glenoid_center"]
        self.assertEqual(s.n_total, 5)
        self.assertEqual(s.n_valid, 4)
        self.assertEqual(s.n_missing, 1)
        self.assertAlmostEqual(s.missing_rate, 0.2, places=12)
        self.assertAlmostEqual(s.mean_abs, 3.25, places=12)
        self.assertAlmostEqual(s.median_abs, 4.0, places=12)
        self.assertAlmostEqual(s.std_abs, math.sqrt(16.75 / 3.0), places=12)
        self.assertAlmostEqual(s.percentile_95_abs, 5.0, places=12)
        self.assertAlmostEqual(s.max_abs, 5.0, places=12)
        self.assertAlmostEqual(s.rmse, math.sqrt(14.75), places=12)
        self.assertIsNone(s.signed_mean)

    def test_circular_angular_wrap_and_bias(self) -> None:
        self.assertAlmostEqual(circular_signed_difference_deg(-179.0, 179.0), 2.0, places=12)
        self.assertAlmostEqual(circular_signed_difference_deg(179.0, -179.0), -2.0, places=12)
        self.assertAlmostEqual(circular_signed_difference_deg(179.0, 1.0, period_deg=180.0), -2.0, places=12)

        res = validate_circular_angles(
            "plane_version_deg",
            [-179.0, 1.0, None],
            [179.0, -1.0, 10.0],
            algo_statuses=[
                MeasurementStatus.COMPUTED,
                MeasurementStatus.COMPUTED,
                MeasurementStatus.NOT_COMPUTABLE,
            ],
        )
        self.assertEqual(res.error_summary.n_total, 3)
        self.assertEqual(res.error_summary.n_valid, 2)
        self.assertEqual(res.error_summary.n_missing, 1)
        self.assertAlmostEqual(res.error_summary.mean_abs, 2.0, places=12)
        self.assertAlmostEqual(res.circular_mean_bias_deg, 2.0, places=12)
        self.assertEqual(res.status_counts[MeasurementStatus.NOT_COMPUTABLE.value], 1)

    def test_bland_altman_hand_calculation_and_sample_size_guard(self) -> None:
        a = [11.0, 12.0, 13.0, 14.0, 15.0, None]
        b = [10.0, 10.0, 10.0, 10.0, 10.0, 10.0]
        # Paired diffs = [1, 2, 3, 4, 5], bias = 3.0, sd = sqrt(2.5)
        ba = compute_bland_altman(a, b)
        self.assertTrue(ba.computable)
        self.assertEqual(ba.n_paired, 5)
        self.assertEqual(ba.n_excluded_missing, 1)
        expected_sd = math.sqrt(2.5)
        self.assertAlmostEqual(ba.mean_bias, 3.0, places=12)
        self.assertAlmostEqual(ba.sd_diff, expected_sd, places=12)
        self.assertAlmostEqual(ba.loa_lower, 3.0 - 1.96 * expected_sd, places=12)
        self.assertAlmostEqual(ba.loa_upper, 3.0 + 1.96 * expected_sd, places=12)

        # Refuse when n < 5
        ba_small = compute_bland_altman([1.0, 2.0, 3.0, 4.0], [1.0, 2.0, 3.0, 4.0])
        self.assertFalse(ba_small.computable)
        self.assertIsNone(ba_small.mean_bias)

    def test_icc_two_way_analytical_anova_and_refusal_guards(self) -> None:
        # 6 subjects, rater B = rater A + 2.0 exactly -> MS_E = 0, MS_R = 28, MS_C = 12
        # ICC(3,1) = 1.0, ICC(2,1) = 28 / (28 + (2/6)*12) = 28 / 32 = 0.875
        mat = [[10.0 + 2.0 * i, 12.0 + 2.0 * i] for i in range(6)]
        icc = compute_icc_two_way(mat)
        self.assertTrue(icc.computable)
        self.assertEqual(icc.n_subjects, 6)
        self.assertEqual(icc.k_raters, 2)
        self.assertAlmostEqual(icc.ms_subjects, 28.0, places=12)
        self.assertAlmostEqual(icc.ms_raters, 12.0, places=12)
        self.assertAlmostEqual(icc.ms_error, 0.0, places=12)
        self.assertAlmostEqual(icc.icc_3_1_consistency, 1.0, places=12)
        self.assertAlmostEqual(icc.icc_2_1_absolute_agreement, 0.875, places=12)

        # Zero between-subject variance -> refuses
        deg = compute_icc_two_way([[10.0, 12.0]] * 6)
        self.assertFalse(deg.computable)
        self.assertIsNone(deg.icc_2_1_absolute_agreement)

        # Insufficient subjects (<5) -> refuses
        too_few = compute_icc_two_way([[10.0, 10.5], [12.0, 12.5], [14.0, 14.5], [16.0, 16.5]])
        self.assertFalse(too_few.computable)
        self.assertIsNone(too_few.icc_3_1_consistency)

        # Uneven matrix rows raise error
        with self.assertRaises(AnnotationValidationError):
            compute_icc_two_way([[1.0, 2.0], [1.0]])

        # evaluate_rater_reliability k=3 skips Bland-Altman cleanly and still computes ICC
        rel3 = evaluate_rater_reliability(
            comparison_kind="inter_rater",
            metric_name="plane_version_deg",
            rater_or_session_labels=("R1", "R2", "R3"),
            observations_matrix=[[float(i), float(i) + 1.0, float(i) + 2.0] for i in range(6)],
        )
        self.assertIsNone(rel3.bland_altman)
        self.assertTrue(rel3.icc.computable)
        self.assertAlmostEqual(rel3.icc.icc_3_1_consistency, 1.0, places=12)

    def test_adapter_preserves_experimental_and_not_computable_statuses(self) -> None:
        # Build right scapula with fossa landmarks (EXPERIMENTAL maurer_beta) and no humeral ROI (NOT_COMPUTABLE subluxation)
        lms = (
            LandmarkAnnotation(
                research_case_id="ADAPT_01",
                annotation_id="gc",
                annotator_code="EXP1",
                landmark_type=LandmarkType.GLENOID_CENTER,
                coordinates=(0.0, 0.0, 0.0),
            ),
            LandmarkAnnotation(
                research_case_id="ADAPT_01",
                annotation_id="gs",
                annotator_code="EXP1",
                landmark_type=LandmarkType.GLENOID_SUPERIOR,
                coordinates=(0.0, 0.0, 15.0),
            ),
            LandmarkAnnotation(
                research_case_id="ADAPT_01",
                annotation_id="gi",
                annotator_code="EXP1",
                landmark_type=LandmarkType.GLENOID_INFERIOR,
                coordinates=(0.0, 0.0, -15.0),
            ),
            LandmarkAnnotation(
                research_case_id="ADAPT_01",
                annotation_id="ts",
                annotator_code="EXP1",
                landmark_type=LandmarkType.TRIGONUM_SCAPULAE,
                coordinates=(90.0, 0.0, 0.0),
            ),
            LandmarkAnnotation(
                research_case_id="ADAPT_01",
                annotation_id="fm",
                annotator_code="EXP1",
                landmark_type=LandmarkType.SUPRASPINATUS_FOSSA_MEDIAL,
                coordinates=(70.0, 0.0, 25.0),
            ),
            LandmarkAnnotation(
                research_case_id="ADAPT_01",
                annotation_id="fl",
                annotator_code="EXP1",
                landmark_type=LandmarkType.SUPRASPINATUS_FOSSA_LATERAL,
                coordinates=(10.0, 0.0, 15.0),
            ),
        )
        gl_pts = tuple(
            (0.0, 10.0 * math.cos(2 * math.pi * k / 8.0), 10.0 * math.sin(2 * math.pi * k / 8.0))
            for k in range(8)
        )
        bundle = CaseAnnotationBundle(
            research_case_id="ADAPT_01",
            annotator_code="EXP1",
            annotation_session_id="S1",
            side=AnatomicalSide.right,
            landmarks=lms,
            rois=(
                ROIAnnotation(
                    research_case_id="ADAPT_01",
                    annotation_id="gl_roi",
                    annotator_code="EXP1",
                    roi_type=ROIType.GLENOID_ARTICULAR_FACE_ROI,
                    points=gl_pts,
                ),
            ),
        )
        rep = evaluate_bundle_with_clinical_morphometry(bundle)
        compat = verify_report_compatibility(bundle, rep)
        self.assertTrue(compat.compatible)
        self.assertIn("glenoid.maurer_beta_deg", compat.experimental_measurements_present)
        self.assertIn("humeral_subluxation", compat.missing_algorithmic_measurements)
        self.assertIn("walch.algorithmic", compat.missing_algorithmic_measurements)
        self.assertEqual(compat.preserved_statuses["glenoid.maurer_beta_deg"], MeasurementStatus.EXPERIMENTAL.value)

        # Geometry and subluxation validators preserve missing/uncomputable entries safely
        ref = extract_expert_reference_geometry(bundle)
        geom_val = validate_geometry([rep], [ref])
        self.assertEqual(geom_val.humeral_sphere_radius_error_mm.n_valid, 0)
        self.assertAlmostEqual(geom_val.glenoid_center_error_mm.max_abs, 0.0, places=12)

        sub_val = validate_subluxation([rep], [ref])
        self.assertEqual(sub_val.direction_evaluated_count, 0)
        self.assertIsNone(sub_val.direction_agreement_rate)
        self.assertEqual(len(sub_val.missing_reasons), 1)


if __name__ == "__main__":
    unittest.main()
