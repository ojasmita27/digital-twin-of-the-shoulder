"""
Model-independent segmentation interface, target anatomical definitions, explicit cartilage
caveats, checkpoint SHA-256 verification, and reproducible metadata contracts.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import os
from typing import Any, Dict, Optional, Sequence, Tuple

from .preprocessing import ExecutionProfile, PreprocessedCTVolume
from .volume_io import CTSegmentationError, CompactMask3D

Vec3 = Tuple[float, float, float]

CARTILAGE_POLICY_NOTE = (
    "Standard non-arthrography CT does not reliably resolve glenohumeral hyaline cartilage; "
    "segmented bone masks and geometric articular subregions are NOT cartilage segmentations."
)


class AnatomicalStructure(str, Enum):
    SCAPULA = "scapula"
    HUMERUS = "humerus"
    GLENOID_REGION = "glenoid_region"
    HUMERAL_HEAD = "humeral_head"
    CLAVICLE = "clavicle"
    SURROUNDING_STRUCTURES = "surrounding_structures"


class StructureStatus(str, Enum):
    COMPUTED = "COMPUTED"
    ESTIMATED_WITH_ASSUMPTIONS = "ESTIMATED_WITH_ASSUMPTIONS"
    NOT_AVAILABLE = "NOT_AVAILABLE"
    NOT_COMPUTABLE = "NOT_COMPUTABLE"


class RepresentationKind(str, Enum):
    BINARY_BONE_MASK = "binary_bone_mask"
    ARTICULAR_SURFACE_ROI = "articular_surface_roi"
    GEOMETRIC_SUBREGION_MASK = "geometric_subregion_mask"
    NOT_AVAILABLE = "not_available"


class DevicePreference(str, Enum):
    CPU = "cpu"
    CUDA = "cuda"
    MPS = "mps"
    AUTO = "auto"


def compute_file_sha256(file_path: str) -> str:
    """Compute SHA-256 hex digest of a local checkpoint file incrementally (low RAM)."""
    if not os.path.isfile(file_path):
        raise CTSegmentationError(f"Checkpoint file does not exist: {file_path!r}")
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            blk = f.read(1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


@dataclass(frozen=True)
class ModelMetadata:
    """Reproducible segmentation model, license, checkpoint SHA-256, and config metadata."""

    model_name: str
    adapter_kind: str
    model_version: str
    license_id: str
    commercial_use_permitted: Optional[bool]
    checkpoint_path: Optional[str] = None
    checkpoint_sha256: str = "none_algorithmic"
    execution_profile: ExecutionProfile = ExecutionProfile.LOCAL
    config_dict: Dict[str, Any] = field(default_factory=dict)
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_name": self.model_name,
            "adapter_kind": self.adapter_kind,
            "model_version": self.model_version,
            "license_id": self.license_id,
            "commercial_use_permitted": self.commercial_use_permitted,
            "checkpoint_path": self.checkpoint_path,
            "checkpoint_sha256": self.checkpoint_sha256,
            "execution_profile": self.execution_profile.value,
            "config_dict": dict(self.config_dict),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class StructureMaskRecord:
    """Single anatomical structure mask or explicit NOT_AVAILABLE / NOT_COMPUTABLE record."""

    structure: AnatomicalStructure
    status: StructureStatus
    representation_kind: RepresentationKind
    mask: Optional[CompactMask3D]
    voxel_count: int
    volume_mm3: float
    assumptions: Tuple[str, ...] = ()
    failure_reason: Optional[str] = None

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "structure": self.structure.value,
            "status": self.status.value,
            "representation_kind": self.representation_kind.value,
            "has_mask": self.mask is not None,
            "voxel_count": self.voxel_count,
            "volume_mm3": round(self.volume_mm3, 4),
            "assumptions": list(self.assumptions),
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True)
class SegmentationPrediction:
    """Complete multi-structure CT segmentation prediction aligned to DICOM_LPS mm geometry."""

    volume_shape: Tuple[int, int, int]
    spacing_mm: Tuple[float, float, float]
    origin_lps_mm: Vec3
    row_direction_lps: Vec3
    col_direction_lps: Vec3
    normal_direction_lps: Vec3
    structures: Dict[AnatomicalStructure, StructureMaskRecord]
    model_metadata: ModelMetadata
    device_used: str
    runtime_seconds: float
    coordinate_system: str = "DICOM_LPS"
    length_unit: str = "mm"
    cartilage_policy_note: str = CARTILAGE_POLICY_NOTE
    warnings: Tuple[str, ...] = ()

    def get_mask(self, structure: AnatomicalStructure) -> Optional[CompactMask3D]:
        rec = self.structures.get(structure)
        return rec.mask if rec is not None else None

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "volume_shape": list(self.volume_shape),
            "spacing_mm": list(self.spacing_mm),
            "origin_lps_mm": list(self.origin_lps_mm),
            "row_direction_lps": list(self.row_direction_lps),
            "col_direction_lps": list(self.col_direction_lps),
            "normal_direction_lps": list(self.normal_direction_lps),
            "coordinate_system": self.coordinate_system,
            "length_unit": self.length_unit,
            "device_used": self.device_used,
            "runtime_seconds": round(self.runtime_seconds, 6),
            "cartilage_policy_note": self.cartilage_policy_note,
            "warnings": list(self.warnings),
            "model_metadata": self.model_metadata.to_dict(),
            "structures": {k.value: v.to_metadata_dict() for k, v in self.structures.items()},
        }


class SegmentationModelAdapter(ABC):
    """Abstract base class for CT shoulder segmentation backends (classical, TotalSegmentator, MONAI)."""

    adapter_name: str = "base"

    @abstractmethod
    def is_available(self) -> Tuple[bool, Optional[str]]:
        """Return (is_installed_and_ready, unavailable_reason_or_None)."""

    @abstractmethod
    def build_metadata(self) -> ModelMetadata:
        """Return reproducible model, license, checkpoint SHA-256, and configuration metadata."""

    @abstractmethod
    def segment(
        self,
        preprocessed: PreprocessedCTVolume,
        *,
        target_structures: Optional[Sequence[AnatomicalStructure]] = None,
    ) -> SegmentationPrediction:
        """Run segmentation on a preprocessed CTVolume without mutating the input."""
