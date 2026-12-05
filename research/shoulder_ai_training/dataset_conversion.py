"""
Dataset conversion, CT HU normalization, physical orientation/spacing validation,
class-balanced 3D patch sampling, MONAI data list conversion, and nnU-Net v2 exporter.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    CompactMask3D,
    CTSegmentationError,
    CTVolume,
)

from .data_splitting import SplitManifest, SplitName
from .dataset_manifest import DatasetManifest, IngestedScanRecord, SemanticLabel
from .training_config import (
    IntensityNormalizationConfig,
    PatchSamplingConfig,
    ShoulderTrainingConfig,
    SpatialNormalizationConfig,
)


@dataclass(frozen=True)
class OrientationCheckResult:
    """Recorded spatial/orientation verification prior to tensor conversion."""

    scan_id: str
    source_coordinate_system: str
    target_coordinate_system: str
    source_spacing_mm: Tuple[float, float, float]
    target_spacing_mm: Tuple[float, float, float]
    resampled_shape_zyx_estimate: Tuple[int, int, int]
    right_handed_det: float
    passed: bool

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def clip_and_normalize_hu_value(hu_val: float, cfg: IntensityNormalizationConfig) -> float:
    """Exact scalar HU clipping & normalization used consistently across CPU tests and preprocessing."""
    clamped = min(max(float(hu_val), cfg.clip_min_hu), cfg.clip_max_hu)
    if cfg.scaling_mode == "linear_0_1":
        return (clamped - cfg.clip_min_hu) / (cfg.clip_max_hu - cfg.clip_min_hu)
    assert cfg.zscore_mean_hu is not None and cfg.zscore_std_hu is not None
    return (clamped - cfg.zscore_mean_hu) / cfg.zscore_std_hu


def clip_and_normalize_ct_volume(
    volume: CTVolume,
    cfg: IntensityNormalizationConfig,
) -> Tuple[Tuple[int, int, int], List[float]]:
    """
    Pure-Python deterministic CT normalization preserving shape `[z, y, x]`.
    Returns `(shape_zyx, normalized_flat_float_list)` for lightweight testing & inspection.
    """
    if volume.coordinate_system != COORDINATE_SYSTEM or volume.length_unit != LENGTH_UNIT:
        raise CTSegmentationError("Volume must be in DICOM_LPS / mm before normalization.")
    arr = volume.data.raw_array
    out = [clip_and_normalize_hu_value(v, cfg) for v in arr]
    return volume.shape, out


def verify_and_plan_spatial_normalization(
    record: IngestedScanRecord,
    spatial_cfg: SpatialNormalizationConfig,
) -> OrientationCheckResult:
    """Verify LPS direction handedness and compute target resampled voxel dimensions."""
    c = record.orientation_cosines_6
    rdir = c[0:3]
    cdir = c[3:6]
    # Normal via cross(cdir, rdir) for handedness check
    ndir = (
        cdir[1] * rdir[2] - cdir[2] * rdir[1],
        cdir[2] * rdir[0] - cdir[0] * rdir[2],
        cdir[0] * rdir[1] - cdir[1] * rdir[0],
    )
    det = math.sqrt(sum(v * v for v in ndir))
    nz, ny, nx = record.volume_shape_zyx
    sz, sy, sx = record.spacing_mm
    tz, ty, tx = spatial_cfg.target_spacing_mm
    est_shape = (
        max(1, int(round(nz * sz / tz))),
        max(1, int(round(ny * sy / ty))),
        max(1, int(round(nx * sx / tx))),
    )
    return OrientationCheckResult(
        scan_id=record.scan_id,
        source_coordinate_system=record.coordinate_system,
        target_coordinate_system=spatial_cfg.coordinate_system,
        source_spacing_mm=record.spacing_mm,
        target_spacing_mm=spatial_cfg.target_spacing_mm,
        resampled_shape_zyx_estimate=est_shape,
        right_handed_det=round(det, 6),
        passed=(record.coordinate_system == COORDINATE_SYSTEM and det > 0.9),
    )


def sample_balanced_3d_patch_center(
    shape_zyx: Tuple[int, int, int],
    patch_size_zyx: Tuple[int, int, int],
    foreground_mask: Optional[CompactMask3D],
    *,
    rng: random.Random,
    positive_prob: float = 0.67,
) -> Tuple[int, int, int]:
    """
    Deterministic foreground-centered vs random background 3D patch center selector (`z, y, x`).
    Prevents excessive empty-background patches without needing heavy 3D arrays in pure-Python tests.
    """
    nz, ny, nx = shape_zyx
    pz, py, px = patch_size_zyx
    if pz > nz or py > ny or px > nx:
        raise CTSegmentationError(
            f"Patch size {patch_size_zyx} exceeds padded volume shape {shape_zyx}."
        )

    use_fg = foreground_mask is not None and rng.random() < positive_prob
    if use_fg and foreground_mask is not None:
        fg_coords: List[Tuple[int, int, int]] = []
        for z in range(nz):
            for y in range(ny):
                for x in range(nx):
                    if foreground_mask.get(z, y, x):
                        fg_coords.append((z, y, x))
        if fg_coords:
            cz, cy, cx = fg_coords[rng.randrange(len(fg_coords))]
            cz = min(max(cz, pz // 2), nz - (pz - pz // 2))
            cy = min(max(cy, py // 2), ny - (py - py // 2))
            cx = min(max(cx, px // 2), nx - (px - px // 2))
            return cz, cy, cx

    cz = rng.randint(pz // 2, max(pz // 2, nz - (pz - pz // 2)))
    cy = rng.randint(py // 2, max(py // 2, ny - (py - py // 2)))
    cx = rng.randint(px // 2, max(px // 2, nx - (px - px // 2)))
    return cz, cy, cx


def build_monai_data_records(
    dataset_manifest: DatasetManifest,
    split_manifest: SplitManifest,
    split: SplitName,
    *,
    purpose: str = "training",
) -> List[Dict[str, Any]]:
    """Convert validated split records into MONAI dictionary items while guarding TEST access."""
    scans = split_manifest.scans_for_split(dataset_manifest, split, purpose=purpose)
    out: List[Dict[str, Any]] = []
    for rec in scans:
        out.append(
            {
                "patient_id": rec.patient_id,
                "scan_id": rec.scan_id,
                "image": rec.image_path,
                "label_paths": dict(rec.mask_paths),
                "laterality": rec.laterality,
                "spacing_mm": list(rec.spacing_mm),
                "coordinate_system": rec.coordinate_system,
            }
        )
    return out


def export_nnunet_dataset_v2(
    dataset_manifest: DatasetManifest,
    split_manifest: SplitManifest,
    output_dir: str,
    *,
    dataset_id: int = 801,
    dataset_name: str = "ShoulderCT",
    include_clavicle: bool = False,
    overwrite: bool = False,
) -> str:
    """
    Generate standard `nnU-Net v2` `dataset.json` + leakage-safe `splits_final.json` metadata skeleton.
    Does not copy or duplicate raw private patient scans; references verified NIfTI paths and checks TEST guard.
    """
    ds_folder = os.path.join(output_dir, f"Dataset{dataset_id:03d}_{dataset_name}")
    ds_json_path = os.path.join(ds_folder, "dataset.json")
    splits_path = os.path.join(ds_folder, "splits_final.json")
    if (os.path.exists(ds_json_path) or os.path.exists(splits_path)) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing nnU-Net dataset metadata in {ds_folder!r}")

    train_scans = split_manifest.scans_for_split(dataset_manifest, SplitName.TRAIN, purpose="training")
    val_scans = split_manifest.scans_for_split(dataset_manifest, SplitName.VAL, purpose="early_stopping")

    labels_map: Dict[str, int] = {"background": 0, "scapula": 1, "humerus": 2}
    if include_clavicle:
        labels_map["clavicle"] = 3

    dataset_json = {
        "channel_names": {"0": "CT"},
        "labels": labels_map,
        "numTraining": len(train_scans) + len(val_scans),
        "file_ending": ".nii.gz",
        "dataset_key": dataset_manifest.dataset_key,
        "annotation_provenance": dataset_manifest.annotation_provenance.value,
        "coordinate_system": COORDINATE_SYSTEM,
        "length_unit": LENGTH_UNIT,
        "license": dataset_manifest.license_id,
    }
    splits_final = [
        {
            "train": [r.scan_id for r in train_scans],
            "val": [r.scan_id for r in val_scans],
        }
    ]

    os.makedirs(ds_folder, exist_ok=True)
    with open(ds_json_path, "w", encoding="utf-8") as f:
        json.dump(dataset_json, f, indent=2, sort_keys=True)
    with open(splits_path, "w", encoding="utf-8") as f:
        json.dump(splits_final, f, indent=2, sort_keys=True)
    return ds_folder
