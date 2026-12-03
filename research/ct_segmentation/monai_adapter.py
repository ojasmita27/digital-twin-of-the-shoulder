"""
Optional MONAI 3D sliding-window segmentation adapter scaffold.

Supports patch/ROI sizing, AMP mixed-precision & VRAM-conscious batching configuration,
local checkpoint SHA-256 verification, and explicit OptionalDependencyError reporting when
`monai` / `torch` are not installed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
from typing import Dict, Optional, Sequence, Tuple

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


DEFAULT_MONAI_LABELS: Dict[int, AnatomicalStructure] = {
    1: AnatomicalStructure.SCAPULA,
    2: AnatomicalStructure.HUMERUS,
    3: AnatomicalStructure.CLAVICLE,
}


@dataclass(frozen=True)
class MonaiAdapterConfig:
    """Configuration for future MONAI 3D sliding-window inference."""

    architecture_name: str = "SegResNet"
    model_version: str = "0.0.0-research-untrained"
    checkpoint_path: Optional[str] = None
    expected_checkpoint_sha256: Optional[str] = None
    roi_size: Tuple[int, int, int] = (96, 96, 96)
    sw_batch_size: int = 1
    overlap: float = 0.25
    device: DevicePreference = DevicePreference.AUTO
    amp_enabled: bool = True
    license_id: str = "Apache-2.0 (MONAI Framework)"
    label_map: Dict[int, AnatomicalStructure] = field(default_factory=lambda: dict(DEFAULT_MONAI_LABELS))
    execution_profile: ExecutionProfile = ExecutionProfile.GPU_RESEARCH

    def __post_init__(self) -> None:
        if len(self.roi_size) != 3 or any(isinstance(v, bool) or v < 16 for v in self.roi_size):
            raise CTSegmentationError("roi_size must be 3 positive integers >= 16.")
        if isinstance(self.sw_batch_size, bool) or self.sw_batch_size < 1:
            raise CTSegmentationError("sw_batch_size must be >= 1.")
        if not (0.0 <= self.overlap < 1.0):
            raise CTSegmentationError("overlap must be in [0.0, 1.0).")


class MonaiSegmentationAdapter(SegmentationModelAdapter):
    """Optional MONAI 3D inference adapter with memory-bounded sliding window settings."""

    adapter_name: str = "monai_sliding_window_optional"

    def __init__(self, config: Optional[MonaiAdapterConfig] = None) -> None:
        self.config = config if config is not None else MonaiAdapterConfig()

    def is_available(self) -> Tuple[bool, Optional[str]]:
        missing = [pkg for pkg in ("monai", "torch", "numpy") if importlib.util.find_spec(pkg) is None]
        if missing:
            return (
                False,
                "Missing optional MONAI dependencies: "
                + ", ".join(missing)
                + ". Install `monai` and `torch` only in an isolated GPU/research environment.",
            )
        if self.config.checkpoint_path is None:
            return False, "No local MONAI checkpoint_path provided; weights are never auto-downloaded."
        return True, None

    def build_metadata(self) -> ModelMetadata:
        ckpt_sha = "none_missing_checkpoint"
        if self.config.checkpoint_path is not None:
            ckpt_sha = compute_file_sha256(self.config.checkpoint_path)
            if (
                self.config.expected_checkpoint_sha256 is not None
                and ckpt_sha.lower() != self.config.expected_checkpoint_sha256.lower()
            ):
                raise CTSegmentationError(
                    f"MONAI checkpoint SHA-256 mismatch: expected {self.config.expected_checkpoint_sha256}, got {ckpt_sha}."
                )

        return ModelMetadata(
            model_name=f"MONAI:{self.config.architecture_name}",
            adapter_kind=self.adapter_name,
            model_version=self.config.model_version,
            license_id=self.config.license_id,
            commercial_use_permitted=True,
            checkpoint_path=self.config.checkpoint_path,
            checkpoint_sha256=ckpt_sha,
            execution_profile=self.config.execution_profile,
            config_dict={
                "architecture_name": self.config.architecture_name,
                "roi_size": list(self.config.roi_size),
                "sw_batch_size": self.config.sw_batch_size,
                "overlap": self.config.overlap,
                "amp_enabled": self.config.amp_enabled,
                "device": self.config.device.value,
                "label_map": {str(k): v.value for k, v in self.config.label_map.items()},
            },
        )

    def segment(
        self,
        preprocessed: PreprocessedCTVolume,
        *,
        target_structures: Optional[Sequence[AnatomicalStructure]] = None,
    ) -> SegmentationPrediction:
        _ = (preprocessed, target_structures)
        available, reason = self.is_available()
        if not available:
            raise OptionalDependencyError(reason or "MONAI optional dependencies or checkpoint are unavailable.")
        raise OptionalDependencyError(
            "MONAI inference runtime requires loading a concrete trained architecture state_dict in a torch/monai environment."
        )
