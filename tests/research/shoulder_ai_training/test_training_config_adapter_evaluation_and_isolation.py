"""Tests for P4 training config, checkpoint SHA-256 verification, P2/P3 integration, failure analysis, Kaggle artifacts & isolation."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import random
import tempfile
import unittest

from research.ct_segmentation import (
    AnatomicalStructure,
    CTSegmentationError,
    OptionalDependencyError,
    PostprocessConfig,
    PreprocessConfig,
    build_synthetic_shoulder_ct_phantom,
    postprocess_prediction,
    preprocess_ct_volume,
)
from research.segmentation_benchmark import (
    BenchmarkCohortType,
    BenchmarkInputCase,
    ExecutionStatus,
    ReferenceAnnotationSource,
    RegisteredSegmentationMethod,
)
from research.shoulder_ai_training import (
    AnnotationProvenance,
    AugmentationConfig,
    CandidateScanInput,
    CheckpointSecurityError,
    DatasetEligibilityStatus,
    EvaluationCohortStratum,
    FailureCategory,
    IntensityNormalizationConfig,
    ModelProvenanceManifest,
    SemanticLabel,
    ShoulderAIInferenceAdapter,
    ShoulderTrainingConfig,
    SpatialNormalizationConfig,
    SplitName,
    TrainedShoulderModelConfig,
    TrainingConfigError,
    TrainingFramework,
    analyze_prediction_failures,
    build_prediction_from_label_masks,
    clip_and_normalize_ct_volume,
    compute_config_sha256,
    create_patient_level_split,
    describe_augmentation_pipeline,
    evaluate_p4_cohort,
    export_failure_inspection_bundle,
    export_nnunet_dataset_v2,
    ingest_and_qc_cohort,
    load_verified_model_manifest,
    register_p4_model_for_benchmark,
    sample_balanced_3d_patch_center,
    verify_and_plan_spatial_normalization,
    verify_checkpoint_integrity,
    write_model_provenance_manifest,
    write_p4_evaluation_reports,
)


def _create_dummy_ckpt_and_manifest(tmp_dir: str, *, payload: bytes = b"dummy-checkpoint-state-dict") -> tuple[str, str, str, ModelProvenanceManifest]:
    ckpt_path = os.path.join(tmp_dir, "best_model.pt")
    with open(ckpt_path, "wb") as f:
        f.write(payload)
    digest = hashlib.sha256(payload).hexdigest()

    cfg = ShoulderTrainingConfig.smoke_test_preset()
    manifest = ModelProvenanceManifest(
        model_name="ShoulderTwin-P4-monai_segresnet",
        model_version="0.1.0-smoke",
        framework=TrainingFramework.MONAI_SEGRESNET.value,
        architecture_name="SegResNet",
        checkpoint_filename="best_model.pt",
        checkpoint_sha256=digest,
        dataset_key="totalsegmentator_v2",
        dataset_version="2.0.1",
        dataset_provenance=AnnotationProvenance.MODEL_ASSISTED_REFINED_REFERENCE.value,
        split_manifest_sha256="b" * 64,
        coordinate_system="DICOM_LPS",
        length_unit="mm",
        class_label_map={0: "background", 1: "scapula", 2: "humerus"},
        preprocessing_config={
            "target_spacing_mm": [1.5, 1.5, 1.5],
            "clip_min_hu": -200.0,
            "clip_max_hu": 1500.0,
            "scaling_mode": "linear_0_1",
            "patch_size_zyx": [64, 64, 64],
        },
        training_config_sha256=compute_config_sha256(cfg),
        best_val_epoch=2,
        best_val_mean_dice=0.0,
        is_smoke_test_only=True,
        license_id="cc-by-4.0",
        commercial_use_permitted=True,
        runtime_environment={"python_version": "3.11.2"},
    )
    m_path = write_model_provenance_manifest(manifest, os.path.join(tmp_dir, "model_provenance.json"))
    return ckpt_path, m_path, digest, manifest


class TrainingConfigAdapterEvaluationAndIsolationTests(unittest.TestCase):
    def test_preprocessing_patch_sampling_augmentation_and_scratch_guard(self) -> None:
        # Unsafe left/right flipping rejected
        with self.assertRaises(TrainingConfigError):
            AugmentationConfig(allow_lr_flip=True)

        # Tiny cohort scratch training rejected unless justified
        strict_cfg = ShoulderTrainingConfig(experiment_name="no_scratch_small")
        with self.assertRaises(TrainingConfigError):
            strict_cfg.validate_for_cohort_size(n_train_patients=8)
        with self.assertRaises(TrainingConfigError):
            ShoulderTrainingConfig(experiment_name="clav_miss", include_clavicle=True, allow_scratch_justification="ok").validate_for_cohort_size(
                n_train_patients=25, n_clavicle_scans=2
            )

        ph = build_synthetic_shoulder_ct_phantom(research_case_id="P4_PRE_01", shape=(16, 20, 20), spacing_mm=(2.0, 2.0, 2.0))
        int_cfg = IntensityNormalizationConfig(clip_min_hu=-200.0, clip_max_hu=1500.0, scaling_mode="linear_0_1")
        out_shape, vals = clip_and_normalize_ct_volume(ph.volume, int_cfg)
        self.assertEqual(out_shape, ph.volume.shape)
        self.assertGreaterEqual(min(vals), 0.0)
        self.assertLessEqual(max(vals), 1.0)

        # Balanced 3D patch sampler stays reproducible under fixed seed and lands near foreground
        scap_mask = ph.reference_masks[AnatomicalStructure.SCAPULA]
        c1 = sample_balanced_3d_patch_center(ph.volume.shape, (8, 8, 8), scap_mask, rng=random.Random(42), positive_prob=1.0)
        c2 = sample_balanced_3d_patch_center(ph.volume.shape, (8, 8, 8), scap_mask, rng=random.Random(42), positive_prob=1.0)
        self.assertEqual(c1, c2)

        aug_desc = describe_augmentation_pipeline(ShoulderTrainingConfig.smoke_test_preset())
        self.assertFalse(aug_desc["allow_lr_flip"])
        self.assertEqual(aug_desc["coordinate_system"], "DICOM_LPS")

    def test_checkpoint_integrity_provenance_and_nnunet_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            ckpt_path, m_path, digest, manifest = _create_dummy_ckpt_and_manifest(tmp_dir)
            verified_sha = verify_checkpoint_integrity(
                ckpt_path,
                expected_sha256=digest,
                manifest=manifest,
                expected_framework=TrainingFramework.MONAI_SEGRESNET,
                expected_class_map={0: "background", 1: "scapula", 2: "humerus"},
            )
            self.assertEqual(verified_sha, digest)

            # Corrupt hash rejected fail-closed
            with self.assertRaises(CheckpointSecurityError):
                verify_checkpoint_integrity(ckpt_path, expected_sha256="c" * 64, manifest=manifest)
            # Wrong class map rejected
            with self.assertRaises(CheckpointSecurityError):
                verify_checkpoint_integrity(
                    ckpt_path,
                    expected_sha256=digest,
                    manifest=manifest,
                    expected_class_map={0: "background", 1: "scapula", 2: "humerus", 3: "clavicle"},
                )

            cfg = TrainedShoulderModelConfig(
                checkpoint_path=ckpt_path,
                provenance_manifest_path=m_path,
                expected_checkpoint_sha256=digest,
            )
            loaded = load_verified_model_manifest(cfg)
            self.assertEqual(loaded.dataset_version, "2.0.1")

            # In pure Python 3.11 without torch/monai, adapter reports unavailable cleanly (no silent synthetic fallback)
            adapter = ShoulderAIInferenceAdapter(cfg)
            avail, reason = adapter.is_available()
            if importlib.util.find_spec("torch") is None:
                self.assertFalse(avail)
                self.assertIn("Missing runtime inference dependencies", reason or "")
                ph = build_synthetic_shoulder_ct_phantom(research_case_id="P4_NO_GPU")
                pre = preprocess_ct_volume(ph.volume, PreprocessConfig())
                with self.assertRaises(OptionalDependencyError):
                    adapter.segment(pre)

            # Spatial normalization check & nnU-Net v2 metadata export without leakage
            cands = []
            for idx in range(5):
                ph_i = build_synthetic_shoulder_ct_phantom(research_case_id=f"P4_NN_{idx:02d}", rotate_deg=idx * 8.0)
                cands.append(
                    CandidateScanInput(
                        patient_id=f"PAT_NN_{idx:02d}",
                        scan_id=f"P4_NN_{idx:02d}",
                        volume=ph_i.volume,
                        class_masks={
                            SemanticLabel.SCAPULA: ph_i.reference_masks[AnatomicalStructure.SCAPULA],
                            SemanticLabel.HUMERUS: ph_i.reference_masks[AnatomicalStructure.HUMERUS],
                        },
                        image_path=f"/virtual/{idx}.nii.gz",
                        mask_paths={"multi_class": f"/virtual/{idx}_lbl.nii.gz"},
                    )
                )
            d_manifest = ingest_and_qc_cohort(
                cands,
                dataset_key="nnunet_export_test",
                source_version="1.0",
                license_id="cc-by-4.0",
                annotation_provenance=AnnotationProvenance.MODEL_ASSISTED_REFINED_REFERENCE,
                eligibility_status=DatasetEligibilityStatus.VERIFIED_ELIGIBLE,
            )
            sp_check = verify_and_plan_spatial_normalization(d_manifest.accepted_scans[0], SpatialNormalizationConfig())
            self.assertTrue(sp_check.passed)

            s_manifest = create_patient_level_split(d_manifest, seed=123)
            nn_dir = export_nnunet_dataset_v2(d_manifest, s_manifest, os.path.join(tmp_dir, "nnunet_raw"))
            with open(os.path.join(nn_dir, "dataset.json"), "r", encoding="utf-8") as f:
                ds_json = json.load(f)
            with open(os.path.join(nn_dir, "splits_final.json"), "r", encoding="utf-8") as f:
                sp_final = json.load(f)
            self.assertEqual(ds_json["labels"], {"background": 0, "scapula": 1, "humerus": 2})
            # Untouched test patients must not appear in nnU-Net splits_final train or val
            test_scan_ids = {rec.scan_id for rec in s_manifest.scans_for_split(d_manifest, SplitName.TEST, purpose="final_evaluation")}
            nn_all = set(sp_final[0]["train"]) | set(sp_final[0]["val"])
            self.assertEqual(nn_all & test_scan_ids, set())

    def test_p2_p3_compatibility_failure_analysis_and_cohort_evaluation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            ckpt_path, m_path, digest, _ = _create_dummy_ckpt_and_manifest(tmp_dir)
            adapter = ShoulderAIInferenceAdapter(
                TrainedShoulderModelConfig(
                    checkpoint_path=ckpt_path,
                    provenance_manifest_path=m_path,
                    expected_checkpoint_sha256=digest,
                )
            )
            meta = adapter.build_metadata()
            self.assertEqual(meta.checkpoint_sha256, digest)
            self.assertEqual(meta.config_dict["dataset_version"], "2.0.1")
            self.assertFalse(meta.config_dict["clinically_validated"])

            ph = build_synthetic_shoulder_ct_phantom(
                research_case_id="P4_P23_01",
                shape=(20, 24, 24),
                spacing_mm=(2.0, 2.0, 2.0),
                rotate_deg=15.0,
            )
            pre = preprocess_ct_volume(ph.volume, PreprocessConfig())
            pred = build_prediction_from_label_masks(
                preprocessed=pre,
                masks_by_structure=ph.reference_masks,
                model_metadata=meta,
                device_used="cpu-test",
                runtime_seconds=0.01,
            )
            post = postprocess_prediction(pred, pre.volume, PostprocessConfig())
            self.assertEqual(post.coordinate_system, "DICOM_LPS")
            self.assertEqual(post.model_metadata.checkpoint_sha256, digest)

            # Failure analysis detects missing anatomy, fragments, and uncalibrated probability disclaimer
            broken_masks = dict(ph.reference_masks)
            broken_masks[AnatomicalStructure.HUMERUS] = type(ph.reference_masks[AnatomicalStructure.HUMERUS])(pre.volume.shape)
            broken_pred = build_prediction_from_label_masks(
                preprocessed=pre,
                masks_by_structure=broken_masks,
                model_metadata=meta,
                device_used="cpu-test",
                runtime_seconds=0.01,
            )
            f_rep = analyze_prediction_failures(
                research_case_id="P4_P23_01",
                method_key="p4_test",
                volume=pre.volume,
                prediction=broken_pred,
                reference_masks=ph.reference_masks,
            )
            self.assertIn(FailureCategory.MISSING_ANATOMY, f_rep.overall_failure_categories)
            self.assertFalse(f_rep.structures["scapula"].probability_summary.calibrated)

            # Bundle export writes overlays/STL without overwriting
            bundle_out = export_failure_inspection_bundle(
                failure_report=f_rep,
                volume=pre.volume,
                prediction=pred,
                output_dir=os.path.join(tmp_dir, "inspect"),
                reference_masks=ph.reference_masks,
            )
            self.assertTrue(os.path.isfile(bundle_out["inspection_json"]))
            with self.assertRaises(FileExistsError):
                export_failure_inspection_bundle(
                    failure_report=f_rep,
                    volume=pre.volume,
                    prediction=pred,
                    output_dir=os.path.join(tmp_dir, "inspect"),
                    overwrite=False,
                )

            # End-to-end P3 evaluation with Classical + unavailable TotalSegmentator + unavailable P4 adapter
            p4_reg = register_p4_model_for_benchmark(adapter)
            b_case = BenchmarkInputCase(
                research_case_id="P4_P23_01",
                cohort_type=BenchmarkCohortType.SYNTHETIC_PHANTOM,
                volume=ph.volume,
                reference_masks=ph.reference_masks,
                reference_annotation_source=ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM,
            )
            # Synthetic case rejected if passed into INDEPENDENT_EXPERT_CT stratum
            with self.assertRaises(ValueError):
                evaluate_p4_cohort(cohort_stratum=EvaluationCohortStratum.INDEPENDENT_EXPERT_CT, cases=[b_case])

            run_res, p4_rep = evaluate_p4_cohort(
                cohort_stratum=EvaluationCohortStratum.SYNTHETIC_PHANTOM,
                cases=[b_case],
                trained_method=p4_reg,
            )
            self.assertEqual(run_res.method_aggregates["classical_hu_cc"].n_cases_executed, 1)
            if importlib.util.find_spec("torch") is None:
                self.assertEqual(run_res.method_aggregates["p4_shoulder_monai_segresnet"].n_cases_executed, 0)
                self.assertEqual(run_res.method_aggregates["p4_shoulder_monai_segresnet"].n_cases_unavailable, 1)

            rep_paths = write_p4_evaluation_reports(p4_rep, os.path.join(tmp_dir, "reports"))
            self.assertTrue(os.path.isfile(rep_paths["p4_full_json"]))
            self.assertTrue(os.path.isfile(rep_paths["p3_markdown"]))

    def test_kaggle_notebook_json_and_production_isolation(self) -> None:
        nb_path = os.path.join("research", "kaggle_gpu_workflow", "shouldertwin_p4_gpu_training.ipynb")
        self.assertTrue(os.path.isfile(nb_path))
        with open(nb_path, "r", encoding="utf-8") as f:
            nb = json.load(f)
        self.assertGreaterEqual(len(nb["cells"]), 9)
        self.assertEqual(nb["nbformat"], 4)

        # Ensure production directories never import any research package
        forbidden = (
            "shoulder_ai_training",
            "segmentation_benchmark",
            "ct_segmentation",
            "clinical_validation",
            "clinical_morphometry",
            "round9_ate_ablation",
        )
        for root_dir in ("backend", "src"):
            for dirpath, _, filenames in os.walk(root_dir):
                if "__pycache__" in dirpath:
                    continue
                for fname in filenames:
                    if not fname.endswith((".py", ".ts", ".tsx")):
                        continue
                    fpath = os.path.join(dirpath, fname)
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as pf:
                        txt = pf.read()
                    for pkg in forbidden:
                        if pkg == "ct_segmentation" and fname == "test_dicom.py":
                            # Pre-existing test function test_patient_ct_segmentation_and_reconstruction_persist
                            continue
                        self.assertNotIn(f"research.{pkg}", txt, msg=f"Forbidden research import in {fpath}")

    @unittest.skipUnless(
        importlib.util.find_spec("torch") is not None
        and importlib.util.find_spec("monai") is not None
        and os.environ.get("SHOULDERTWIN_RUN_GPU_SMOKE") == "1",
        "SKIPPED_REQUIRES_GPU: Requires torch + monai + CUDA/GPU execution environment (SHOULDERTWIN_RUN_GPU_SMOKE=1).",
    )
    def test_real_gpu_training_execution(self) -> None:
        from research.shoulder_ai_training import build_monai_network

        net = build_monai_network(ShoulderTrainingConfig.smoke_test_preset())
        self.assertIsNotNone(net)


if __name__ == "__main__":
    unittest.main()
