"""
Versioned Benchmark Data Contract for ShoulderTwin P3 CT Segmentation & Downstream Validation.

Enforces:
- Strict de-identified research case IDs and zero-PHI payload guards.
- Canonical DICOM_LPS millimetres with fail-closed `unit_verified=True` and orthonormal IOP.
- Clear separation between `SYNTHETIC_PHANTOM` and `EXPERT_REFERENCE` cohorts.
- Explicit provenance, checkpoint SHA-256, execution status, hardware profile, and QC tracking.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from enum import Enum
import math
import re
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from research.clinical_validation import (
    validate_deidentified_research_id,
    validate_no_phi_mapping,
    validate_relative_reference_path,
)
from research.ct_segmentation import COORDINATE_SYSTEM, LENGTH_UNIT, CTVolume
from research.round9_ate_ablation.se3 import vec_dot, vec_norm

BENCHMARK_SCHEMA_VERSION = "1.0.0"

Vec3 = Tuple[float, float, float]
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class BenchmarkValidationError(ValueError):
    """Raised when benchmark metadata, provenance, coordinates, units, or PHI guards fail."""


class BenchmarkCohortType(str, Enum):
    SYNTHETIC_PHANTOM = "SYNTHETIC_PHANTOM"
    EXPERT_REFERENCE = "EXPERT_REFERENCE"


class ExecutionStatus(str, Enum):
    EXECUTED = "EXECUTED"
    UNAVAILABLE_DEPENDENCY = "UNAVAILABLE_DEPENDENCY"
    SKIPPED_SAFETY_GATE = "SKIPPED_SAFETY_GATE"
    FAILED = "FAILED"


class ReferenceAnnotationSource(str, Enum):
    ANALYTICAL_SYNTHETIC_PHANTOM = "analytical_synthetic_phantom"
    EXPERT_CT_LANDMARK_AND_MASK = "expert_ct_landmark_and_mask"
    EXPERT_CT_MASK_ONLY = "expert_ct_mask_only"
    EXPERT_CT_LANDMARK_ONLY = "expert_ct_landmark_only"


def _require_non_empty_str(val: Any, name: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise BenchmarkValidationError(f"{name} must be a non-empty string.")
    return val.strip()


def _as_finite_float(val: Any, name: str) -> float:
    if isinstance(val, bool):
        raise BenchmarkValidationError(f"{name} must be a real float, not bool.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise BenchmarkValidationError(f"{name} must be a finite number.") from exc
    if not math.isfinite(num):
        raise BenchmarkValidationError(f"{name} must be finite (got {val!r}).")
    return num


def _as_positive_float(val: Any, name: str) -> float:
    num = _as_finite_float(val, name)
    if num <= 0.0:
        raise BenchmarkValidationError(f"{name} must be strictly positive (got {num}).")
    return num


def serialize_benchmark_obj(obj: Any) -> Any:
    """Recursively convert benchmark dataclasses/enums/tuples to deterministic JSON primitives."""
    if isinstance(obj, Enum):
        return obj.value
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: serialize_benchmark_obj(v) for k, v in asdict(obj).items()}
    if isinstance(obj, Mapping):
        return {str(k): serialize_benchmark_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [serialize_benchmark_obj(v) for v in obj]
    return obj


@dataclass(frozen=True)
class CTVolumeMetadataContract:
    """Validated de-identified CT geometry, spacing, and provenance metadata."""

    volume_shape_zyx: Tuple[int, int, int]
    voxel_spacing_mm: Tuple[float, float, float]
    origin_lps_mm: Vec3
    orientation_cosines: Tuple[float, float, float, float, float, float]
    slice_count: int
    source_format: str
    coordinate_system: str = COORDINATE_SYSTEM
    length_unit: str = LENGTH_UNIT
    unit_verified: bool = True
    hu_calibrated: bool = True
    relative_series_ref: Optional[str] = None
    series_uid_hash: Optional[str] = None

    def __post_init__(self) -> None:
        if self.coordinate_system != COORDINATE_SYSTEM:
            raise BenchmarkValidationError(
                f"Incompatible coordinate_system '{self.coordinate_system}'; canonical '{COORDINATE_SYSTEM}' required."
            )
        if self.length_unit != LENGTH_UNIT:
            raise BenchmarkValidationError(
                f"Incompatible length_unit '{self.length_unit}'; canonical '{LENGTH_UNIT}' required."
            )
        if not isinstance(self.unit_verified, bool) or not self.unit_verified:
            raise BenchmarkValidationError("Fail-closed unit policy: unit_verified must be True.")
        if not isinstance(self.hu_calibrated, bool):
            raise BenchmarkValidationError("hu_calibrated must be a bool.")

        if len(self.volume_shape_zyx) != 3 or any(
            isinstance(d, bool) or not isinstance(d, int) or d <= 0 for d in self.volume_shape_zyx
        ):
            raise BenchmarkValidationError("volume_shape_zyx must contain 3 positive integers.")
        if isinstance(self.slice_count, bool) or not isinstance(self.slice_count, int) or self.slice_count <= 0:
            raise BenchmarkValidationError("slice_count must be a positive integer.")

        if len(self.voxel_spacing_mm) != 3:
            raise BenchmarkValidationError("voxel_spacing_mm must have 3 elements.")
        sp = tuple(_as_positive_float(v, f"voxel_spacing_mm[{i}]") for i, v in enumerate(self.voxel_spacing_mm))

        if len(self.origin_lps_mm) != 3:
            raise BenchmarkValidationError("origin_lps_mm must have 3 elements.")
        orig = tuple(_as_finite_float(v, f"origin_lps_mm[{i}]") for i, v in enumerate(self.origin_lps_mm))

        if len(self.orientation_cosines) != 6:
            raise BenchmarkValidationError("orientation_cosines must have 6 floats (row_dir, col_dir).")
        cos_vals = tuple(_as_finite_float(v, f"orientation_cosines[{i}]") for i, v in enumerate(self.orientation_cosines))
        r = cos_vals[:3]
        c = cos_vals[3:]
        if abs(vec_norm(r) - 1.0) > 1e-3 or abs(vec_norm(c) - 1.0) > 1e-3:
            raise BenchmarkValidationError("orientation_cosines row and column direction vectors must be unit length.")
        if abs(vec_dot(r, c)) > 1e-3:
            raise BenchmarkValidationError("orientation_cosines row and column direction vectors must be orthogonal.")

        src_fmt = _require_non_empty_str(self.source_format, "source_format")
        rel_ref: Optional[str] = None
        if self.relative_series_ref is not None:
            try:
                rel_ref = validate_relative_reference_path(self.relative_series_ref, "relative_series_ref")
            except Exception as exc:
                raise BenchmarkValidationError(str(exc)) from exc

        object.__setattr__(self, "volume_shape_zyx", tuple(self.volume_shape_zyx))
        object.__setattr__(self, "voxel_spacing_mm", sp)
        object.__setattr__(self, "origin_lps_mm", orig)
        object.__setattr__(self, "orientation_cosines", cos_vals)
        object.__setattr__(self, "source_format", src_fmt)
        object.__setattr__(self, "relative_series_ref", rel_ref)

    @classmethod
    def from_ct_volume(cls, volume: CTVolume) -> "CTVolumeMetadataContract":
        if not isinstance(volume, CTVolume):
            raise BenchmarkValidationError("volume must be a CTVolume instance.")
        prov = volume.provenance
        if prov is None or not prov.source_format:
            raise BenchmarkValidationError("CTVolume requires non-empty provenance metadata for benchmark records.")
        return cls(
            volume_shape_zyx=volume.shape,
            voxel_spacing_mm=volume.spacing_mm,
            origin_lps_mm=volume.origin_lps_mm,
            orientation_cosines=(*volume.row_direction_lps, *volume.col_direction_lps),
            slice_count=volume.shape[0],
            source_format=prov.source_format,
            coordinate_system=volume.coordinate_system,
            length_unit=volume.length_unit,
            unit_verified=volume.unit_verified,
            hu_calibrated=volume.hu_calibrated,
            relative_series_ref=prov.relative_source_ref,
        )

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "CTVolumeMetadataContract":
        if not isinstance(payload, Mapping):
            raise BenchmarkValidationError("CTVolumeMetadataContract payload must be a mapping.")
        try:
            validate_no_phi_mapping(payload, context="CTVolumeMetadataContract")
        except Exception as exc:
            raise BenchmarkValidationError(str(exc)) from exc
        return cls(
            volume_shape_zyx=tuple(payload["volume_shape_zyx"]),  # type: ignore[arg-type]
            voxel_spacing_mm=tuple(payload["voxel_spacing_mm"]),  # type: ignore[arg-type]
            origin_lps_mm=tuple(payload["origin_lps_mm"]),  # type: ignore[arg-type]
            orientation_cosines=tuple(payload["orientation_cosines"]),  # type: ignore[arg-type]
            slice_count=int(payload["slice_count"]),
            source_format=str(payload["source_format"]),
            coordinate_system=str(payload.get("coordinate_system", "")),
            length_unit=str(payload.get("length_unit", "")),
            unit_verified=bool(payload.get("unit_verified", False)),
            hu_calibrated=bool(payload.get("hu_calibrated", True)),
            relative_series_ref=payload.get("relative_series_ref"),
            series_uid_hash=payload.get("series_uid_hash"),
        )


@dataclass(frozen=True)
class HardwareExecutionProfile:
    """Explicit runtime environment and device provenance for a benchmark run."""

    execution_profile: str
    device_requested: str
    device_used: str
    os_platform: str
    python_version: str
    cpu_count: Optional[int] = None
    ram_total_gb: Optional[float] = None
    gpu_name: Optional[str] = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.execution_profile, "execution_profile")
        _require_non_empty_str(self.device_requested, "device_requested")
        _require_non_empty_str(self.device_used, "device_used")
        _require_non_empty_str(self.os_platform, "os_platform")
        _require_non_empty_str(self.python_version, "python_version")
        if self.ram_total_gb is not None:
            _as_positive_float(self.ram_total_gb, "ram_total_gb")


@dataclass(frozen=True)
class SegmentationOutputReferences:
    """De-identified relative artifact references (never absolute paths or PHI)."""

    mask_refs_by_structure: Dict[str, str] = field(default_factory=dict)
    mesh_refs_by_structure: Dict[str, str] = field(default_factory=dict)
    roi_point_counts: Dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        clean_masks: Dict[str, str] = {}
        for k, v in self.mask_refs_by_structure.items():
            try:
                clean_masks[str(k)] = validate_relative_reference_path(v, f"mask_refs_by_structure[{k}]")
            except Exception as exc:
                raise BenchmarkValidationError(str(exc)) from exc
        clean_meshes: Dict[str, str] = {}
        for k, v in self.mesh_refs_by_structure.items():
            try:
                clean_meshes[str(k)] = validate_relative_reference_path(v, f"mesh_refs_by_structure[{k}]")
            except Exception as exc:
                raise BenchmarkValidationError(str(exc)) from exc
        object.__setattr__(self, "mask_refs_by_structure", clean_masks)
        object.__setattr__(self, "mesh_refs_by_structure", clean_meshes)
        object.__setattr__(self, "roi_point_counts", {str(k): int(v) for k, v in self.roi_point_counts.items()})


@dataclass(frozen=True)
class BenchmarkCaseRecord:
    """
    Versioned, PHI-free benchmark record linking input CT geometry, reference source,
    model/checksum metadata, inference config, hardware profile, QC, and output refs.
    """

    research_case_id: str
    cohort_type: BenchmarkCohortType
    volume_metadata: CTVolumeMetadataContract
    reference_annotation_source: ReferenceAnnotationSource
    segmentation_method: str
    model_name: str
    model_version: str
    checkpoint_sha256: str
    inference_config: Dict[str, Any]
    hardware_profile: HardwareExecutionProfile
    execution_status: ExecutionStatus
    reproducibility_seed: int
    output_references: SegmentationOutputReferences = field(default_factory=SegmentationOutputReferences)
    qc_summary: Optional[Dict[str, Any]] = None
    qc_status: str = "NOT_AVAILABLE"
    runtime_seconds: Optional[float] = None
    failure_reason: Optional[str] = None
    license_id: str = "unspecified"
    commercial_use_permitted: Optional[bool] = None
    warnings: Tuple[str, ...] = ()
    schema_version: str = BENCHMARK_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != BENCHMARK_SCHEMA_VERSION:
            raise BenchmarkValidationError(
                f"Unsupported benchmark schema_version '{self.schema_version}'; expected '{BENCHMARK_SCHEMA_VERSION}'."
            )
        try:
            clean_id = validate_deidentified_research_id(self.research_case_id, "research_case_id")
            validate_no_phi_mapping(self.inference_config, context="inference_config")
            if self.qc_summary is not None:
                validate_no_phi_mapping(self.qc_summary, context="qc_summary")
        except Exception as exc:
            raise BenchmarkValidationError(str(exc)) from exc

        cohort = (
            self.cohort_type
            if isinstance(self.cohort_type, BenchmarkCohortType)
            else BenchmarkCohortType(self.cohort_type)
        )
        ref_src = (
            self.reference_annotation_source
            if isinstance(self.reference_annotation_source, ReferenceAnnotationSource)
            else ReferenceAnnotationSource(self.reference_annotation_source)
        )
        status = (
            self.execution_status
            if isinstance(self.execution_status, ExecutionStatus)
            else ExecutionStatus(self.execution_status)
        )

        # Prevent silent pooling: synthetic phantoms must declare analytical synthetic source
        if (
            cohort == BenchmarkCohortType.SYNTHETIC_PHANTOM
            and ref_src != ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM
        ):
            raise BenchmarkValidationError(
                "SYNTHETIC_PHANTOM records must use reference_annotation_source='analytical_synthetic_phantom'."
            )
        if (
            cohort == BenchmarkCohortType.EXPERT_REFERENCE
            and ref_src == ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM
        ):
            raise BenchmarkValidationError(
                "EXPERT_REFERENCE records cannot cite 'analytical_synthetic_phantom' as reference provenance."
            )

        if not isinstance(self.volume_metadata, CTVolumeMetadataContract):
            raise BenchmarkValidationError("volume_metadata must be a CTVolumeMetadataContract instance.")
        if not isinstance(self.hardware_profile, HardwareExecutionProfile):
            raise BenchmarkValidationError("hardware_profile must be a HardwareExecutionProfile instance.")

        method = _require_non_empty_str(self.segmentation_method, "segmentation_method")
        m_name = _require_non_empty_str(self.model_name, "model_name")
        m_ver = _require_non_empty_str(self.model_version, "model_version")
        ckpt = _require_non_empty_str(self.checkpoint_sha256, "checkpoint_sha256")
        if ckpt not in {"none_algorithmic", "none_missing_checkpoint", "external_totalsegmentator_weights_unverified"}:
            if not _SHA256_RE.match(ckpt):
                raise BenchmarkValidationError(
                    f"checkpoint_sha256 must be a valid 64-char hex digest or explicit symbolic token (got {ckpt!r})."
                )

        if isinstance(self.reproducibility_seed, bool) or not isinstance(self.reproducibility_seed, int):
            raise BenchmarkValidationError("reproducibility_seed must be an integer (not bool).")

        if self.runtime_seconds is not None:
            rt = _as_finite_float(self.runtime_seconds, "runtime_seconds")
            if rt < 0.0:
                raise BenchmarkValidationError("runtime_seconds must be >= 0.")

        if status != ExecutionStatus.EXECUTED and not (self.failure_reason and self.failure_reason.strip()):
            raise BenchmarkValidationError(
                f"Records with execution_status={status.value} must provide an explicit failure_reason."
            )

        object.__setattr__(self, "research_case_id", clean_id)
        object.__setattr__(self, "cohort_type", cohort)
        object.__setattr__(self, "reference_annotation_source", ref_src)
        object.__setattr__(self, "segmentation_method", method)
        object.__setattr__(self, "model_name", m_name)
        object.__setattr__(self, "model_version", m_ver)
        object.__setattr__(self, "checkpoint_sha256", ckpt)
        object.__setattr__(self, "execution_status", status)
        object.__setattr__(self, "inference_config", dict(self.inference_config))

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "BenchmarkCaseRecord":
        if not isinstance(payload, Mapping):
            raise BenchmarkValidationError("BenchmarkCaseRecord payload must be a mapping.")
        try:
            validate_no_phi_mapping(payload, context="BenchmarkCaseRecord")
        except Exception as exc:
            raise BenchmarkValidationError(str(exc)) from exc

        vol_meta = CTVolumeMetadataContract.from_dict(payload["volume_metadata"])
        hw_raw = payload["hardware_profile"]
        hw = HardwareExecutionProfile(
            execution_profile=str(hw_raw["execution_profile"]),
            device_requested=str(hw_raw["device_requested"]),
            device_used=str(hw_raw["device_used"]),
            os_platform=str(hw_raw["os_platform"]),
            python_version=str(hw_raw["python_version"]),
            cpu_count=hw_raw.get("cpu_count"),
            ram_total_gb=hw_raw.get("ram_total_gb"),
            gpu_name=hw_raw.get("gpu_name"),
        )
        out_raw = payload.get("output_references") or {}
        out_refs = SegmentationOutputReferences(
            mask_refs_by_structure=dict(out_raw.get("mask_refs_by_structure", {})),
            mesh_refs_by_structure=dict(out_raw.get("mesh_refs_by_structure", {})),
            roi_point_counts=dict(out_raw.get("roi_point_counts", {})),
        )
        return cls(
            research_case_id=str(payload["research_case_id"]),
            cohort_type=BenchmarkCohortType(payload["cohort_type"]),
            volume_metadata=vol_meta,
            reference_annotation_source=ReferenceAnnotationSource(payload["reference_annotation_source"]),
            segmentation_method=str(payload["segmentation_method"]),
            model_name=str(payload["model_name"]),
            model_version=str(payload["model_version"]),
            checkpoint_sha256=str(payload["checkpoint_sha256"]),
            inference_config=dict(payload.get("inference_config", {})),
            hardware_profile=hw,
            execution_status=ExecutionStatus(payload["execution_status"]),
            reproducibility_seed=int(payload["reproducibility_seed"]),
            output_references=out_refs,
            qc_summary=payload.get("qc_summary"),
            qc_status=str(payload.get("qc_status", "NOT_AVAILABLE")),
            runtime_seconds=payload.get("runtime_seconds"),
            failure_reason=payload.get("failure_reason"),
            license_id=str(payload.get("license_id", "unspecified")),
            commercial_use_permitted=payload.get("commercial_use_permitted"),
            warnings=tuple(payload.get("warnings", ())),
            schema_version=str(payload.get("schema_version", "")),
        )
