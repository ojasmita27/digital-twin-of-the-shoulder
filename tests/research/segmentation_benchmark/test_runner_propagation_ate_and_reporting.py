"""Tests for P3 comparative runner, downstream morphometry propagation, A/T/E impact, GPU workflow, and reporting."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest

from research.clinical_validation import (
    AnnotationCompletenessStatus,
    AnnotationMethod,
    CaseAnnotationBundle,
    ImageMetadata,
    LandmarkAnnotation,
    LandmarkType,
    ROIAnnotation,
    ROIType,
)
from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    AnatomicalStructure,
    ClassicalBaselineConfig,
    ClassicalThresholdSegmentationAdapter,
    CompactMask3D,
    ModelMetadata,
    PreprocessConfig,
    PreprocessedCTVolume,
    RepresentationKind,
    SegmentationModelAdapter,
    SegmentationPrediction,
    StructureMaskRecord,
    StructureStatus,
    build_synthetic_shoulder_ct_phantom,
    extract_surface_mesh_lps,
)
from research.round9_ate_ablation import (
    AnatomicalSide,
    AnatomyUncertaintySpec,
    CandidatePoseGrid,
    CylindricalHardwareSpec,
    ExecutionUncertaintySpec,
    HardwareKind,
    ImplantHardwareAssembly,
    LandmarkUncertaintySpec,
    PlannerRuleConfig,
    SurfaceUncertaintySpec,
    SyntheticGlenoidVault,
    TargetPreferenceNominal,
    TargetPreferenceUncertaintySpec,
)
from research.segmentation_benchmark import (
    ATEReferencePlanningSpec,
    BenchmarkCohortType,
    BenchmarkInputCase,
    BenchmarkValidationError,
    ConfigurationSensitivityEntry,
    ExecutionStatus,
    ReferenceAnnotationSource,
    RegisteredSegmentationMethod,
    build_benchmark_report,
    build_totalsegmentator_gpu_workflow,
    evaluate_case_morphometry_propagation,
    run_comparative_benchmark,
    verify_returned_gpu_artifact,
    write_benchmark_report_files,
)


def _phantom_to_expert_bundle(phantom, case_id: str, glenoid_mask: CompactMask3D, hh_mask: CompactMask3D) -> CaseAnnotationBundle:
    vol = phantom.volume
    img_meta = ImageMetadata(
        voxel_spacing_mm=(vol.spacing_mm[2], vol.spacing_mm[1], vol.spacing_mm[0]),
        orientation_direction_cosines=(*vol.row_direction_lps, *vol.col_direction_lps),
        slice_thickness_mm=vol.spacing_mm[0],
        coordinate_system=COORDINATE_SYSTEM,
        coordinate_unit=LENGTH_UNIT,
        unit_verified=True,
    )
    lm_objs = [
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gc",
            annotator_code="REF_GT",
            landmark_type=LandmarkType.GLENOID_CENTER,
            coordinates=phantom.landmarks.glenoid_center_mm,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            image_metadata=img_meta,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gs",
            annotator_code="REF_GT",
            landmark_type=LandmarkType.GLENOID_SUPERIOR,
            coordinates=phantom.landmarks.glenoid_superior_mm,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            image_metadata=img_meta,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gi",
            annotator_code="REF_GT",
            landmark_type=LandmarkType.GLENOID_INFERIOR,
            coordinates=phantom.landmarks.glenoid_inferior_mm,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            image_metadata=img_meta,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_ts",
            annotator_code="REF_GT",
            landmark_type=LandmarkType.TRIGONUM_SCAPULAE,
            coordinates=phantom.landmarks.trigonum_scapulae_mm,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            image_metadata=img_meta,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_hhc",
            annotator_code="REF_GT",
            landmark_type=LandmarkType.HUMERAL_HEAD_CENTER,
            coordinates=phantom.landmarks.humeral_head_center_mm,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            image_metadata=img_meta,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
    ]

    def _mask_pts(mask: CompactMask3D):
        nz, ny, nx = mask.shape
        pts = []
        for z in range(nz):
            for y in range(ny):
                for x in range(nx):
                    if mask.get(z, y, x):
                        pts.append(vol.voxel_to_lps_mm((float(z), float(y), float(x))))
        return tuple(pts)

    rois = (
        ROIAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gl_roi",
            annotator_code="REF_GT",
            roi_type=ROIType.GLENOID_ARTICULAR_FACE_ROI,
            points=_mask_pts(glenoid_mask),
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            image_metadata=img_meta,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        ROIAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_hh_roi",
            annotator_code="REF_GT",
            roi_type=ROIType.HUMERAL_ARTICULAR_SURFACE_ROI,
            points=_mask_pts(hh_mask),
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            image_metadata=img_meta,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
    )

    return CaseAnnotationBundle(
        research_case_id=case_id,
        annotator_code="REF_GT",
        annotation_session_id="REF_S1",
        side=AnatomicalSide.right,
        landmarks=tuple(lm_objs),
        rois=rois,
        image_metadata=img_meta,
        is_synthetic=True,
    )


class _ShiftedClassicalAdapter(SegmentationModelAdapter):
    """Test adapter producing a deterministic +1/+2 voxel spatial shift to test downstream error propagation."""

    adapter_name = "shifted_synthetic_test"

    def __init__(self, base: ClassicalThresholdSegmentationAdapter, shift_y: int = 1, shift_x: int = 1) -> None:
        self.base = base
        self.shift_y = shift_y
        self.shift_x = shift_x

    def is_available(self):
        return True, None

    def build_metadata(self) -> ModelMetadata:
        return ModelMetadata(
            model_name="ShiftedBaselineTest",
            adapter_kind=self.adapter_name,
            model_version="0.1-test",
            license_id="test",
            commercial_use_permitted=True,
        )

    def segment(self, preprocessed: PreprocessedCTVolume, *, target_structures=None) -> SegmentationPrediction:
        raw = self.base.segment(preprocessed, target_structures=target_structures)
        nz, ny, nx = preprocessed.volume.shape
        new_recs = {}
        for st, rec in raw.structures.items():
            if rec.mask is None:
                new_recs[st] = rec
                continue
            shifted = CompactMask3D(rec.mask.shape)
            for z in range(nz):
                for y in range(ny):
                    ny_i = y + self.shift_y
                    if not (0 <= ny_i < ny):
                        continue
                    for x in range(nx):
                        nx_i = x + self.shift_x
                        if 0 <= nx_i < nx and rec.mask.get(z, y, x):
                            shifted.set(z, ny_i, nx_i, 1)
            sp = preprocessed.volume.spacing_mm
            cnt = shifted.count_foreground()
            new_recs[st] = StructureMaskRecord(
                structure=st,
                status=rec.status,
                representation_kind=rec.representation_kind,
                mask=shifted,
                voxel_count=cnt,
                volume_mm3=cnt * sp[0] * sp[1] * sp[2],
                assumptions=rec.assumptions,
            )
        return SegmentationPrediction(
            volume_shape=raw.volume_shape,
            spacing_mm=raw.spacing_mm,
            origin_lps_mm=raw.origin_lps_mm,
            row_direction_lps=raw.row_direction_lps,
            col_direction_lps=raw.col_direction_lps,
            normal_direction_lps=raw.normal_direction_lps,
            structures=new_recs,
            model_metadata=self.build_metadata(),
            device_used="cpu",
            runtime_seconds=raw.runtime_seconds,
        )


def _sample_ate_planning_spec() -> ATEReferencePlanningSpec:
    vault = SyntheticGlenoidVault(
        vault_depth_mm=28.0,
        entry_radius_ap_mm=13.0,
        entry_radius_si_mm=16.0,
        taper_ap=0.25,
        taper_si=0.25,
    )
    assembly = ImplantHardwareAssembly(
        components=(
            CylindricalHardwareSpec(
                component_id="central_peg",
                kind=HardwareKind.peg,
                entry_point_local_mm=(0.0, 0.0, 0.0),
                axis_local=(-1.0, 0.0, 0.0),
                length_mm=16.0,
                radius_mm=3.5,
            ),
        )
    )
    grid = CandidatePoseGrid(
        side=AnatomicalSide.right,
        versions_rad=(-0.12, 0.0, 0.12),
        inclinations_rad=(-0.08, 0.0, 0.08),
        seating_offsets_mm=(-2.0, 0.0),
    )
    cov_zero = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    cov_small = ((0.5, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, 0.5))
    return ATEReferencePlanningSpec(
        nominal_vault=vault,
        assembly=assembly,
        candidate_grid=grid,
        anatomy_spec=AnatomyUncertaintySpec(
            landmarks=LandmarkUncertaintySpec(
                glenoid_center_cov_mm2=cov_small,
                glenoid_superior_cov_mm2=cov_zero,
                glenoid_inferior_cov_mm2=cov_zero,
                trigonum_scapulae_cov_mm2=cov_zero,
                inferior_angle_cov_mm2=cov_zero,
            ),
            surface=SurfaceUncertaintySpec(vault_depth_std_mm=1.0),
        ),
        target_spec=TargetPreferenceUncertaintySpec(nominal=TargetPreferenceNominal()),
        execution_spec=ExecutionUncertaintySpec.from_std_devs(
            rot_std_rad=(0.02, 0.02, 0.02),
            trans_std_mm=(0.5, 0.5, 0.5),
        ),
        rules=PlannerRuleConfig(required_feasibility_prob=0.80),
        model_id="M111",
        n_opt_samples=8,
        n_eval_samples=12,
        base_seed=20261203,
    )


class _CrashingModelAdapter(SegmentationModelAdapter):
    """Test adapter raising a runtime error to verify fail-visible FAILED accounting."""

    adapter_name = "crashing_test"

    def is_available(self):
        return True, None

    def build_metadata(self) -> ModelMetadata:
        return ModelMetadata(
            model_name="CrashingModelTest",
            adapter_kind=self.adapter_name,
            model_version="0.1-test",
            license_id="test",
            commercial_use_permitted=True,
        )

    def segment(self, preprocessed: PreprocessedCTVolume, *, target_structures=None) -> SegmentationPrediction:
        raise RuntimeError("Simulated inference crash for benchmark testing")


class _CoordinateMismatchAdapter(SegmentationModelAdapter):
    """Test adapter returning a mismatched coordinate frame to check coordinate mismatch rejection."""

    adapter_name = "coord_mismatch_test"

    def is_available(self):
        return True, None

    def build_metadata(self) -> ModelMetadata:
        return ModelMetadata(
            model_name="CoordMismatchTest",
            adapter_kind=self.adapter_name,
            model_version="0.1-test",
            license_id="test",
            commercial_use_permitted=True,
        )

    def segment(self, preprocessed: PreprocessedCTVolume, *, target_structures=None) -> SegmentationPrediction:
        vol = preprocessed.volume
        empty = CompactMask3D(vol.shape)
        recs = {
            st: StructureMaskRecord(
                structure=st,
                status=StructureStatus.NOT_COMPUTABLE,
                representation_kind=RepresentationKind.NOT_AVAILABLE,
                mask=None,
                voxel_count=0,
                volume_mm3=0.0,
            )
            for st in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS)
        }
        return SegmentationPrediction(
            volume_shape=vol.shape,
            spacing_mm=vol.spacing_mm,
            origin_lps_mm=vol.origin_lps_mm,
            row_direction_lps=vol.row_direction_lps,
            col_direction_lps=vol.col_direction_lps,
            normal_direction_lps=vol.normal_direction_lps,
            structures=recs,
            model_metadata=self.build_metadata(),
            coordinate_system="RAS",
            device_used="cpu",
            runtime_seconds=0.001,
        )


class RunnerPropagationATEAndReportingTests(unittest.TestCase):
    def test_comparative_runner_honest_availability_and_cohort_guard(self) -> None:
        ph1 = build_synthetic_shoulder_ct_phantom(research_case_id="P3_SYNTH_01", rotate_deg=15.0)
        ph2 = build_synthetic_shoulder_ct_phantom(research_case_id="P3_SYNTH_02", rotate_deg=30.0)
        c1 = BenchmarkInputCase(
            research_case_id="P3_SYNTH_01",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            volume=ph1.volume,
            reference_masks=ph1.reference_masks,
            reference_annotation_source=ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM,
        )
        c2 = BenchmarkInputCase(
            research_case_id="P3_SYNTH_02",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            volume=ph2.volume,
            reference_masks=ph2.reference_masks,
            reference_annotation_source=ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM,
        )

        # Reject mixing synthetic and expert cohorts inside a single run
        bad_exp = BenchmarkInputCase(
            research_case_id="P3_EXP_MIX",
            cohort_type=BenchmarkCohortType.EXPERT_REFERENCE,
            volume=ph2.volume,
            reference_masks=ph2.reference_masks,
            reference_annotation_source=ReferenceAnnotationSource.EXPERT_CT_MASK_ONLY,
        )
        with self.assertRaises(BenchmarkValidationError):
            run_comparative_benchmark([c1, bad_exp])

        run_res = run_comparative_benchmark([c1, c2])
        self.assertEqual(run_res.method_keys, ("classical_hu_cc", "totalsegmentator_total", "monai_segresnet"))
        self.assertEqual(len(run_res.records), 6)

        cl_agg = run_res.method_aggregates["classical_hu_cc"]
        self.assertEqual(cl_agg.n_cases_executed, 2)
        self.assertGreater(cl_agg.scapula.dice.mean or 0.0, 0.90)
        self.assertGreater(cl_agg.humerus.dice.mean or 0.0, 0.90)

        # TotalSegmentator and MONAI must report UNAVAILABLE_DEPENDENCY honestly without fake metrics
        ts_agg = run_res.method_aggregates["totalsegmentator_total"]
        mo_agg = run_res.method_aggregates["monai_segresnet"]
        self.assertEqual(ts_agg.n_cases_executed, 0)
        self.assertEqual(ts_agg.n_cases_unavailable, 2)
        self.assertAlmostEqual(ts_agg.failure_or_exclusion_rate, 1.0, places=6)
        self.assertEqual(mo_agg.n_cases_executed, 0)
        self.assertEqual(mo_agg.n_cases_unavailable, 2)

        # Missing expert bundle cleanly produces NOT_AVAILABLE_NO_EXPERT_REF without fabricating landmarks
        for mc in run_res.morphometry_cases:
            if mc.method_key == "classical_hu_cc":
                self.assertEqual(mc.status, "NOT_AVAILABLE_NO_EXPERT_REF")
                self.assertIsNone(mc.glenoid_center_error_mm)
                self.assertTrue(mc.scapula_mesh_generated)
                self.assertTrue(mc.humerus_mesh_generated)

        # Missing planning_spec yields NOT_COMPUTABLE for A/T/E optimization impact
        for ac in run_res.ate_cases:
            self.assertEqual(ac.planning_impact_status, "NOT_COMPUTABLE")

        # Report serialization & non-overwrite guard
        report = build_benchmark_report(
            run_res,
            configuration_sensitivity=(
                ConfigurationSensitivityEntry(
                    config_label="bone_hu_300",
                    config_params={"bone_hu_threshold": 300},
                    n_cases_total=2,
                    n_cases_executed=2,
                    scapula_mean_dice=cl_agg.scapula.dice.mean,
                    humerus_mean_dice=cl_agg.humerus.dice.mean,
                    scapula_mean_hd95_mm=cl_agg.scapula.hd95_mm.mean,
                    humerus_mean_hd95_mm=cl_agg.humerus.hd95_mm.mean,
                    empty_mask_case_count=0,
                ),
            ),
        )
        parsed = json.loads(report.to_json())
        self.assertFalse(parsed["clinically_validated"])
        self.assertEqual(parsed["cohort_type"], "SYNTHETIC_PHANTOM")
        md_text = report.to_markdown()
        self.assertIn("Segmentation Model Comparison", md_text)
        self.assertIn("Downstream Morphometry Error Propagation", md_text)
        self.assertIn("Limitations, Missing Data, Failures & Exclusions", md_text)

        with tempfile.TemporaryDirectory() as tmp_dir:
            jp, mp = write_benchmark_report_files(report, tmp_dir, stem="p3_bench")
            self.assertTrue(os.path.isfile(jp))
            self.assertTrue(os.path.isfile(mp))
            with self.assertRaises(FileExistsError):
                write_benchmark_report_files(report, tmp_dir, stem="p3_bench", overwrite=False)

    def test_downstream_morphometry_and_ate_error_propagation_from_shifted_masks(self) -> None:
        ph = build_synthetic_shoulder_ct_phantom(
            research_case_id="P3_PROP_01",
            shape=(24, 28, 28),
            spacing_mm=(2.0, 2.0, 2.0),
            rotate_deg=20.0,
        )
        base_adapter = ClassicalThresholdSegmentationAdapter()
        pre = PreprocessConfig()
        from research.ct_segmentation import preprocess_ct_volume

        pre_vol = preprocess_ct_volume(ph.volume, pre)
        ref_pred = base_adapter.segment(pre_vol)
        expert_bundle = _phantom_to_expert_bundle(
            ph,
            "P3_PROP_01",
            ref_pred.get_mask(AnatomicalStructure.GLENOID_REGION),  # type: ignore[arg-type]
            ref_pred.get_mask(AnatomicalStructure.HUMERAL_HEAD),  # type: ignore[arg-type]
        )

        shifted_method = RegisteredSegmentationMethod(
            method_key="shifted_hu_cc",
            adapter=_ShiftedClassicalAdapter(base_adapter, shift_y=1, shift_x=1),
        )
        clean_method = RegisteredSegmentationMethod(
            method_key="classical_hu_cc",
            adapter=base_adapter,
        )
        case = BenchmarkInputCase(
            research_case_id="P3_PROP_01",
            cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
            volume=ph.volume,
            reference_masks=ph.reference_masks,
            reference_annotation_source=ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM,
            expert_bundle=expert_bundle,
            ate_planning_spec=_sample_ate_planning_spec(),
        )
        res = run_comparative_benchmark([case], methods=[clean_method, shifted_method])

        morph_by_m = {m.method_key: m for m in res.morphometry_cases}
        ate_by_m = {a.method_key: a for a in res.ate_cases}

        clean_m = morph_by_m["classical_hu_cc"]
        shift_m = morph_by_m["shifted_hu_cc"]
        self.assertEqual(clean_m.status, "EVALUATED")
        self.assertEqual(shift_m.status, "EVALUATED")
        # Shifted segmentation must measurably propagate larger center errors than unshifted baseline
        assert shift_m.glenoid_center_error_mm is not None and clean_m.glenoid_center_error_mm is not None
        assert shift_m.humeral_center_error_mm is not None and clean_m.humeral_center_error_mm is not None
        self.assertGreater(shift_m.glenoid_center_error_mm, clean_m.glenoid_center_error_mm + 1.0)
        self.assertGreater(shift_m.humeral_center_error_mm, 1.0)
        self.assertIsNotNone(shift_m.subluxation_diff_pct)

        # A/T/E impact analysis ran cleanly with explicit planning spec
        ate_shift = ate_by_m["shifted_hu_cc"]
        self.assertEqual(ate_shift.planning_impact_status, "COMPUTED_SYNTHETIC_EXPERIMENT")
        self.assertFalse(ate_shift.clinically_validated)
        self.assertIsNotNone(ate_shift.selected_pose_translation_delta_mm)
        self.assertGreater(ate_shift.selected_pose_translation_delta_mm or 0.0, 1.0)
        self.assertIsNotNone(ate_shift.robust_region_jaccard_ref_vs_pred)

        # Missing expert bundle test explicitly checks direct call
        nc_res = evaluate_case_morphometry_propagation(
            research_case_id="P3_NO_EXP",
            cohort_type=BenchmarkCohortType.EXPERT_REFERENCE,
            method_key="classical_hu_cc",
            execution_status=ExecutionStatus.EXECUTED,
            volume=ph.volume,
            prediction=ref_pred,
            expert_bundle=None,
        )
        self.assertEqual(nc_res.status, "NOT_AVAILABLE_NO_EXPERT_REF")
        self.assertEqual(nc_res.not_computable_count, 7)

    def test_gpu_workflow_license_gate_and_artifact_verification(self) -> None:
        # Non-commercial subtask rejected for commercial workflows
        with self.assertRaises(BenchmarkValidationError):
            build_totalsegmentator_gpu_workflow(task="appendicular_bones", commercial_use=True)

        plan = build_totalsegmentator_gpu_workflow(task="total", commercial_use=True)
        self.assertTrue(plan.commercial_use_permitted)
        self.assertIn("TotalSegmentator -i input_deidentified_ct.nii.gz", plan.to_markdown())

        with tempfile.TemporaryDirectory() as tmp_dir:
            art_file = os.path.join(tmp_dir, "pred_mask.nii.gz")
            payload = b"dummy-deidentified-nifti-mask-payload"
            with open(art_file, "wb") as f:
                f.write(payload)
            digest = hashlib.sha256(payload).hexdigest()

            manifest = {
                "research_case_id": "GPU_CASE_001",
                "method_key": "totalsegmentator_total",
                "task_or_architecture": "total",
                "license_id": "CC BY 4.0",
                "coordinate_system": "DICOM_LPS",
                "length_unit": "mm",
                "unit_verified": True,
                "ras_to_lps_verified": True,
                "checkpoint_sha256": "external_totalsegmentator_weights_unverified",
                "relative_mask_artifact_path": "gpu_exports/GPU_CASE_001/pred_mask.nii.gz",
                "artifact_file_sha256": digest,
                "device_used": "cuda:0",
                "label_map": {"scapula_right": "scapula"},
                "reproducibility_seed": 20261203,
            }
            ok = verify_returned_gpu_artifact(manifest, local_artifact_path=art_file)
            self.assertTrue(ok.verified)
            self.assertEqual(ok.computed_artifact_sha256, digest)

            # Corrupt SHA-256 or missing RAS->LPS check fails cleanly
            bad_manifest = dict(manifest, artifact_file_sha256="f" * 64)
            bad = verify_returned_gpu_artifact(bad_manifest, local_artifact_path=art_file)
            self.assertFalse(bad.verified)

            bad_ras = dict(manifest, ras_to_lps_verified=False)
            self.assertFalse(verify_returned_gpu_artifact(bad_ras).verified)

    def test_model_failure_coordinate_mismatch_and_paired_report(self) -> None:
        base_adapter = ClassicalThresholdSegmentationAdapter()
        methods = (
            RegisteredSegmentationMethod(method_key="classical_hu_cc", adapter=base_adapter),
            RegisteredSegmentationMethod(
                method_key="shifted_hu_cc",
                adapter=_ShiftedClassicalAdapter(base_adapter, shift_y=1, shift_x=1),
            ),
            RegisteredSegmentationMethod(method_key="crashing_model", adapter=_CrashingModelAdapter()),
            RegisteredSegmentationMethod(method_key="coord_mismatch_model", adapter=_CoordinateMismatchAdapter()),
        )

        # Build 5 small phantoms so paired bootstrap CIs are computable end-to-end
        cases = []
        for idx in range(5):
            cid = f"P3_PAIR_{idx:02d}"
            ph = build_synthetic_shoulder_ct_phantom(
                research_case_id=cid,
                shape=(20, 24, 24),
                spacing_mm=(2.0, 2.0, 2.0),
                rotate_deg=5.0 * idx,
            )
            cases.append(
                BenchmarkInputCase(
                    research_case_id=cid,
                    cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
                    volume=ph.volume,
                    reference_masks=ph.reference_masks,
                    reference_annotation_source=ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM,
                )
            )

        res = run_comparative_benchmark(cases, methods=methods)
        crash_agg = res.method_aggregates["crashing_model"]
        mismatch_agg = res.method_aggregates["coord_mismatch_model"]
        self.assertEqual(crash_agg.n_cases_total, 5)
        self.assertEqual(crash_agg.n_cases_executed, 0)
        self.assertEqual(crash_agg.n_cases_failed_or_skipped, 5)
        self.assertAlmostEqual(crash_agg.failure_or_exclusion_rate, 1.0, places=6)

        self.assertEqual(mismatch_agg.n_cases_total, 5)
        self.assertEqual(mismatch_agg.n_cases_executed, 0)
        self.assertEqual(mismatch_agg.n_cases_failed_or_skipped, 5)
        mismatch_rec = next(r for r in res.records if r.segmentation_method == "coord_mismatch_model")
        self.assertEqual(mismatch_rec.execution_status, ExecutionStatus.FAILED)
        self.assertIn("Coordinate mismatch", mismatch_rec.failure_reason or "")

        report = build_benchmark_report(res, bootstrap_seed=1234)
        self.assertGreaterEqual(len(report.paired_comparisons), 1)
        scap_dice_pair = next(
            p
            for p in report.paired_comparisons
            if p.metric_name == "scapula_dice" and p.method_a == "shifted_hu_cc"
        )
        self.assertEqual(scap_dice_pair.n_paired_valid, 5)
        self.assertTrue(scap_dice_pair.bootstrap_mean_ci.ci_computable)
        self.assertLess(scap_dice_pair.mean_diff or 0.0, -0.05)


if __name__ == "__main__":
    unittest.main()
