"""
Optional nnU-Net v2 bridge and execution runner for `Dataset801_ShoulderCT`.

Architectural rationale:
- `train_monai.py` (`SegResNet`) is primary on Kaggle due to bounded 16 GB VRAM memory, fast
  epoch-level checkpoint resumption under 9h Kaggle timeouts, and native compatibility with P2's
  `MonaiSegmentationAdapter`.
- This module exports leakage-free `nnUNet_raw` metadata/splits and invokes `nnUNetv2_plan_and_preprocess`
  / `nnUNetv2_train` only when `nnunetv2` is installed in an isolated GPU environment.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
from typing import Optional

from research.ct_segmentation import OptionalDependencyError

from .data_splitting import SplitManifest, assert_no_patient_split_leakage
from .dataset_conversion import export_nnunet_dataset_v2
from .dataset_eligibility import require_eligible_dataset
from .dataset_manifest import DatasetManifest
from .dataset_registry import DatasetSourceRecord


def is_nnunetv2_available() -> bool:
    return importlib.util.find_spec("nnunetv2") is not None


def run_nnunet_training_pipeline(
    *,
    source_record: DatasetSourceRecord,
    dataset_manifest: DatasetManifest,
    split_manifest: SplitManifest,
    nnunet_raw_dir: str,
    dataset_id: int = 801,
    configuration: str = "3d_fullres",
    fold: int = 0,
    include_clavicle: bool = False,
    dry_run: bool = True,
) -> str:
    """
    Prepare nnU-Net v2 dataset metadata/splits and optionally run planning + training.
    Raises `OptionalDependencyError` if executed with `dry_run=False` when `nnunetv2` is absent.
    """
    require_eligible_dataset(source_record, require_downloaded=(not dry_run))
    assert_no_patient_split_leakage(split_manifest)
    ds_folder = export_nnunet_dataset_v2(
        dataset_manifest,
        split_manifest,
        nnunet_raw_dir,
        dataset_id=dataset_id,
        include_clavicle=include_clavicle,
        overwrite=True,
    )
    if dry_run:
        return ds_folder

    if not is_nnunetv2_available():
        raise OptionalDependencyError(
            "nnunetv2 is not installed. Run inside the Kaggle/GPU environment with environment_lock.txt."
        )

    env = dict(os.environ)
    env.setdefault("nnUNet_raw", nnunet_raw_dir)
    subprocess.run(["nnUNetv2_plan_and_preprocess", "-d", str(dataset_id), "--verify_dataset_integrity"], env=env, check=True)
    subprocess.run(["nnUNetv2_train", str(dataset_id), configuration, str(fold), "--npz"], env=env, check=True)
    return ds_folder
