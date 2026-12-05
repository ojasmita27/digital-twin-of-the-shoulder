"""
Primary P4 MONAI 3D training entrypoint orchestrating dataset eligibility, split guards,
small-cohort scratch guards, and GPU training execution.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .checkpoint_manager import ModelProvenanceManifest
from .data_splitting import SplitManifest, SplitName, assert_no_patient_split_leakage
from .dataset_eligibility import require_eligible_dataset
from .dataset_manifest import DatasetManifest, IngestedScanRecord
from .dataset_registry import DatasetSourceRecord, default_dataset_registry
from .training_config import ShoulderTrainingConfig
from .training_loop import execute_monai_training_loop
from .training_metrics import TrainingHistory


@dataclass(frozen=True)
class PreparedTrainingInputs:
    train_items: Tuple[Dict[str, Any], ...]
    val_items: Tuple[Dict[str, Any], ...]
    n_train_patients: int
    n_val_patients: int
    n_clavicle_train_scans: int


def _prepare_composite_mask_items(
    records: Tuple[IngestedScanRecord, ...],
    output_label_dir: str,
    *,
    include_clavicle: bool,
) -> List[Dict[str, Any]]:
    """
    Build per-scan multi-class label NIfTI files (0=bg, 1=scapula, 2=humerus, 3=clavicle) from
    binary TotalSegmentator masks or single multi-class NIfTI labels for MONAI training.
    """
    items: List[Dict[str, Any]] = []
    os.makedirs(output_label_dir, exist_ok=True)
    for rec in records:
        if "multi_class" in rec.mask_paths:
            items.append({"image": rec.image_path, "label": rec.mask_paths["multi_class"], "scan_id": rec.scan_id})
            continue
        # Combine separate bone masks cleanly on first pass in GPU environment
        out_lbl = os.path.join(output_label_dir, f"{rec.scan_id}_multiclass.nii.gz")
        if not os.path.isfile(out_lbl):
            import nibabel as nib
            import numpy as np

            ref_img = nib.load(rec.image_path)
            combo = np.zeros(ref_img.shape, dtype=np.uint8)
            for idx, name in ((1, "scapula"), (2, "humerus"), (3, "clavicle")):
                if idx == 3 and not include_clavicle:
                    continue
                p = rec.mask_paths.get(name)
                if p and os.path.isfile(p):
                    m = np.asarray(nib.load(p).dataobj) > 0
                    combo[m] = idx
            nib.save(nib.Nifti1Image(combo, ref_img.affine, ref_img.header), out_lbl)
        items.append({"image": rec.image_path, "label": out_lbl, "scan_id": rec.scan_id})
    return items


def prepare_training_splits(
    *,
    config: ShoulderTrainingConfig,
    source_record: DatasetSourceRecord,
    dataset_manifest: DatasetManifest,
    split_manifest: SplitManifest,
) -> PreparedTrainingInputs:
    """
    Enforce eligibility, leakage, cohort-size scratch guard, and validation-only split rules
    before invoking GPU tensor execution. Never accesses `SplitName.TEST`.
    """
    require_eligible_dataset(source_record, require_downloaded=True)
    assert_no_patient_split_leakage(split_manifest)

    train_scans = split_manifest.scans_for_split(dataset_manifest, SplitName.TRAIN, purpose="training")
    val_scans = split_manifest.scans_for_split(dataset_manifest, SplitName.VAL, purpose="early_stopping")
    n_train_patients = len({s.patient_id for s in train_scans})
    n_val_patients = len({s.patient_id for s in val_scans})
    n_clav = sum(
        1 for s in train_scans if any(cs.semantic_class == "clavicle" and cs.voxel_count > 0 for cs in s.class_stats)
    )
    config.validate_for_cohort_size(n_train_patients, n_clavicle_scans=n_clav)

    train_meta = tuple({"image": s.image_path, "mask_paths": s.mask_paths, "scan_id": s.scan_id} for s in train_scans)
    val_meta = tuple({"image": s.image_path, "mask_paths": s.mask_paths, "scan_id": s.scan_id} for s in val_scans)
    return PreparedTrainingInputs(
        train_items=train_meta,
        val_items=val_meta,
        n_train_patients=n_train_patients,
        n_val_patients=n_val_patients,
        n_clavicle_train_scans=n_clav,
    )


def run_monai_training_pipeline(
    *,
    config: ShoulderTrainingConfig,
    source_record: DatasetSourceRecord,
    dataset_manifest: DatasetManifest,
    split_manifest: SplitManifest,
    output_dir: str,
    resume_checkpoint_path: Optional[str] = None,
) -> Tuple[TrainingHistory, Optional[ModelProvenanceManifest]]:
    """End-to-end gated MONAI training pipeline entrypoint."""
    prepare_training_splits(
        config=config,
        source_record=source_record,
        dataset_manifest=dataset_manifest,
        split_manifest=split_manifest,
    )
    train_scans = split_manifest.scans_for_split(dataset_manifest, SplitName.TRAIN, purpose="training")
    val_scans = split_manifest.scans_for_split(dataset_manifest, SplitName.VAL, purpose="early_stopping")
    lbl_cache_dir = os.path.join(output_dir, "multiclass_labels_cache")
    train_items = _prepare_composite_mask_items(train_scans, lbl_cache_dir, include_clavicle=config.include_clavicle)
    val_items = _prepare_composite_mask_items(val_scans, lbl_cache_dir, include_clavicle=config.include_clavicle)

    return execute_monai_training_loop(
        config=config,
        dataset_manifest=dataset_manifest,
        split_manifest=split_manifest,
        output_dir=output_dir,
        train_items=train_items,
        val_items=val_items,
        resume_checkpoint_path=resume_checkpoint_path,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="ShoulderTwin P4 MONAI 3D CT Training CLI")
    parser.add_argument("--dataset-key", default="totalsegmentator_v2")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()

    reg = default_dataset_registry()
    if args.dataset_key not in reg:
        raise SystemExit(f"Unknown dataset key: {args.dataset_key}")
    rec = reg[args.dataset_key]
    cfg = ShoulderTrainingConfig.smoke_test_preset(dataset_key=args.dataset_key) if args.smoke_test else ShoulderTrainingConfig(
        experiment_name=f"p4_{args.dataset_key}_segresnet",
        dataset_key=args.dataset_key,
        dataset_version=rec.version,
    )
    print(json.dumps({"config": cfg.to_dict(), "dataset_status": rec.eligibility_decision.value}, indent=2))


if __name__ == "__main__":
    main()
