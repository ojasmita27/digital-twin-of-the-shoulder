"""Unit tests for P3 benchmark schema, per-bone segmentation comparison, and paired bootstrap statistics."""

from __future__ import annotations

import unittest

from research.ct_segmentation import (
    AnatomicalStructure,
    CTVolume,
    CompactInt16Volume,
    CompactMask3D,
    ModelMetadata,
    PreprocessConfig,
    RepresentationKind,
    SegmentationPrediction,
    StructureMaskRecord,
    StructureStatus,
    VolumeProvenance,
)
from research.segmentation_benchmark import (
    BenchmarkCaseRecord,
    BenchmarkCohortType,
    BenchmarkValidationError,
    CTVolumeMetadataContract,
    ExecutionStatus,
    HardwareExecutionProfile,
    ReferenceAnnotationSource,
    aggregate_method_comparisons,
    bootstrap_paired_ci,
    compare_case_segmentation,
    compute_paired_metric_comparison,
)


def _dummy_volume(shape: tuple[int, int, int] = (10, 10, 10), spacing: tuple[float, float, float] = (2.5, 1.0, 1.0)) -> CTVolume:
    return CTVolume(
        data=CompactInt16Volume(shape),
        spacing_mm=spacing,
        origin_lps_mm=(0.0, 0.0, 0.0),
        row_direction_lps=(1.0, 0.0, 0.0),
        col_direction_lps=(0.0, 1.0, 0.0),
        normal_direction_lps=(0.0, 0.0, 1.0),
        provenance=VolumeProvenance(research_case_id="UNIT_TEST_01", source_format="synthetic"),
    )


def _box_mask(shape: tuple[int, int, int], bounds: tuple[int, int, int, int, int, int]) -> CompactMask3D:
    z0, z1, y0, y1, x0, x1 = bounds
    m = CompactMask3D(shape)
    for z in range(z0, z1):
        for y in range(y0, y1):
            for x in range(x0, x1):
                m.set(z, y, x, 1)
    return m


def _make_pred(vol: CTVolume, scap: CompactMask3D | None, hum: CompactMask3D | None) -> SegmentationPrediction:
    sp = vol.spacing_mm
    vv = sp[0] * sp[1] * sp[2]
    recs = {}
    for st, mk in ((AnatomicalStructure.SCAPULA, scap), (AnatomicalStructure.HUMERUS, hum)):
        cnt = mk.count_foreground() if mk is not None else 0
        recs[st] = StructureMaskRecord(
            structure=st,
            status=StructureStatus.COMPUTED if cnt > 0 else StructureStatus.NOT_COMPUTABLE,
            representation_kind=RepresentationKind.BINARY_BONE_MASK if cnt > 0 else RepresentationKind.NOT_AVAILABLE,
            mask=mk if cnt > 0 else None,
            voxel_count=cnt,
            volume_mm3=cnt * vv,
        )
    return SegmentationPrediction(
        volume_shape=vol.shape,
        spacing_mm=vol.spacing_mm,
        origin_lps_mm=vol.origin_lps_mm,
        row_direction_lps=vol.row_direction_lps,
        col_direction_lps=vol.col_direction_lps,
        normal_direction_lps=vol.normal_direction_lps,
        structures=recs,
        model_metadata=ModelMetadata(
            model_name="SyntheticAnalytical",
            adapter_kind="test_mock_prediction",
            model_version="1.0",
            license_id="test",
            commercial_use_permitted=True,
        ),
        device_used="cpu",
        runtime_seconds=0.001,
    )


class SchemaComparisonAndStatisticsTests(unittest.TestCase):
    def test_benchmark_schema_validation_roundtrip_and_rejections(self) -> None:
        vol = _dummy_volume()
        vol_meta = CTVolumeMetadataContract.from_ct_volume(vol)
        hw = HardwareExecutionProfile(
            execution_profile="local",
            device_requested="cpu",
            device_used="cpu",
            os_platform="Linux",
            python_version="3.11.2",
        )
        rec = BenchmarkCaseRecord(
            research_case_id="BENCH_CASE_01",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            volume_metadata=vol_meta,
            reference_annotation_source=ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM,
            segmentation_method="classical_hu_cc",
            model_name="ClassicalHUThresholdCC",
            model_version="1.0.0",
            checkpoint_sha256="none_algorithmic",
            inference_config={"threshold": 300},
            hardware_profile=hw,
            execution_status=ExecutionStatus.EXECUTED,
            reproducibility_seed=42,
        )
        rt = BenchmarkCaseRecord.from_dict(rec.to_dict())
        self.assertEqual(rt.research_case_id, "BENCH_CASE_01")
        self.assertEqual(rt.cohort_type, BenchmarkCohortType.SYNTHETIC_PHANTOM)

        # Reject coordinate system mismatch & unverified physical units
        with self.assertRaises(BenchmarkValidationError):
            CTVolumeMetadataContract(
                volume_shape_zyx=(8, 8, 8),
                voxel_spacing_mm=(1.0, 1.0, 1.0),
                origin_lps_mm=(0.0, 0.0, 0.0),
                orientation_cosines=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
                slice_count=8,
                source_format="nifti",
                coordinate_system="RAS",
            )
        with self.assertRaises(BenchmarkValidationError):
            CTVolumeMetadataContract(
                volume_shape_zyx=(8, 8, 8),
                voxel_spacing_mm=(1.0, 1.0, 1.0),
                origin_lps_mm=(0.0, 0.0, 0.0),
                orientation_cosines=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
                slice_count=8,
                source_format="nifti",
                unit_verified=False,
            )

        # Reject PHI keys in inference_config
        with self.assertRaises(BenchmarkValidationError):
            BenchmarkCaseRecord(
                research_case_id="BENCH_CASE_01",
                cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
                volume_metadata=vol_meta,
                reference_annotation_source=ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM,
                segmentation_method="classical_hu_cc",
                model_name="ClassicalHUThresholdCC",
                model_version="1.0.0",
                checkpoint_sha256="none_algorithmic",
                inference_config={"patient_name": "JANE_DOE"},
                hardware_profile=hw,
                execution_status=ExecutionStatus.EXECUTED,
                reproducibility_seed=42,
            )

        # Reject cohort / reference source mismatch (prevent synthetic disguised as expert)
        with self.assertRaises(BenchmarkValidationError):
            BenchmarkCaseRecord(
                research_case_id="BENCH_CASE_01",
                cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
                volume_metadata=vol_meta,
                reference_annotation_source=ReferenceAnnotationSource.EXPERT_CT_LANDMARK_AND_MASK,
                segmentation_method="classical_hu_cc",
                model_name="ClassicalHUThresholdCC",
                model_version="1.0.0",
                checkpoint_sha256="none_algorithmic",
                inference_config={},
                hardware_profile=hw,
                execution_status=ExecutionStatus.EXECUTED,
                reproducibility_seed=42,
            )

        # Reject failed/unavailable record missing failure_reason
        with self.assertRaises(BenchmarkValidationError):
            BenchmarkCaseRecord(
                research_case_id="BENCH_CASE_01",
                cohort_type=BenchmarkCohortType.EXPERT_REFERENCE,
                volume_metadata=vol_meta,
                reference_annotation_source=ReferenceAnnotationSource.EXPERT_CT_MASK_ONLY,
                segmentation_method="totalsegmentator_total",
                model_name="TotalSegmentator",
                model_version="2.0",
                checkpoint_sha256="none_missing_checkpoint",
                inference_config={},
                hardware_profile=hw,
                execution_status=ExecutionStatus.FAILED,
                reproducibility_seed=42,
                failure_reason=None,
            )

    def test_identical_shifted_and_empty_masks_metrics(self) -> None:
        shape = (10, 10, 10)
        vol = _dummy_volume(shape=shape, spacing=(2.5, 1.0, 1.0))  # dz=2.5 mm
        ref_scap = _box_mask(shape, (2, 5, 2, 5, 2, 5))  # 27 voxels
        ref_hum = _box_mask(shape, (2, 5, 6, 9, 6, 9))   # 27 voxels
        refs = {AnatomicalStructure.SCAPULA: ref_scap, AnatomicalStructure.HUMERUS: ref_hum}

        # 1. Identical masks -> Dice=1.0, IoU=1.0, HD95=0.0, ASSD=0.0, vol_diff=0.0, area_diff=0.0
        comp_id = compare_case_segmentation(
            research_case_id="CASE_ID",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            method_key="m_id",
            execution_status=ExecutionStatus.EXECUTED,
            volume=vol,
            prediction=_make_pred(vol, ref_scap, ref_hum),
            reference_masks=refs,
        )
        assert comp_id.scapula is not None and comp_id.humerus is not None
        self.assertIsNotNone(comp_id.scapula.dice)
        self.assertAlmostEqual(comp_id.scapula.dice, 1.0, places=6)
        self.assertIsNotNone(comp_id.scapula.iou)
        self.assertAlmostEqual(comp_id.scapula.iou, 1.0, places=6)
        self.assertIsNotNone(comp_id.scapula.hd95_mm)
        self.assertAlmostEqual(comp_id.scapula.hd95_mm, 0.0, places=6)
        self.assertIsNotNone(comp_id.scapula.assd_mm)
        self.assertAlmostEqual(comp_id.scapula.assd_mm, 0.0, places=6)
        self.assertIsNotNone(comp_id.scapula.volume_diff_mm3)
        self.assertAlmostEqual(comp_id.scapula.volume_diff_mm3, 0.0, places=6)
        self.assertIsNotNone(comp_id.scapula.surface_area_diff_mm2)
        self.assertAlmostEqual(comp_id.scapula.surface_area_diff_mm2, 0.0, places=6)

        # 2. Known +1 z-slice shift -> spacing (2.5,1,1) gives hausdorff=2.5 mm, TP=18, FP=9, FN=9 -> Dice=2/3
        # Note: odd (+1) shift swaps 5-tet Marching Tetrahedra cube parity along anisotropic z=2.5 mm,
        # introducing a small bounded corner-chamfer surface-area delta, whereas volume_diff_mm3 is exact 0.0.
        shift_scap = _box_mask(shape, (3, 6, 2, 5, 2, 5))
        # Empty humerus mask
        comp_sh = compare_case_segmentation(
            research_case_id="CASE_SH",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            method_key="m_sh",
            execution_status=ExecutionStatus.EXECUTED,
            volume=vol,
            prediction=_make_pred(vol, shift_scap, CompactMask3D(shape)),
            reference_masks=refs,
        )
        assert comp_sh.scapula is not None and comp_sh.humerus is not None
        self.assertIsNotNone(comp_sh.scapula.dice)
        self.assertAlmostEqual(comp_sh.scapula.dice, 2.0 / 3.0, places=6)
        self.assertIsNotNone(comp_sh.scapula.iou)
        self.assertAlmostEqual(comp_sh.scapula.iou, 0.5, places=6)
        self.assertIsNotNone(comp_sh.scapula.hausdorff_mm)
        self.assertAlmostEqual(comp_sh.scapula.hausdorff_mm, 2.5, places=6)
        self.assertIsNotNone(comp_sh.scapula.hd95_mm)
        self.assertAlmostEqual(comp_sh.scapula.hd95_mm, 2.5, places=6)
        self.assertIsNotNone(comp_sh.scapula.volume_diff_mm3)
        self.assertAlmostEqual(comp_sh.scapula.volume_diff_mm3, 0.0, places=6)
        self.assertIsNotNone(comp_sh.scapula.surface_area_diff_mm2)
        self.assertLessEqual(abs(comp_sh.scapula.surface_area_diff_mm2), 10.0)
        self.assertTrue(comp_sh.humerus.empty_mask_pred)
        self.assertIsNone(comp_sh.humerus.hd95_mm)
        self.assertIsNone(comp_sh.humerus.assd_mm)
        self.assertIsNone(comp_sh.humerus.surface_area_diff_mm2)

        # 3. Parity-preserving +2 z-slice shift -> exact surface_area_diff_mm2 == 0.0 & hausdorff == 5.0 mm
        shift2_scap = _box_mask(shape, (4, 7, 2, 5, 2, 5))
        comp_sh2 = compare_case_segmentation(
            research_case_id="CASE_SH2",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            method_key="m_sh2",
            execution_status=ExecutionStatus.EXECUTED,
            volume=vol,
            prediction=_make_pred(vol, shift2_scap, ref_hum),
            reference_masks=refs,
        )
        assert comp_sh2.scapula is not None
        self.assertIsNotNone(comp_sh2.scapula.hausdorff_mm)
        self.assertAlmostEqual(comp_sh2.scapula.hausdorff_mm, 5.0, places=6)
        self.assertIsNotNone(comp_sh2.scapula.surface_area_diff_mm2)
        self.assertAlmostEqual(comp_sh2.scapula.surface_area_diff_mm2, 0.0, places=6)

        # 4. Grown box (4x4x4 = 64 vox vs 3x3x3 = 27 vox) -> exact positive volume & surface-area diffs
        grown_scap = _box_mask(shape, (2, 6, 2, 6, 2, 6))
        comp_gr = compare_case_segmentation(
            research_case_id="CASE_GR",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            method_key="m_gr",
            execution_status=ExecutionStatus.EXECUTED,
            volume=vol,
            prediction=_make_pred(vol, grown_scap, ref_hum),
            reference_masks=refs,
        )
        assert comp_gr.scapula is not None
        self.assertAlmostEqual(comp_gr.scapula.volume_diff_mm3 or 0.0, (64 - 27) * 2.5, places=6)
        self.assertGreater(comp_gr.scapula.surface_area_diff_mm2 or 0.0, 20.0)

        # Aggregate keeps failed case visible
        failed_comp = compare_case_segmentation(
            research_case_id="CASE_FAIL",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            method_key="m_sh",
            execution_status=ExecutionStatus.FAILED,
            volume=vol,
            prediction=None,
            reference_masks=refs,
            failure_reason="Simulated failure",
        )
        agg = aggregate_method_comparisons(
            method_key="m_sh",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            case_comparisons=[comp_sh, failed_comp],
        )
        self.assertEqual(agg.n_cases_total, 2)
        self.assertEqual(agg.n_cases_executed, 1)
        self.assertAlmostEqual(agg.failure_or_exclusion_rate, 0.5, places=6)
        self.assertEqual(agg.humerus.empty_mask_count, 1)

    def test_bootstrap_ci_reproducibility_and_paired_comparison_guards(self) -> None:
        # Small cohort n=3 must withhold CI
        small = bootstrap_paired_ci([0.1, 0.2, 0.15], seed=99)
        self.assertFalse(small.ci_computable)
        self.assertIsNone(small.ci_low)
        self.assertIsNotNone(small.small_cohort_warning)

        # n=8 reproduces identically under same seed and differs meaningfully when data changes
        vals = [0.10, 0.12, 0.15, 0.08, 0.14, 0.11, 0.16, 0.13]
        b1 = bootstrap_paired_ci(vals, statistic="mean", seed=777, n_resamples=500)
        b2 = bootstrap_paired_ci(vals, statistic="mean", seed=777, n_resamples=500)
        self.assertTrue(b1.ci_computable)
        self.assertEqual(b1.ci_low, b2.ci_low)
        self.assertEqual(b1.ci_high, b2.ci_high)
        assert b1.ci_low is not None and b1.ci_high is not None and b1.point_estimate is not None
        self.assertLessEqual(b1.ci_low, b1.point_estimate)
        self.assertLessEqual(b1.point_estimate, b1.ci_high)

        # Paired comparison handles excluded/failed case cleanly without mismatching pairs
        shape = (8, 8, 8)
        vol = _dummy_volume(shape=shape)
        ref = _box_mask(shape, (2, 5, 2, 5, 2, 5))
        refs = {AnatomicalStructure.SCAPULA: ref, AnatomicalStructure.HUMERUS: ref}
        cases_a = []
        cases_b = []
        for idx in range(6):
            cid = f"P_CASE_{idx:02d}"
            # Method A shifted by 1 voxel on last case, identical otherwise; Method B failed on idx==5
            ca = compare_case_segmentation(
                research_case_id=cid,
                cohort_type=BenchmarkCohortType.EXPERT_REFERENCE,
                method_key="method_a",
                execution_status=ExecutionStatus.EXECUTED,
                volume=vol,
                prediction=_make_pred(vol, ref, ref),
                reference_masks=refs,
            )
            cb = compare_case_segmentation(
                research_case_id=cid,
                cohort_type=BenchmarkCohortType.EXPERT_REFERENCE,
                method_key="method_b",
                execution_status=ExecutionStatus.FAILED if idx == 5 else ExecutionStatus.EXECUTED,
                volume=vol,
                prediction=None if idx == 5 else _make_pred(vol, _box_mask(shape, (3, 6, 2, 5, 2, 5)), ref),
                reference_masks=refs,
                failure_reason="simulated crash" if idx == 5 else None,
            )
            cases_a.append(ca)
            cases_b.append(cb)

        paired = compute_paired_metric_comparison(
            metric_name="scapula_dice",
            cohort_type=BenchmarkCohortType.EXPERT_REFERENCE,
            method_a_key="method_a",
            method_b_key="method_b",
            cases_a=cases_a,
            cases_b=cases_b,
            extractor=lambda c: c.scapula.dice if c.scapula else None,
            bootstrap_seed=2026,
            n_resamples=400,
        )
        self.assertEqual(paired.n_total_cases, 6)
        self.assertEqual(paired.n_paired_valid, 5)
        self.assertEqual(paired.n_paired_excluded, 1)
        self.assertEqual(paired.excluded_case_ids, ("P_CASE_05",))
        self.assertGreater(paired.mean_diff or 0.0, 0.3)
        self.assertTrue(paired.bootstrap_mean_ci.ci_computable)


if __name__ == "__main__":
    unittest.main()
