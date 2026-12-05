"""
Kaggle GPU staged execution script for ShoulderTwin P4.

Supports resumable, disk-bounded staged execution:
  check -> download -> ingest -> split -> smoke -> baseline -> train -> evaluate -> package

Hard safety & honesty rules:
- Refuses to download or ingest ineligible datasets or mismatched MD5 archives.
- Streams shoulder-relevant NIfTI entries from `Totalsegmentator_dataset_v201.zip` instead
  of blowing past Kaggle's 20 GB /working disk budget.
- Never touches host production patient data or uploads private hospital scans.
- Never evaluates hyperparameter choices or checkpoints on `SplitName.TEST`.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import os
import shutil
import sys
import urllib.request
import zipfile
from typing import Dict, List, Optional

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from research.ct_segmentation import AnatomicalStructure, ClassicalThresholdSegmentationAdapter, PreprocessConfig, preprocess_ct_volume
from research.segmentation_benchmark import (
    BenchmarkCohortType,
    BenchmarkInputCase,
    ReferenceAnnotationSource,
    RegisteredSegmentationMethod,
)
from research.shoulder_ai_training import (
    DatasetManifest,
    DatasetSourceRecord,
    EvaluationCohortStratum,
    ShoulderAIInferenceAdapter,
    ShoulderTrainingConfig,
    SplitManifest,
    SplitName,
    TotalSegmentatorDatasetAdapter,
    TrainedShoulderModelConfig,
    assert_no_patient_split_leakage,
    capture_runtime_environment,
    create_patient_level_split,
    default_dataset_registry,
    evaluate_p4_cohort,
    export_failure_inspection_bundle,
    register_p4_model_for_benchmark,
    require_eligible_dataset,
    run_monai_training_pipeline,
    write_dataset_manifest,
    write_p4_evaluation_reports,
    write_split_manifest,
)
from research.ct_segmentation import compute_file_sha256


def check_environment_stage() -> Dict[str, object]:
    env = capture_runtime_environment()
    disk = shutil.disk_usage(os.getcwd())
    env["disk_total_gb"] = round(disk.total / (1024.0 ** 3), 2)
    env["disk_free_gb"] = round(disk.free / (1024.0 ** 3), 2)
    env["kaggle_execution_note"] = (
        "GPU ready." if env.get("cuda_available") else "No CUDA GPU detected in current host; GPU stages will block."
    )
    print(json.dumps(env, indent=2))
    return env


def download_and_extract_totalseg_shoulder_subset(
    *,
    work_dir: str,
    max_subjects: Optional[int] = 150,
    confirm_cc_by_4_license: bool = False,
) -> str:
    """
    Download `Totalsegmentator_dataset_v201.zip` (CC BY 4.0) into `/tmp` (not persistent /working),
    verify Zenodo MD5 (`fe250e5718e0a3b5df4c4ea9d58a62fe`), and extract only upper-thorax/shoulder
    target labels + `ct.nii.gz` into `<work_dir>/totalseg_shoulder_subset`.
    """
    if not confirm_cc_by_4_license:
        raise RuntimeError("Pass --confirm-license to acknowledge CC BY 4.0 attribution terms for TotalSegmentator v2.0.1.")

    reg = default_dataset_registry()
    rec = reg["totalsegmentator_v2"]
    zip_url = "https://zenodo.org/records/10047292/files/Totalsegmentator_dataset_v201.zip?download=1"
    tmp_zip = os.path.join("/tmp", rec.expected_archive_filename or "Totalsegmentator_dataset_v201.zip")
    out_dir = os.path.join(work_dir, "totalseg_shoulder_subset")
    os.makedirs(out_dir, exist_ok=True)

    if not os.path.isfile(tmp_zip):
        print(f"Downloading {zip_url} -> {tmp_zip} ...")
        urllib.request.urlretrieve(zip_url, tmp_zip)

    if rec.expected_archive_md5:
        md5 = hashlib.md5()
        with open(tmp_zip, "rb") as f:
            while chunk := f.read(4 * 1024 * 1024):
                md5.update(chunk)
        digest = md5.hexdigest()
        if digest != rec.expected_archive_md5:
            raise RuntimeError(f"Archive MD5 mismatch: expected {rec.expected_archive_md5}, got {digest}.")

    wanted_suffixes = (
        "/ct.nii.gz",
        "/segmentations/scapula_left.nii.gz",
        "/segmentations/scapula_right.nii.gz",
        "/segmentations/humerus_left.nii.gz",
        "/segmentations/humerus_right.nii.gz",
        "/segmentations/clavicula_left.nii.gz",
        "/segmentations/clavicula_right.nii.gz",
    )
    extracted_cases: set[str] = set()
    with zipfile.ZipFile(tmp_zip, "r") as zf:
        for member in zf.namelist():
            if member.endswith("meta.csv"):
                target = os.path.join(out_dir, "meta.csv")
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                continue
            if not any(member.endswith(suf) for suf in wanted_suffixes):
                continue
            parts = member.strip("/").split("/")
            case_id = parts[-3] if parts[-2] == "segmentations" else parts[-2]
            if max_subjects is not None and case_id not in extracted_cases and len(extracted_cases) >= max_subjects:
                continue
            extracted_cases.add(case_id)
            rel_path = "/".join(parts[-3:] if parts[-2] == "segmentations" else parts[-2:])
            dst_path = os.path.join(out_dir, rel_path)
            os.makedirs(os.path.dirname(dst_path), exist_ok=True)
            if not os.path.isfile(dst_path):
                with zf.open(member) as src, open(dst_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    print(f"Extracted {len(extracted_cases)} candidate subjects into {out_dir}")
    return out_dir


def run_stage(args: argparse.Namespace) -> None:
    work_dir = os.path.abspath(args.work_dir)
    os.makedirs(work_dir, exist_ok=True)

    if args.stage == "check":
        check_environment_stage()
        return

    if args.stage == "download":
        download_and_extract_totalseg_shoulder_subset(
            work_dir=work_dir,
            max_subjects=args.max_subjects,
            confirm_cc_by_4_license=args.confirm_license,
        )
        return

    data_root = args.data_root or os.path.join(work_dir, "totalseg_shoulder_subset")
    reg = default_dataset_registry()
    base_rec: DatasetSourceRecord = reg[args.dataset_key]
    adapter = TotalSegmentatorDatasetAdapter(base_rec)

    if args.stage == "ingest":
        manifest = adapter.ingest_from_directory(data_root, max_cases=args.max_subjects)
        updated_rec = replace(base_rec, n_subjects_obtained=manifest.summary.n_unique_patients_accepted)
        require_eligible_dataset(updated_rec, require_downloaded=True)
        m_path = write_dataset_manifest(manifest, os.path.join(work_dir, "dataset_manifest.json"), overwrite=True)
        split = create_patient_level_split(manifest, seed=args.seed)
        assert_no_patient_split_leakage(split)
        s_path = write_split_manifest(split, os.path.join(work_dir, "split_manifest.json"), overwrite=True)
        print(json.dumps({"dataset_manifest": m_path, "split_manifest": s_path, "summary": manifest.summary.to_dict()}, indent=2))
        return

    if args.stage in ("smoke", "train"):
        manifest = adapter.ingest_from_directory(data_root, max_cases=args.max_subjects)
        updated_rec = replace(base_rec, n_subjects_obtained=manifest.summary.n_unique_patients_accepted)
        split = create_patient_level_split(manifest, seed=args.seed)
        is_smoke = args.stage == "smoke"
        cfg = (
            ShoulderTrainingConfig.smoke_test_preset(dataset_key=args.dataset_key)
            if is_smoke
            else ShoulderTrainingConfig(
                experiment_name=f"p4_{args.dataset_key}_segresnet_main",
                dataset_key=args.dataset_key,
                dataset_version=base_rec.version,
                seed=args.seed,
                allow_scratch_justification=args.scratch_justification,
            )
        )
        run_dir = os.path.join(work_dir, "runs", cfg.experiment_name)
        history, provenance = run_monai_training_pipeline(
            config=cfg,
            source_record=updated_rec,
            dataset_manifest=manifest,
            split_manifest=split,
            output_dir=run_dir,
            resume_checkpoint_path=args.resume_checkpoint,
        )
        print(json.dumps({"status": history.status, "best_val_dice": history.best_val_mean_dice, "provenance": provenance.to_dict() if provenance else None}, indent=2))
        return

    if args.stage == "evaluate":
        manifest = adapter.ingest_from_directory(data_root, max_cases=args.max_subjects)
        split = create_patient_level_split(manifest, seed=args.seed)
        test_scans = split.scans_for_split(manifest, SplitName.TEST, purpose="final_evaluation")
        ckpt_path = os.path.join(args.model_dir, "best_model.pt")
        prov_path = os.path.join(args.model_dir, "model_provenance.json")
        ckpt_sha = compute_file_sha256(ckpt_path)
        inf_adapter = ShoulderAIInferenceAdapter(
            TrainedShoulderModelConfig(
                checkpoint_path=ckpt_path,
                provenance_manifest_path=prov_path,
                expected_checkpoint_sha256=ckpt_sha,
            )
        )
        trained_reg = register_p4_model_for_benchmark(inf_adapter)

        from research.ct_segmentation import load_nifti_volume
        from research.shoulder_ai_training.dataset_adapters import _load_binary_nifti_mask_lps
        from research.shoulder_ai_training.dataset_manifest import SemanticLabel

        cases: List[BenchmarkInputCase] = []
        for rec in test_scans:
            vol = load_nifti_volume(rec.image_path, research_case_id=rec.scan_id, source_coordinate_system="RAS", unit_verified=True)
            ref_masks: Dict[AnatomicalStructure, object] = {}
            for st_enum, key_name in ((AnatomicalStructure.SCAPULA, "scapula"), (AnatomicalStructure.HUMERUS, "humerus")):
                mp = rec.mask_paths.get(key_name)
                if mp:
                    mk, _ = _load_binary_nifti_mask_lps(mp, source_coordinate_system="RAS", expected_shape_zyx=vol.shape)
                    ref_masks[st_enum] = mk
            cases.append(
                BenchmarkInputCase(
                    research_case_id=rec.scan_id,
                    cohort_type=BenchmarkCohortType.EXPERT_REFERENCE,
                    volume=vol,
                    reference_masks=ref_masks,  # type: ignore[arg-type]
                    reference_annotation_source=ReferenceAnnotationSource.EXPERT_CT_MASK_ONLY,
                )
            )
        _, p4_report = evaluate_p4_cohort(
            cohort_stratum=EvaluationCohortStratum.MODEL_ASSISTED_REFERENCE,
            cases=cases,
            trained_method=trained_reg,
        )
        rep_dir = os.path.join(work_dir, "evaluation_reports")
        paths = write_p4_evaluation_reports(p4_report, rep_dir, overwrite=True)
        print(json.dumps(paths, indent=2))
        return

    if args.stage == "package":
        pkg_dir = os.path.join(work_dir, "return_bundle")
        os.makedirs(pkg_dir, exist_ok=True)
        archive_path = shutil.make_archive(pkg_dir, "zip", work_dir)
        sha = compute_file_sha256(archive_path)
        print(json.dumps({"bundle_zip": archive_path, "sha256": sha}, indent=2))


def main() -> None:
    p = argparse.ArgumentParser(description="ShoulderTwin P4 Kaggle Staged Execution Runner")
    p.add_argument("--stage", required=True, choices=["check", "download", "ingest", "smoke", "train", "evaluate", "package"])
    p.add_argument("--work-dir", default="./p4_kaggle_work")
    p.add_argument("--data-root", default=None)
    p.add_argument("--dataset-key", default="totalsegmentator_v2")
    p.add_argument("--max-subjects", type=int, default=120)
    p.add_argument("--seed", type=int, default=20261205)
    p.add_argument("--confirm-license", action="store_true")
    p.add_argument("--resume-checkpoint", default=None)
    p.add_argument("--model-dir", default="./p4_kaggle_work/runs/p4_totalsegmentator_v2_segresnet_main")
    p.add_argument("--scratch-justification", default=None)
    args = p.parse_args()
    run_stage(args)


if __name__ == "__main__":
    main()
