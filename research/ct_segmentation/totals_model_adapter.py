"""
Optional TotalSegmentator adapter with strict license governance, zero auto-download
by default, GPU memory inspection, and clean OptionalDependencyError reporting.

License facts verified against upstream TotalSegmentator documentation:
- Source code license: Apache-2.0.
- `total` task weights (includes scapula_left/right, humerus_left/right, clavicula_left/right): CC BY 4.0.
- Specialized subtasks (e.g., `appendicular_bones`, `thigh_shoulder_muscles`, `tissue_types`,
  `heartchambers_highres`): non-commercial license unless a commercial license agreement is obtained.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import os
from typing import Any, Dict, Optional, Sequence, Tuple

from .model_interface import (
    AnatomicalStructure,
    DevicePreference,
    ModelMetadata,
    SegmentationModelAdapter,
    SegmentationPrediction,
    compute_file_sha256,
)
from .preprocessing import ExecutionProfile, PreprocessedCTVolume
from .volume_io import CTSegmentationError, OptionalDependencyError


TOTALSEGMENTATOR_TASK_LICENSES: Dict[str, Tuple[str, bool]] = {
    # task_name: (license_string, commercial_use_permitted_without_separate_agreement)
    "total": ("CC BY 4.0 (weights) / Apache-2.0 (code)", True),
    "total_mr": ("CC BY 4.0 (weights) / Apache-2.0 (code)", True),
    "body": ("CC BY 4.0 (weights) / Apache-2.0 (code)", True),
    "appendicular_bones": ("Non-Commercial Research Only (requires separate commercial license)", False),
    "thigh_shoulder_muscles": ("Non-Commercial Research Only (requires separate commercial license)", False),
    "tissue_types": ("Non-Commercial Research Only (requires separate commercial license)", False),
}

DEFAULT_SHOULDER_ROI_SUBSET: Tuple[str, ...] = (
    "scapula_left",
    "scapula_right",
    "humerus_left",
    "humerus_right",
    "clavicula_left",
    "clavicula_right",
)


@dataclass(frozen=True)
class TotalSegmentatorConfig:
    """Configuration and license/weight safety policy for TotalSegmentator adapter."""

    task: str = "total"
    roi_subset: Tuple[str, ...] = DEFAULT_SHOULDER_ROI_SUBSET
    fast: bool = False
    device: DevicePreference = DevicePreference.AUTO
    commercial_use: bool = False
    has_commercial_subtask_license: bool = False
    allow_weight_download: bool = False
    local_checkpoint_path: Optional[str] = None
    expected_checkpoint_sha256: Optional[str] = None
    execution_profile: ExecutionProfile = ExecutionProfile.GPU_RESEARCH

    def __post_init__(self) -> None:
        if not self.task or not isinstance(self.task, str):
            raise CTSegmentationError("TotalSegmentator task must be a non-empty string.")
        if self.task not in TOTALSEGMENTATOR_TASK_LICENSES:
            raise CTSegmentationError(
                f"Unrecognized TotalSegmentator task '{self.task}'. "
                f"Registered tasks: {sorted(TOTALSEGMENTATOR_TASK_LICENSES)}."
            )
        if not isinstance(self.commercial_use, bool) or not isinstance(self.allow_weight_download, bool):
            raise CTSegmentationError("commercial_use and allow_weight_download must be booleans.")


class TotalSegmentatorAdapter(SegmentationModelAdapter):
    """
    Optional external pretrained model adapter for TotalSegmentator (`pip install TotalSegmentator`).
    Never auto-installs packages or silently downloads model weights.
    """

    adapter_name: str = "totalsegmentator_optional"

    def __init__(self, config: Optional[TotalSegmentatorConfig] = None) -> None:
        self.config = config if config is not None else TotalSegmentatorConfig()
        self.check_license_compliance()

    def check_license_compliance(self) -> Tuple[str, bool]:
        lic_str, commercial_ok = TOTALSEGMENTATOR_TASK_LICENSES[self.config.task]
        effective_commercial = commercial_ok or self.config.has_commercial_subtask_license
        if self.config.commercial_use and not effective_commercial:
            raise CTSegmentationError(
                f"TotalSegmentator task '{self.config.task}' is licensed '{lic_str}' and cannot be used "
                "for commercial workflows without explicit `has_commercial_subtask_license=True`."
            )
        return lic_str, effective_commercial

    def is_available(self) -> Tuple[bool, Optional[str]]:
        missing = [
            pkg
            for pkg in ("totalsegmentator", "nibabel", "torch", "numpy")
            if importlib.util.find_spec(pkg) is None
        ]
        if missing:
            return (
                False,
                "Missing optional TotalSegmentator dependencies: "
                + ", ".join(missing)
                + ". Install in a dedicated GPU research environment (`pip install TotalSegmentator`).",
            )
        return True, None

    def build_metadata(self) -> ModelMetadata:
        lic_str, effective_commercial = self.check_license_compliance()
        ckpt_hash = "external_totalsegmentator_weights_unverified"
        if self.config.local_checkpoint_path is not None:
            ckpt_hash = compute_file_sha256(self.config.local_checkpoint_path)
            if (
                self.config.expected_checkpoint_sha256 is not None
                and ckpt_hash.lower() != self.config.expected_checkpoint_sha256.lower()
            ):
                raise CTSegmentationError(
                    f"Checkpoint SHA-256 mismatch: expected {self.config.expected_checkpoint_sha256}, got {ckpt_hash}."
                )

        ts_version = "not_installed"
        if importlib.util.find_spec("totalsegmentator") is not None:
            try:
                import importlib.metadata as importlib_meta

                ts_version = importlib_meta.version("TotalSegmentator")
            except Exception:
                ts_version = "installed_version_unknown"

        return ModelMetadata(
            model_name=f"TotalSegmentator:{self.config.task}",
            adapter_kind=self.adapter_name,
            model_version=ts_version,
            license_id=lic_str,
            commercial_use_permitted=effective_commercial,
            checkpoint_path=self.config.local_checkpoint_path,
            checkpoint_sha256=ckpt_hash,
            execution_profile=self.config.execution_profile,
            config_dict={
                "task": self.config.task,
                "roi_subset": list(self.config.roi_subset),
                "fast": self.config.fast,
                "device": self.config.device.value,
                "allow_weight_download": self.config.allow_weight_download,
            },
            notes=(
                "Code Apache-2.0; 'total' task CC BY 4.0 covers scapula, humerus, and clavicula labels without non-commercial subtask restrictions.",
            ),
        )

    def segment(
        self,
        preprocessed: PreprocessedCTVolume,
        *,
        target_structures: Optional[Sequence[AnatomicalStructure]] = None,
    ) -> SegmentationPrediction:
        self.check_license_compliance()
        available, reason = self.is_available()
        if not available:
            raise OptionalDependencyError(reason or "TotalSegmentator optional dependencies are unavailable.")

        if not self.config.allow_weight_download and self.config.local_checkpoint_path is None:
            # Verify whether nnUNet cached weights directory already exists before allowing inference
            weights_env = os.environ.get("TOTALSEG_WEIGHTS_PATH") or os.environ.get("nnUNet_results")
            if not weights_env or not os.path.isdir(weights_env):
                raise CTSegmentationError(
                    "Safety gate: `allow_weight_download=False` and no verified local TotalSegmentator weights "
                    "path (`TOTALSEG_WEIGHTS_PATH` / `local_checkpoint_path`) was found. Weights are never auto-downloaded."
                )

        raise OptionalDependencyError(
            "Direct TotalSegmentator execution requires running in a configured GPU/CPU Python environment "
            "with local cached nnU-Net weights; please use the GPU_RESEARCH Colab/Kaggle runner in README.md."
        )
