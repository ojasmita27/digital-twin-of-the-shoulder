"""
Configuration contracts for ShoulderTwin P4 3D CT segmentation training.

Design rationale documented in TRAINING_PROTOCOL.md:
- Primary training engine: MONAI 3D `SegResNet` (or `DynUNet`) with explicit transfer-learning /
  fine-tuning checkpoint verification, foreground-balanced 3D patch sampling, AMP mixed precision,
  and deterministic epoch resume tailored to Kaggle T4/P100 16 GB VRAM session budgets.
- Secondary exporter/runner: `nnU-Net v2` (`Dataset801_ShoulderCT` conversion + CLI orchestration).
- Enforces scratch-training guard on small cohorts (`n_train_patients < 20` requires explicit
  justification or an eligible pretrained checkpoint).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import math
from typing import Any, Dict, Optional, Tuple

from research.ct_segmentation import COORDINATE_SYSTEM, LENGTH_UNIT


class TrainingConfigError(ValueError):
    """Raised when P4 training hyperparameters, physical normalization, or safety guards are invalid."""


class TrainingFramework(str, Enum):
    MONAI_SEGRESNET = "monai_segresnet"
    MONAI_UNET = "monai_unet"
    NNUNET_V2 = "nnunet_v2"


@dataclass(frozen=True)
class IntensityNormalizationConfig:
    """CT Hounsfield Unit windowing and intensity scaling contract."""

    clip_min_hu: float = -200.0
    clip_max_hu: float = 1500.0
    scaling_mode: str = "linear_0_1"  # linear_0_1 | zscore_clipped
    zscore_mean_hu: Optional[float] = None
    zscore_std_hu: Optional[float] = None

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.clip_min_hu)
            or not math.isfinite(self.clip_max_hu)
            or self.clip_min_hu >= self.clip_max_hu
        ):
            raise TrainingConfigError("clip_min_hu must be strictly less than clip_max_hu.")
        if self.scaling_mode not in ("linear_0_1", "zscore_clipped"):
            raise TrainingConfigError("scaling_mode must be 'linear_0_1' or 'zscore_clipped'.")
        if self.scaling_mode == "zscore_clipped":
            if self.zscore_mean_hu is None or self.zscore_std_hu is None or self.zscore_std_hu <= 0.0:
                raise TrainingConfigError("zscore_clipped requires finite positive zscore_std_hu and zscore_mean_hu.")


@dataclass(frozen=True)
class SpatialNormalizationConfig:
    """Target physical orientation & isotropic voxel spacing contract."""

    coordinate_system: str = COORDINATE_SYSTEM
    length_unit: str = LENGTH_UNIT
    target_spacing_mm: Tuple[float, float, float] = (1.5, 1.5, 1.5)
    min_axis_size: int = 32

    def __post_init__(self) -> None:
        if self.coordinate_system != COORDINATE_SYSTEM or self.length_unit != LENGTH_UNIT:
            raise TrainingConfigError("SpatialNormalizationConfig must target canonical DICOM_LPS / mm.")
        if len(self.target_spacing_mm) != 3 or any(
            not math.isfinite(s) or s <= 0.0 for s in self.target_spacing_mm
        ):
            raise TrainingConfigError("target_spacing_mm must contain 3 positive finite millimetre values.")
        if isinstance(self.min_axis_size, bool) or self.min_axis_size < 16:
            raise TrainingConfigError("min_axis_size must be an integer >= 16.")


@dataclass(frozen=True)
class PatchSamplingConfig:
    """GPU VRAM-aware 3D patch dimensions and foreground-balanced sampling settings."""

    patch_size_zyx: Tuple[int, int, int] = (96, 96, 96)
    samples_per_volume: int = 2
    positive_to_negative_ratio: float = 2.0
    batch_size: int = 2
    num_workers: int = 2

    def __post_init__(self) -> None:
        if len(self.patch_size_zyx) != 3 or any(isinstance(v, bool) or v < 16 or v % 8 != 0 for v in self.patch_size_zyx):
            raise TrainingConfigError("patch_size_zyx entries must be integers >= 16 and divisible by 8.")
        if isinstance(self.samples_per_volume, bool) or self.samples_per_volume < 1:
            raise TrainingConfigError("samples_per_volume must be >= 1.")
        if not math.isfinite(self.positive_to_negative_ratio) or self.positive_to_negative_ratio < 0.0:
            raise TrainingConfigError("positive_to_negative_ratio must be >= 0.")
        if isinstance(self.batch_size, bool) or self.batch_size < 1:
            raise TrainingConfigError("batch_size must be >= 1.")


@dataclass(frozen=True)
class AugmentationConfig:
    """Anatomically plausible spatial & mild CT intensity augmentation parameters (forbids unsafe LR flips)."""

    allow_lr_flip: bool = False
    rotation_range_deg: Tuple[float, float, float] = (10.0, 10.0, 12.0)
    scale_range: Tuple[float, float] = (0.90, 1.10)
    spatial_aug_prob: float = 0.35
    intensity_shift_hu_fraction: float = 0.08
    intensity_scale_range: Tuple[float, float] = (0.92, 1.08)
    gaussian_noise_std: float = 0.03
    intensity_aug_prob: float = 0.30

    def __post_init__(self) -> None:
        if self.allow_lr_flip:
            raise TrainingConfigError(
                "allow_lr_flip=True is disabled to prevent silent left/right anatomical laterality confusion."
            )
        if not (0.0 <= self.spatial_aug_prob <= 1.0) or not (0.0 <= self.intensity_aug_prob <= 1.0):
            raise TrainingConfigError("Augmentation probabilities must be in [0, 1].")
        if self.scale_range[0] <= 0.0 or self.scale_range[0] > self.scale_range[1]:
            raise TrainingConfigError("Invalid scale_range.")


@dataclass(frozen=True)
class OptimizerSchedulerConfig:
    """Optimizer, mixed precision, epoch schedule, and early stopping policy."""

    learning_rate: float = 2e-4
    weight_decay: float = 1e-5
    max_epochs: int = 80
    val_interval_epochs: int = 2
    early_stopping_patience_evals: int = 12
    use_amp: bool = True
    deterministic_cudnn: bool = True

    def __post_init__(self) -> None:
        if self.learning_rate <= 0.0 or self.weight_decay < 0.0:
            raise TrainingConfigError("learning_rate must be > 0 and weight_decay >= 0.")
        if self.max_epochs < 1 or self.val_interval_epochs < 1:
            raise TrainingConfigError("max_epochs and val_interval_epochs must be >= 1.")


@dataclass(frozen=True)
class ShoulderTrainingConfig:
    """Complete reproducible configuration contract for one P4 training run."""

    experiment_name: str
    framework: TrainingFramework = TrainingFramework.MONAI_SEGRESNET
    dataset_key: str = "totalsegmentator_v2"
    dataset_version: str = "2.0.1"
    include_clavicle: bool = False
    seed: int = 20261205
    is_smoke_test: bool = False
    pretrained_checkpoint_path: Optional[str] = None
    pretrained_checkpoint_sha256: Optional[str] = None
    pretrained_license_id: Optional[str] = None
    allow_scratch_justification: Optional[str] = None
    spatial: SpatialNormalizationConfig = field(default_factory=SpatialNormalizationConfig)
    intensity: IntensityNormalizationConfig = field(default_factory=IntensityNormalizationConfig)
    patch_sampling: PatchSamplingConfig = field(default_factory=PatchSamplingConfig)
    augmentation: AugmentationConfig = field(default_factory=AugmentationConfig)
    optimizer: OptimizerSchedulerConfig = field(default_factory=OptimizerSchedulerConfig)

    def __post_init__(self) -> None:
        if not self.experiment_name or not self.experiment_name.strip():
            raise TrainingConfigError("experiment_name must be non-empty.")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise TrainingConfigError("seed must be an integer.")
        if self.pretrained_checkpoint_path is not None and not self.pretrained_checkpoint_sha256:
            raise TrainingConfigError(
                "pretrained_checkpoint_path requires expected pretrained_checkpoint_sha256 verification."
            )

    @property
    def num_classes(self) -> int:
        # 0: background, 1: scapula, 2: humerus (, 3: clavicle)
        return 4 if self.include_clavicle else 3

    @property
    def class_label_map(self) -> Dict[int, str]:
        base = {0: "background", 1: "scapula", 2: "humerus"}
        if self.include_clavicle:
            base[3] = "clavicle"
        return base

    def validate_for_cohort_size(self, n_train_patients: int, *, n_clavicle_scans: int = 0) -> None:
        """Reject tiny-cohort scratch training without justification and reject unsupported clavicle head."""
        if self.include_clavicle and n_clavicle_scans < 5 and not self.is_smoke_test:
            raise TrainingConfigError(
                f"include_clavicle=True requires >= 5 labelled clavicle training scans (found {n_clavicle_scans})."
            )
        if (
            not self.is_smoke_test
            and n_train_patients < 20
            and self.pretrained_checkpoint_path is None
            and not self.allow_scratch_justification
        ):
            raise TrainingConfigError(
                f"Refusing random-init scratch training on tiny cohort (n_train_patients={n_train_patients} < 20) "
                "without either a verified pretrained checkpoint or an explicit `allow_scratch_justification`."
            )

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["framework"] = self.framework.value
        d["num_classes"] = self.num_classes
        d["class_label_map"] = self.class_label_map
        return d

    @classmethod
    def smoke_test_preset(cls, *, dataset_key: str = "totalsegmentator_v2") -> "ShoulderTrainingConfig":
        return cls(
            experiment_name="p4_smoke_test_2epochs",
            framework=TrainingFramework.MONAI_SEGRESNET,
            dataset_key=dataset_key,
            include_clavicle=False,
            is_smoke_test=True,
            allow_scratch_justification="2-epoch pipeline verification smoke test only; NOT a trained model.",
            patch_sampling=PatchSamplingConfig(patch_size_zyx=(64, 64, 64), samples_per_volume=1, batch_size=1),
            optimizer=OptimizerSchedulerConfig(max_epochs=2, val_interval_epochs=1, early_stopping_patience_evals=2),
        )
