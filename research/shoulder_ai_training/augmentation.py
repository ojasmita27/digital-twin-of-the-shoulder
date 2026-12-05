"""
Anatomically plausible spatial & mild intensity CT augmentations.

Design safeguards:
- Strictly enforces `allow_lr_flip=False` so left/right scapular and humeral laterality is NEVER
  silently inverted without anatomical label remapping.
- Builds reproducible MONAI Compose transforms when `monai` is available in GPU runtime, and
  exposes exact transform manifests locally in pure Python 3.11.
"""

from __future__ import annotations

import importlib.util
import math
from typing import Any, Dict, List

from research.ct_segmentation import OptionalDependencyError

from .training_config import AugmentationConfig, ShoulderTrainingConfig


def describe_augmentation_pipeline(cfg: ShoulderTrainingConfig) -> Dict[str, Any]:
    """Return a deterministic audit summary of train/val transform parameters."""
    aug = cfg.augmentation
    return {
        "coordinate_system": cfg.spatial.coordinate_system,
        "target_spacing_mm": list(cfg.spatial.target_spacing_mm),
        "allow_lr_flip": aug.allow_lr_flip,
        "rotation_range_deg": list(aug.rotation_range_deg),
        "scale_range": list(aug.scale_range),
        "spatial_aug_prob": aug.spatial_aug_prob,
        "intensity_clip_hu": [cfg.intensity.clip_min_hu, cfg.intensity.clip_max_hu],
        "intensity_scaling_mode": cfg.intensity.scaling_mode,
        "intensity_shift_hu_fraction": aug.intensity_shift_hu_fraction,
        "intensity_scale_range": list(aug.intensity_scale_range),
        "gaussian_noise_std": aug.gaussian_noise_std,
        "intensity_aug_prob": aug.intensity_aug_prob,
        "patch_size_zyx": list(cfg.patch_sampling.patch_size_zyx),
    }


def build_monai_train_and_val_transforms(cfg: ShoulderTrainingConfig) -> tuple[Any, Any]:
    """
    Construct MONAI dictionary transforms for training and validation.
    Explicitly converts images/labels to canonical LPS orientation via MONAI `Orientationd(axcodes='LPS')`
    and resamples in physical millimetres before patch extraction.
    """
    if importlib.util.find_spec("monai") is None:
        raise OptionalDependencyError(
            "MONAI transform construction requires `monai` installed in the Kaggle/GPU environment."
        )
    from monai.transforms import (
        Compose,
        EnsureChannelFirstd,
        EnsureTyped,
        LoadImaged,
        Orientationd,
        RandAffined,
        RandCropByPosNegLabeld,
        RandGaussianNoised,
        RandScaleIntensityd,
        RandShiftIntensityd,
        ScaleIntensityRanged,
        Spacingd,
        SpatialPadd,
    )

    aug: AugmentationConfig = cfg.augmentation
    rot_rad = tuple(math.radians(d) for d in aug.rotation_range_deg)
    patch = cfg.patch_sampling.patch_size_zyx

    base_pre: List[Any] = [
        LoadImaged(keys=["image", "label"]),
        EnsureChannelFirstd(keys=["image", "label"]),
        Orientationd(keys=["image", "label"], axcodes="LPS"),
        Spacingd(
            keys=["image", "label"],
            pixdim=cfg.spatial.target_spacing_mm,
            mode=("bilinear", "nearest"),
        ),
        ScaleIntensityRanged(
            keys=["image"],
            a_min=cfg.intensity.clip_min_hu,
            a_max=cfg.intensity.clip_max_hu,
            b_min=0.0,
            b_max=1.0,
            clip=True,
        ),
        SpatialPadd(keys=["image", "label"], spatial_size=patch),
    ]

    train_tfms = Compose(
        base_pre
        + [
            RandCropByPosNegLabeld(
                keys=["image", "label"],
                label_key="label",
                spatial_size=patch,
                pos=cfg.patch_sampling.positive_to_negative_ratio,
                neg=1.0,
                num_samples=cfg.patch_sampling.samples_per_volume,
                image_key="image",
                image_threshold=0.0,
            ),
            RandAffined(
                keys=["image", "label"],
                prob=aug.spatial_aug_prob,
                rotate_range=rot_rad,
                scale_range=(
                    (aug.scale_range[0] - 1.0, aug.scale_range[1] - 1.0),
                    (aug.scale_range[0] - 1.0, aug.scale_range[1] - 1.0),
                    (aug.scale_range[0] - 1.0, aug.scale_range[1] - 1.0),
                ),
                mode=("bilinear", "nearest"),
                padding_mode="border",
            ),
            RandShiftIntensityd(
                keys=["image"],
                offsets=aug.intensity_shift_hu_fraction,
                prob=aug.intensity_aug_prob,
            ),
            RandScaleIntensityd(
                keys=["image"],
                factors=(aug.intensity_scale_range[0] - 1.0, aug.intensity_scale_range[1] - 1.0),
                prob=aug.intensity_aug_prob,
            ),
            RandGaussianNoised(
                keys=["image"],
                prob=aug.intensity_aug_prob,
                mean=0.0,
                std=aug.gaussian_noise_std,
            ),
            EnsureTyped(keys=["image", "label"]),
        ]
    )

    val_tfms = Compose(base_pre + [EnsureTyped(keys=["image", "label"])])
    return train_tfms, val_tfms
