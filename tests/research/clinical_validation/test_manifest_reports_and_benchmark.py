"""Tests for dataset manifest, JSON/Markdown reporting, and deterministic synthetic benchmark."""

from __future__ import annotations

import json
import unittest

from research.clinical_validation import (
    DATASET_MANIFEST_VERSION,
    AnnotationCompletenessStatus,
    AnnotationValidationError,
    CaseAnnotationBundle,
    DatasetManifest,
    InclusionStatus,
    LandmarkAnnotation,
    LandmarkType,
    ValidationKind,
    build_dataset_manifest,
    generate_validation_report,
    run_synthetic_validation_benchmark,
)
from research.round9_ate_ablation.geometry import AnatomicalSide


class TestManifestReportsAndBenchmark(unittest.TestCase):
    def test_synthetic_benchmark_determinism_zero_noise_and_reports(self) -> None:
        b1 = run_synthetic_validation_benchmark(seed=12345, num_cases=6)
        b2 = run_synthetic_validation_benchmark(seed=12345, num_cases=6)

        # Deterministic reproducibility across identical seeds
        self.assertEqual(b1.report.to_json(), b2.report.to_json())
        self.assertEqual(b1.dataset_manifest.to_json(), b2.dataset_manifest.to_json())

        # Analytical zero-noise ground-truth recovery verifies math without circularity
        z = b1.zero_noise_validation
        self.assertEqual(z.compatible_case_count, 6)
        self.assertLess(z.geometry_validation.glenoid_center_error_mm.max_abs, 1e-10)
        self.assertLess(z.geometry_validation.glenoid_normal_angular_error_deg.max_abs, 1e-10)
        self.assertLess(z.plane_version_validation.error_summary.max_abs, 1e-10)
        self.assertLess(z.plane_inclination_validation.error_summary.max_abs, 1e-10)
        self.assertLess(z.friedman_version_validation.error_summary.max_abs, 1e-10)
        self.assertLess(z.maurer_beta_validation.error_summary.max_abs, 1e-10)
        self.assertLess(z.geometry_validation.humeral_sphere_center_error_mm.max_abs, 1e-10)
        self.assertLess(z.geometry_validation.humeral_sphere_radius_error_mm.max_abs, 1e-10)
        self.assertLess(z.subluxation_validation.index_difference_pct.max_abs, 1e-10)
        self.assertAlmostEqual(z.subluxation_validation.direction_agreement_rate, 1.0, places=12)

        # Perturbed cohort shows realistic small finite errors and valid reliability statistics
        sv = b1.study_validation
        self.assertGreater(sv.landmark_validation.pooled.mean_abs, 0.05)
        self.assertLess(sv.landmark_validation.pooled.mean_abs, 2.5)
        self.assertEqual(len(b1.reliability_assessments), 3)
        for rel in b1.reliability_assessments:
            self.assertIsNotNone(rel.bland_altman)
            self.assertTrue(rel.bland_altman.computable)
            self.assertTrue(rel.icc.computable)
            self.assertGreater(rel.icc.icc_2_1_absolute_agreement, 0.90)

        # Stress QC checks verify FAIL behavior on incomplete/unverified fixtures
        self.assertEqual([q.overall_status.value for q in b1.qc_stress_reports], ["FAIL", "FAIL"])

        # JSON and Markdown report formatting & mandatory synthetic disclaimer
        rep = b1.report
        self.assertEqual(rep.validation_kind, ValidationKind.SYNTHETIC_BENCHMARK)
        self.assertIsNotNone(rep.synthetic_only_banner)
        self.assertIn("SYNTHETIC BENCHMARK ONLY", rep.synthetic_only_banner)

        rep_json = json.loads(rep.to_json())
        self.assertEqual(rep_json["dataset_version"], "1.0.0-synth")
        self.assertEqual(rep_json["num_cases"], 6)
        self.assertEqual(rep_json["reproducibility"]["random_seed"], 12345)

        md = rep.to_markdown()
        self.assertIn("SYNTHETIC BENCHMARK ONLY", md)
        self.assertIn("maurer_beta_deg", md)
        self.assertIn("EXPERIMENTAL", md)
        self.assertIn("Intra-Rater & Inter-Rater Reliability", md)

    def test_dataset_manifest_roundtrip_missing_rates_and_qc_exclusions(self) -> None:
        # Case A missing trigonum -> QC FAIL -> automatic EXCLUDED in manifest
        b_fail = CaseAnnotationBundle(
            research_case_id="MAN_001",
            annotator_code="RATER_1",
            annotation_session_id="S1",
            side=AnatomicalSide.left,
            landmarks=(
                LandmarkAnnotation(
                    research_case_id="MAN_001",
                    annotation_id="gc1",
                    annotator_code="RATER_1",
                    landmark_type=LandmarkType.GLENOID_CENTER,
                    coordinates=(0.0, 0.0, 0.0),
                ),
                LandmarkAnnotation(
                    research_case_id="MAN_001",
                    annotation_id="ts1",
                    annotator_code="RATER_1",
                    landmark_type=LandmarkType.TRIGONUM_SCAPULAE,
                    coordinates=None,
                    status=AnnotationCompletenessStatus.MISSING,
                ),
            ),
            is_synthetic=False,
        )
        manifest = build_dataset_manifest(
            [b_fail],
            relative_imaging_refs_by_case={"MAN_001": ("data/imaging/MAN_001/ct.nii.gz",)},
            relative_annotation_paths={("MAN_001", "RATER_1", "S1"): "annotations/MAN_001_S1.json"},
            dataset_name="pilot_cohort",
            dataset_version="0.2.0",
            created_at_iso="2026-02-10T00:00:00Z",
        )
        self.assertEqual(manifest.manifest_version, DATASET_MANIFEST_VERSION)
        self.assertEqual(manifest.num_cases, 1)
        self.assertEqual(manifest.excluded_case_count, 1)
        self.assertEqual(manifest.included_case_count, 0)
        self.assertFalse(manifest.has_synthetic_cases)
        self.assertTrue(manifest.has_real_ct_cases)
        self.assertEqual(manifest.cases[0].inclusion_status, InclusionStatus.EXCLUDED)
        self.assertAlmostEqual(manifest.landmark_missing_rates["trigonum_scapulae"], 1.0, places=12)

        # JSON roundtrip
        restored = DatasetManifest.from_json(manifest.to_json())
        self.assertEqual(restored.to_dict(), manifest.to_dict())

        # PHI rejection on manifest deserialization & absolute path rejection
        bad_payload = manifest.to_dict()
        bad_payload["dob"] = "1980-01-01"
        with self.assertRaises(AnnotationValidationError):
            DatasetManifest.from_dict(bad_payload)

        with self.assertRaises(AnnotationValidationError):
            build_dataset_manifest(
                [b_fail],
                relative_imaging_refs_by_case={"MAN_001": ("/abs/path/patient.dcm",)},
            )

    def test_synthetic_flag_forces_synthetic_banner_even_if_kind_overridden(self) -> None:
        bench = run_synthetic_validation_benchmark(seed=99, num_cases=5)
        rep = generate_validation_report(
            bench.study_validation,
            bench.dataset_manifest,
            bench.qc_reports,
            validation_kind=ValidationKind.EXPERT_CT_VALIDATION,
        )
        self.assertIsNotNone(rep.synthetic_only_banner)
        self.assertIn("SYNTHETIC BENCHMARK ONLY", rep.synthetic_only_banner)


if __name__ == "__main__":
    unittest.main()
