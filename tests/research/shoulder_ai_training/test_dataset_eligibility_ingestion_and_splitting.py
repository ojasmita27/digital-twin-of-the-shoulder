"""Tests for P4 dataset registry, eligibility gates, ingestion QC, RAS/LPS geometry, and leakage-free splitting."""

from __future__ import annotations

from dataclasses import replace
import importlib.util
import json
import os
import tempfile
import unittest

from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    CTSegmentationError,
    CTVolume,
    CompactInt16Volume,
    CompactMask3D,
    VolumeProvenance,
)
from research.shoulder_ai_training import (
    AnnotationProvenance,
    CandidateScanInput,
    DatasetEligibilityError,
    DatasetEligibilityStatus,
    IngestionValidationError,
    PatientSplitAssignment,
    SemanticLabel,
    SplitLeakageError,
    SplitManifest,
    SplitName,
    ValidationCheckpointTracker,
    VolumetricFormat,
    assert_no_patient_split_leakage,
    assert_provenance_not_mixed,
    create_patient_kfold_cv,
    create_patient_level_split,
    default_dataset_registry,
    evaluate_dataset_eligibility,
    guard_split_access,
    ingest_and_qc_cohort,
    lps_affine_to_ras_affine,
    map_source_label_ids,
    parse_affine_lps_geometry,
    ras_affine_to_lps_affine,
    require_eligible_dataset,
    write_dataset_manifest,
    write_split_manifest,
)
from research.shoulder_ai_training.dataset_manifest import compute_volume_sha256


def _make_vol(case_id: str, seed_val: int = 100, shape: tuple[int, int, int] = (10, 10, 10)) -> CTVolume:
    buf = CompactInt16Volume(shape)
    for z in range(2, min(8, shape[0])):
        for y in range(2, 6):
            for x in range(2, 6):
                buf.set(z, y, x, 400 + seed_val + z + y + x)
    return CTVolume(
        data=buf,
        spacing_mm=(2.0, 1.5, 1.5),
        origin_lps_mm=(-50.0, -40.0, 10.0),
        row_direction_lps=(1.0, 0.0, 0.0),
        col_direction_lps=(0.0, 1.0, 0.0),
        normal_direction_lps=(0.0, 0.0, 1.0),
        provenance=VolumeProvenance(research_case_id=case_id, source_format="nifti"),
    )


def _make_box_mask(shape: tuple[int, int, int], bounds: tuple[int, int, int, int, int, int]) -> CompactMask3D:
    z0, z1, y0, y1, x0, x1 = bounds
    m = CompactMask3D(shape)
    for z in range(z0, z1):
        for y in range(y0, y1):
            for x in range(x0, x1):
                m.set(z, y, x, 1)
    return m


class DatasetEligibilityIngestionAndSplittingTests(unittest.TestCase):
    def test_dataset_registry_honest_eligibility_and_license_gates(self) -> None:
        reg = default_dataset_registry()
        self.assertIn("medshoulder", reg)
        self.assertIn("totalsegmentator_v2", reg)
        self.assertIn("henninger_utah_shoulder_stl", reg)

        # MedShoulder must be ACCESS_UNAVAILABLE locally (no fabricated download)
        med_rep = evaluate_dataset_eligibility(reg["medshoulder"])
        self.assertEqual(med_rep.status, DatasetEligibilityStatus.ACCESS_UNAVAILABLE)
        self.assertFalse(med_rep.eligible_for_metadata_planning)
        self.assertFalse(med_rep.ready_for_local_training)

        # Henninger STL collection must NEVER pass as a 3D CT segmentation cohort
        stl_rep = evaluate_dataset_eligibility(reg["henninger_utah_shoulder_stl"])
        self.assertEqual(stl_rep.status, DatasetEligibilityStatus.LABELS_INSUFFICIENT)
        self.assertFalse(stl_rep.eligible_for_metadata_planning)

        # TotalSegmentator v2 is CC BY 4.0 eligible upstream, but not downloaded locally (0 subjects)
        ts_rep = evaluate_dataset_eligibility(reg["totalsegmentator_v2"])
        self.assertEqual(ts_rep.status, DatasetEligibilityStatus.VERIFIED_ELIGIBLE)
        self.assertTrue(ts_rep.eligible_for_metadata_planning)
        self.assertFalse(ts_rep.ready_for_local_training)
        self.assertFalse(ts_rep.is_independent_expert_gt)

        with self.assertRaises(DatasetEligibilityError):
            require_eligible_dataset(reg["totalsegmentator_v2"], require_downloaded=True)

        # Model-assisted reference cannot silently impersonate independent expert GT
        ts_strict = evaluate_dataset_eligibility(reg["totalsegmentator_v2"], require_independent_expert_gt=True)
        self.assertEqual(ts_strict.status, DatasetEligibilityStatus.VERIFIED_RESTRICTED)
        self.assertFalse(ts_strict.eligible_for_metadata_planning)

        # Commercial gate rejects non-commercial license
        nc_rec = replace(reg["totalsegmentator_v2"], commercial_use_permitted=False)
        nc_rep = evaluate_dataset_eligibility(nc_rec, require_commercial_use=True)
        self.assertEqual(nc_rep.status, DatasetEligibilityStatus.VERIFIED_RESTRICTED)

        # Provenance mixing forbidden
        with self.assertRaises(DatasetEligibilityError):
            assert_provenance_not_mixed([reg["medshoulder"], reg["totalsegmentator_v2"]])

    def test_label_mapping_and_qc_exclusions_and_manifest_persistence(self) -> None:
        # Unknown label ID must raise fail-closed
        with self.assertRaises(IngestionValidationError):
            map_source_label_ids([0, 1, 2, 99], {1: SemanticLabel.SCAPULA, 2: SemanticLabel.HUMERUS})
        resolved = map_source_label_ids([0, 71, 69], {71: SemanticLabel.SCAPULA, 69: SemanticLabel.HUMERUS})
        self.assertEqual(resolved[71], SemanticLabel.SCAPULA)

        shape = (10, 10, 10)
        scap = _make_box_mask(shape, (2, 5, 2, 5, 2, 5))
        hum = _make_box_mask(shape, (2, 5, 6, 9, 6, 9))

        v1 = _make_vol("SCAN_OK_1", seed_val=10)
        v2 = _make_vol("SCAN_OK_2", seed_val=20)
        v_dup = _make_vol("SCAN_DUP", seed_val=10)  # identical voxel content to v1 -> duplicate scan!
        v_short = _make_vol("SCAN_SHORT", seed_val=30, shape=(4, 10, 10))
        with self.assertRaises(CTSegmentationError):
            CTVolume(
                data=v1.data.copy(),
                spacing_mm=v1.spacing_mm,
                origin_lps_mm=v1.origin_lps_mm,
                row_direction_lps=v1.row_direction_lps,
                col_direction_lps=v1.col_direction_lps,
                normal_direction_lps=v1.normal_direction_lps,
                coordinate_system="RAS",
                provenance=VolumeProvenance(research_case_id="SCAN_RAS", source_format="nifti"),
            )

        candidates = [
            CandidateScanInput(
                patient_id="PAT_01",
                scan_id="SCAN_OK_1",
                volume=v1,
                class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
                laterality="right",
                ras_to_lps_converted=True,
            ),
            CandidateScanInput(
                patient_id="PAT_02",
                scan_id="SCAN_OK_2",
                volume=v2,
                class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
                laterality="left",
                ras_to_lps_converted=True,
            ),
            CandidateScanInput(
                patient_id="PAT_03",
                scan_id="SCAN_DUP",
                volume=v_dup,
                class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
            ),
            CandidateScanInput(
                patient_id="PAT_04",
                scan_id="SCAN_UNKNOWN_LBL",
                volume=v2,
                class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
                unknown_label_ids_found=(999,),
            ),
            CandidateScanInput(
                patient_id="PAT_05",
                scan_id="SCAN_EMPTY_HUM",
                volume=_make_vol("SCAN_EMPTY_HUM", seed_val=40),
                class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: CompactMask3D(shape)},
            ),
            CandidateScanInput(
                patient_id="PAT_06",
                scan_id="SCAN_SHORT",
                volume=v_short,
                class_masks={
                    SemanticLabel.SCAPULA: _make_box_mask((4, 10, 10), (1, 3, 2, 5, 2, 5)),
                    SemanticLabel.HUMERUS: _make_box_mask((4, 10, 10), (1, 3, 6, 9, 6, 9)),
                },
            ),
            CandidateScanInput(
                patient_id="PAT_07",
                scan_id="SCAN_GRID_MISMATCH",
                volume=_make_vol("SCAN_GRID_MISMATCH", seed_val=50),
                class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
                geometry_mask_specs={
                    SemanticLabel.SCAPULA: (shape, (9.9, 1.5, 1.5), v2.origin_lps_mm, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0))
                },
            ),
            CandidateScanInput(
                patient_id="PAT_08",
                scan_id="SCAN_UNREADABLE",
                volume=None,
                class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
            ),
        ]

        manifest = ingest_and_qc_cohort(
            candidates,
            dataset_key="unit_test_cohort",
            source_version="1.0",
            license_id="cc-by-4.0",
            annotation_provenance=AnnotationProvenance.MODEL_ASSISTED_REFINED_REFERENCE,
            eligibility_status=DatasetEligibilityStatus.VERIFIED_ELIGIBLE,
        )
        self.assertEqual(manifest.summary.n_scans_inspected, 8)
        self.assertEqual(manifest.summary.n_scans_accepted, 2)
        self.assertEqual(manifest.summary.n_scans_excluded, 6)
        reasons = {e.reason_code for e in manifest.exclusion_log}
        self.assertIn("DUPLICATE_SCAN_CONTENT", reasons)
        self.assertIn("UNKNOWN_LABEL_IDS", reasons)
        self.assertIn("EMPTY_TARGET_MASK", reasons)
        self.assertIn("MISSING_OR_INSUFFICIENT_SLICES", reasons)
        self.assertIn("IMAGE_MASK_GRID_MISMATCH", reasons)
        self.assertIn("UNREADABLE_OR_TRUNCATED_VOLUME", reasons)

        # Truncated/corrupt file SHA-256 rejected explicitly
        with tempfile.TemporaryDirectory() as tmp_dir:
            dummy_img = os.path.join(tmp_dir, "scan.nii.gz")
            with open(dummy_img, "wb") as f:
                f.write(b"truncated-bytes")
            trunc_manifest = ingest_and_qc_cohort(
                [
                    CandidateScanInput(
                        patient_id="PAT_T",
                        scan_id="SCAN_TRUNC",
                        volume=v1,
                        class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
                        image_path=dummy_img,
                        declared_file_sha256="a" * 64,
                    )
                ],
                dataset_key="trunc",
                source_version="1.0",
                license_id="cc-by-4.0",
                annotation_provenance=AnnotationProvenance.MODEL_ASSISTED_REFINED_REFERENCE,
                eligibility_status=DatasetEligibilityStatus.VERIFIED_ELIGIBLE,
            )
            self.assertEqual(trunc_manifest.summary.n_scans_accepted, 0)
            self.assertEqual(trunc_manifest.exclusion_log[0].reason_code, "CHECKSUM_MISMATCH_OR_TRUNCATED_DOWNLOAD")

            # Write manifest & enforce non-overwrite guard
            mpath = write_dataset_manifest(manifest, os.path.join(tmp_dir, "dataset_manifest.json"))
            self.assertTrue(os.path.isfile(mpath))
            with open(mpath, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertEqual(loaded["summary"]["n_scans_accepted"], 2)
            with self.assertRaises(FileExistsError):
                write_dataset_manifest(manifest, mpath, overwrite=False)

    def test_ras_to_lps_affine_roundtrip_and_zero_spacing_rejection(self) -> None:
        aff_ras = [
            [1.5, 0.0, 0.0, -100.0],
            [0.0, 1.5, 0.0, -80.0],
            [0.0, 0.0, 2.5, 40.0],
            [0.0, 0.0, 0.0, 1.0],
        ]
        aff_lps = ras_affine_to_lps_affine(aff_ras)
        self.assertEqual(aff_lps[0][3], 100.0)
        self.assertEqual(aff_lps[1][3], 80.0)
        self.assertEqual(aff_lps[2][3], 40.0)
        self.assertEqual(lps_affine_to_ras_affine(aff_lps)[0][0], 1.5)

        sp, orig, rdir, cdir, ndir = parse_affine_lps_geometry(aff_ras, source_coordinate_system="RAS")
        self.assertEqual(sp, (2.5, 1.5, 1.5))
        self.assertEqual(orig, (100.0, 80.0, 40.0))
        self.assertEqual(cdir, (-1.0, 0.0, 0.0))
        self.assertEqual(rdir, (0.0, -1.0, 0.0))
        self.assertEqual(ndir, (0.0, 0.0, 1.0))

        with self.assertRaises(CTSegmentationError):
            parse_affine_lps_geometry(aff_ras, source_coordinate_system="UNKNOWN_FRAME")
        bad_zero = [[0.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
        with self.assertRaises(CTSegmentationError):
            parse_affine_lps_geometry(bad_zero, source_coordinate_system="RAS")

    def test_patient_level_split_leakage_guards_and_kfold_cv(self) -> None:
        shape = (10, 10, 10)
        scap = _make_box_mask(shape, (2, 5, 2, 5, 2, 5))
        hum = _make_box_mask(shape, (2, 5, 6, 9, 6, 9))

        cands = []
        # 12 patients; patients 0 and 1 each have BOTH left and right scans (2 scans per patient)
        seed_ctr = 1
        for pid_idx in range(12):
            pid = f"PAT_{pid_idx:03d}"
            sides = ("left", "right") if pid_idx < 2 else ("right",)
            for side in sides:
                v = _make_vol(f"{pid}_{side}", seed_val=seed_ctr * 11)
                seed_ctr += 1
                cands.append(
                    CandidateScanInput(
                        patient_id=pid,
                        scan_id=f"{pid}_{side}",
                        volume=v,
                        class_masks={SemanticLabel.SCAPULA: scap, SemanticLabel.HUMERUS: hum},
                        laterality=side,
                        pathology_group=("oa" if pid_idx % 2 == 0 else "healthy"),
                    )
                )

        manifest = ingest_and_qc_cohort(
            cands,
            dataset_key="split_test",
            source_version="1.0",
            license_id="cc-by-4.0",
            annotation_provenance=AnnotationProvenance.MODEL_ASSISTED_REFINED_REFERENCE,
            eligibility_status=DatasetEligibilityStatus.VERIFIED_ELIGIBLE,
        )
        sp1 = create_patient_level_split(manifest, seed=77)
        sp2 = create_patient_level_split(manifest, seed=77)
        self.assertEqual(sp1.manifest_sha256, sp2.manifest_sha256)
        assert_no_patient_split_leakage(sp1)

        # Multi-scan patients stay entirely in one split
        assign_map = {a.patient_id: a.split for a in sp1.assignments}
        pat0_scans = [s for s in manifest.accepted_scans if s.patient_id == "PAT_000"]
        self.assertEqual(len(pat0_scans), 2)
        self.assertEqual({assign_map[s.patient_id] for s in pat0_scans}, {assign_map["PAT_000"]})

        # Small cohort warning emitted cleanly when n_patients < 20
        self.assertIsNotNone(sp1.small_cohort_warning)

        # Held-out TEST split misuse rejected
        with self.assertRaises(SplitLeakageError):
            guard_split_access(SplitName.TEST, purpose="checkpoint_selection")
        with self.assertRaises(SplitLeakageError):
            sp1.scans_for_split(manifest, SplitName.TEST, purpose="hyperparameter_tuning")
        test_scans = sp1.scans_for_split(manifest, SplitName.TEST, purpose="final_evaluation")
        self.assertGreaterEqual(len(test_scans), 1)

        # ValidationCheckpointTracker blocks test metric updates
        tracker = ValidationCheckpointTracker(patience_evals=3)
        with self.assertRaises(Exception):
            tracker.update(epoch=1, val_mean_dice=0.8, split_source="test")

        # Synthetic image-hash leakage caught explicitly
        train_a = next(a for a in sp1.assignments if a.split == SplitName.TRAIN)
        test_a = next(a for a in sp1.assignments if a.split == SplitName.TEST)
        leaky_manifest = SplitManifest(
            dataset_key=sp1.dataset_key,
            seed=sp1.seed,
            ratios=sp1.ratios,
            assignments=(
                train_a,
                replace(test_a, image_sha256s=train_a.image_sha256s),
            ),
            distributions=sp1.distributions,
            small_cohort_warning=sp1.small_cohort_warning,
            manifest_sha256="leaky",
        )
        with self.assertRaises(SplitLeakageError):
            assert_no_patient_split_leakage(leaky_manifest)

        # K-fold CV keeps held-out test untouched across all folds
        cv = create_patient_kfold_cv(manifest, n_folds=3, seed=77)
        self.assertEqual(len(cv.folds), 3)
        for fold in cv.folds:
            assert_no_patient_split_leakage(fold)
            fold_test_pids = tuple(sorted(a.patient_id for a in fold.assignments if a.split == SplitName.TEST))
            self.assertEqual(fold_test_pids, cv.held_out_test_patients)

        with tempfile.TemporaryDirectory() as tmp_dir:
            sp_path = write_split_manifest(sp1, os.path.join(tmp_dir, "split.json"))
            self.assertTrue(os.path.isfile(sp_path))

    @unittest.skipUnless(
        bool(os.environ.get("SHOULDERTWIN_TOTALSEG_DIR"))
        and all(importlib.util.find_spec(p) is not None for p in ("nibabel", "numpy")),
        "SKIPPED_REQUIRES_DATASET: Requires downloaded TotalSegmentator directory (SHOULDERTWIN_TOTALSEG_DIR) + nibabel/numpy.",
    )
    def test_real_totalsegmentator_directory_ingestion(self) -> None:
        from research.shoulder_ai_training import TotalSegmentatorDatasetAdapter

        root = os.environ["SHOULDERTWIN_TOTALSEG_DIR"]
        rec = default_dataset_registry()["totalsegmentator_v2"]
        manifest = TotalSegmentatorDatasetAdapter(rec).ingest_from_directory(root, max_cases=2)
        self.assertGreaterEqual(manifest.summary.n_scans_inspected, 1)


if __name__ == "__main__":
    unittest.main()
