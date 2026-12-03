"""
Typed result contracts, computation statuses, quality indicators, and exceptions
for the isolated ShoulderTwin clinical morphometry research package.

Every measurement distinguishes:
- COMPUTED: derived deterministically from validated geometry meeting residual/conditioning criteria.
- ESTIMATED_WITH_ASSUMPTIONS: computed with explicit geometric assumptions documented in `assumptions`.
- EXPERIMENTAL: formula, anatomical proxy, or landmark definition still requires independent validation.
- NOT_COMPUTABLE: missing landmarks, unverified units/coordinates, degenerate geometry, or unsupported criteria.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from enum import Enum
from typing import Any, Dict, Optional, Tuple

Vec3 = Tuple[float, float, float]


class MorphometryValidationError(ValueError):
    """Raised when structural inputs, units, or coordinate frames violate the morphometry contract."""


class MeasurementStatus(str, Enum):
    COMPUTED = "COMPUTED"
    ESTIMATED_WITH_ASSUMPTIONS = "ESTIMATED_WITH_ASSUMPTIONS"
    EXPERIMENTAL = "EXPERIMENTAL"
    NOT_COMPUTABLE = "NOT_COMPUTABLE"


class GeometricQuality(str, Enum):
    GOOD = "GOOD"
    FAIR = "FAIR"
    POOR = "POOR"
    DEGENERATE = "DEGENERATE"
    UNAVAILABLE = "UNAVAILABLE"


class CoordinateFrameName(str, Enum):
    DICOM_LPS = "DICOM_LPS"
    RAS = "RAS"
    SCAPULAR_LOCAL = "SCAPULAR_LOCAL"
    IMPLANT_LOCAL = "IMPLANT_LOCAL"


def serialize_dataclass(obj: Any) -> Any:
    """Recursively convert dataclasses, Enums, tuples, and primitives to JSON-friendly dicts."""
    if isinstance(obj, Enum):
        return obj.value
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: serialize_dataclass(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {str(k): serialize_dataclass(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [serialize_dataclass(v) for v in obj]
    return obj


@dataclass(frozen=True)
class ScalarMeasurementResult:
    """Container for an individual morphometric scalar (or NOT_COMPUTABLE explanation)."""

    name: str
    status: MeasurementStatus
    value: Optional[float]
    unit: str
    sign_convention: str
    formula_summary: str
    assumptions: Tuple[str, ...] = ()
    missing_inputs: Tuple[str, ...] = ()
    notes: Optional[str] = None


@dataclass(frozen=True)
class GlenoidPlaneResult:
    """Best-fit glenoid articular plane in DICOM patient LPS millimetres."""

    status: MeasurementStatus
    quality: GeometricQuality
    point_count: int
    centroid_lps_mm: Optional[Vec3]
    outward_normal_lps: Optional[Vec3]
    normal_orientation_source: Optional[str]
    eigenvalues_mm2: Optional[Vec3]
    principal_spans_mm: Optional[Vec3]
    planarity_ratio: Optional[float]
    rms_residual_mm: Optional[float]
    mean_abs_residual_mm: Optional[float]
    max_abs_residual_mm: Optional[float]
    signed_residual_bias_mm: Optional[float]
    area_weighted: bool
    landmark_centroid_discrepancy_mm: Optional[float] = None
    assumptions: Tuple[str, ...] = ()
    missing_inputs: Tuple[str, ...] = ()
    failure_reason: Optional[str] = None
    coordinate_system: str = "DICOM_LPS"
    length_unit: str = "mm"


@dataclass(frozen=True)
class GlenoidMorphometryResult:
    """Combined glenoid surface plane, version/inclination, Friedman version, and Maurer beta results."""

    plane: GlenoidPlaneResult
    plane_version_deg: ScalarMeasurementResult
    plane_inclination_deg: ScalarMeasurementResult
    friedman_version_deg: ScalarMeasurementResult
    maurer_beta_deg: ScalarMeasurementResult
    glenoid_si_span_mm: Optional[float] = None
    glenoid_ap_span_mm: Optional[float] = None
    assumptions: Tuple[str, ...] = ()


@dataclass(frozen=True)
class HumeralHeadFitResult:
    """Best-fit spherical humeral head articular model in DICOM patient LPS millimetres."""

    status: MeasurementStatus
    quality: GeometricQuality
    point_count: int
    roi_method: str
    center_lps_mm: Optional[Vec3]
    radius_mm: Optional[float]
    diameter_mm: Optional[float]
    rms_residual_mm: Optional[float]
    mean_abs_residual_mm: Optional[float]
    max_abs_residual_mm: Optional[float]
    relative_rms_error: Optional[float]
    bbox_elongation_ratio: Optional[float]
    assumptions: Tuple[str, ...] = ()
    missing_inputs: Tuple[str, ...] = ()
    failure_reason: Optional[str] = None
    coordinate_system: str = "DICOM_LPS"
    length_unit: str = "mm"


@dataclass(frozen=True)
class HumeralSubluxationResult:
    """Humeral head displacement and normalized Friedman posterior subluxation index."""

    status: MeasurementStatus
    friedman_posterior_subluxation_pct: Optional[float]
    offset_scap_mm: Optional[Vec3]
    anterior_offset_mm: Optional[float]
    superior_offset_mm: Optional[float]
    lateral_offset_mm: Optional[float]
    normalized_offset_over_radius: Optional[float]
    extreme_translation_flag: Optional[bool]
    sign_convention: str
    formula_summary: str
    assumptions: Tuple[str, ...] = ()
    missing_inputs: Tuple[str, ...] = ()
    failure_reason: Optional[str] = None


@dataclass(frozen=True)
class ExpertWalchAnnotation:
    """Explicit record for clinician/expert-confirmed Walch classification (never auto-inferred)."""

    walch_label: str
    reviewer_id: str
    reviewed_at_iso: str
    notes: Optional[str] = None

    def __post_init__(self) -> None:
        for field_name in ("walch_label", "reviewer_id", "reviewed_at_iso"):
            val = getattr(self, field_name)
            if not isinstance(val, str) or not val.strip():
                raise MorphometryValidationError(f"ExpertWalchAnnotation.{field_name} must be a non-empty string.")


@dataclass(frozen=True)
class WalchClassificationResult:
    """Strict separation between algorithmic Walch staging and expert clinician annotation."""

    algorithmic_status: MeasurementStatus
    algorithmic_label: Optional[str]
    required_criteria_present: Tuple[str, ...]
    missing_requirements: Tuple[str, ...]
    geometric_observations: Tuple[str, ...]
    expert_confirmed: Optional[ExpertWalchAnnotation] = None
    disclaimer: str = (
        "Algorithmic Walch classification requires glenoid paleoglenoid/neoglenoid biconcavity, "
        "central erosion depth relative to the native joint line, dysplasia assessment, Friedman version, "
        "and axial humeral head subluxation; NOT_COMPUTABLE without those anatomical features."
    )


@dataclass(frozen=True)
class ImplantFrameBridgeResult:
    """Candidate implant coordinate frame expressed relative to patient LPS and ScapularFrame."""

    status: MeasurementStatus
    coordinate_system: str
    length_unit: str
    implant_axis_local: Vec3
    origin_lps_mm: Optional[Vec3]
    origin_scap_mm: Optional[Vec3]
    medial_seating_depth_mm: Optional[float]
    anterior_offset_mm: Optional[float]
    superior_offset_mm: Optional[float]
    candidate_axis_lps: Optional[Vec3]
    candidate_axis_scap: Optional[Vec3]
    candidate_version_deg: Optional[float]
    candidate_inclination_deg: Optional[float]
    angular_deviation_from_glenoid_normal_deg: Optional[float]
    angular_deviation_from_friedman_axis_deg: Optional[float]
    t_lps_from_implant_matrix4x4: Optional[Tuple[Tuple[float, float, float, float], ...]]
    t_scap_from_implant_matrix4x4: Optional[Tuple[Tuple[float, float, float, float], ...]]
    assumptions: Tuple[str, ...] = ()
    missing_inputs: Tuple[str, ...] = ()
    failure_reason: Optional[str] = None


@dataclass(frozen=True)
class ClinicalMorphometryReport:
    """Top-level reproducible output contract from ShoulderMorphometryBridge."""

    package_version: str
    input_coordinate_system: str
    canonical_coordinate_system: str
    length_unit: str
    side: Optional[str]
    has_verified_scapular_frame: bool
    glenoid: GlenoidMorphometryResult
    humeral_head: HumeralHeadFitResult
    humeral_subluxation: HumeralSubluxationResult
    walch: WalchClassificationResult
    implant_bridge: Optional[ImplantFrameBridgeResult] = None
    scientific_disclaimer: str = (
        "Research-only geometric morphometry output. Not clinically validated and not intended for diagnosis."
    )

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)
