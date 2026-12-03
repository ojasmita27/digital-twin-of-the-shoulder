"""
Versioned CT anatomical annotation data model with strict validation, PHI/identifier
safeguards, coordinate/unit provenance, and deterministic JSON serialization.

Research-only module (non-diagnostic). Compatible with Python 3.11 stdlib.
Never silently substitutes missing anatomical landmarks.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from research.clinical_morphometry import (
    SUPPORTED_LENGTH_TO_MM,
    AnatomicalLandmarkSet,
    CoordinateFrameName,
    MorphometryValidationError,
    as_finite_float,
    as_positive_float,
    normalize_coordinate_system,
    points_to_canonical_lps_mm,
    to_canonical_lps_mm,
    unit_scale_to_mm,
)
from research.round9_ate_ablation.geometry import AnatomicalSide
from research.round9_ate_ablation.se3 import COORDINATE_SYSTEM, LENGTH_UNIT, validate_vec3, vec_dot, vec_norm

Vec3 = Tuple[float, float, float]

ANNOTATION_SCHEMA_VERSION = "1.0.0"

_DISALLOWED_PHI_KEYS = frozenset(
    {
        "patient_name",
        "patientname",
        "dob",
        "date_of_birth",
        "dateofbirth",
        "birthdate",
        "hospital_id",
        "hospitalid",
        "mrn",
        "medical_record_number",
        "ssn",
        "social_security_number",
        "phone",
        "email",
        "address",
    }
)

_WINDOWS_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_UNC_PATH_RE = re.compile(r"^\\\\")


class AnnotationValidationError(ValueError):
    """Raised when an annotation record violates structural, unit, frame, or PHI rules."""


class AnnotationMethod(str, Enum):
    MANUAL_CT_SLICE = "manual_ct_slice"
    MANUAL_3D_MESH = "manual_3d_mesh"
    SEMI_AUTOMATIC = "semi_automatic"
    SYNTHETIC_GROUND_TRUTH = "synthetic_ground_truth"
    IMPORTED_PROTOCOL = "imported_protocol"


class AnnotationCompletenessStatus(str, Enum):
    PRESENT = "present"
    MISSING = "missing"
    UNCERTAIN = "uncertain"


class LandmarkType(str, Enum):
    TRIGONUM_SCAPULAE = "trigonum_scapulae"
    INFERIOR_ANGLE = "inferior_angle"
    GLENOID_CENTER = "glenoid_center"
    GLENOID_SUPERIOR = "glenoid_superior"
    GLENOID_INFERIOR = "glenoid_inferior"
    GLENOID_ANTERIOR = "glenoid_anterior"
    GLENOID_POSTERIOR = "glenoid_posterior"
    SUPRASPINATUS_FOSSA_MEDIAL = "supraspinatus_fossa_medial"
    SUPRASPINATUS_FOSSA_LATERAL = "supraspinatus_fossa_lateral"
    HUMERAL_HEAD_CENTER = "humeral_head_center"


class ROIType(str, Enum):
    HUMERAL_ARTICULAR_SURFACE_ROI = "humeral_articular_surface_roi"
    HUMERAL_ANATOMICAL_NECK_BOUNDARY = "humeral_anatomical_neck_boundary"
    HUMERAL_EXCLUDED_SHAFT_REGION = "humeral_excluded_shaft_region"
    HUMERAL_EXCLUDED_TUBEROSITY_REGION = "humeral_excluded_tuberosity_region"
    GLENOID_ARTICULAR_FACE_ROI = "glenoid_articular_face_roi"
    GLENOID_NATIVE_JOINT_LINE_REF = "glenoid_native_joint_line_ref"
    GLENOID_PALEOGLENOID_REGION = "glenoid_paleoglenoid_region"
    GLENOID_NEOGLENOID_REGION = "glenoid_neoglenoid_region"


REQUIRED_SCAPULAR_FRAME_LANDMARKS: Tuple[LandmarkType, ...] = (
    LandmarkType.GLENOID_CENTER,
    LandmarkType.GLENOID_SUPERIOR,
    LandmarkType.GLENOID_INFERIOR,
    LandmarkType.TRIGONUM_SCAPULAE,
)


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnnotationValidationError(f"{name} must be a non-empty string.")
    return value.strip()


def validate_no_phi_mapping(mapping: Mapping[str, Any], *, context: str = "payload") -> None:
    """Reject mappings containing disallowed direct patient identifier keys."""
    for key, val in mapping.items():
        norm_key = str(key).strip().lower().replace("-", "_").replace(" ", "_")
        if norm_key in _DISALLOWED_PHI_KEYS:
            raise AnnotationValidationError(
                f"PHI protection: disallowed identifier field '{key}' detected in {context}."
            )
        if isinstance(val, Mapping):
            validate_no_phi_mapping(val, context=f"{context}.{key}")
        elif isinstance(val, list):
            for idx, item in enumerate(val):
                if isinstance(item, Mapping):
                    validate_no_phi_mapping(item, context=f"{context}.{key}[{idx}]")


def validate_deidentified_research_id(value: Any, name: str = "research_case_id") -> str:
    """Validate a de-identified research identifier (reject whitespace, paths, or email-like strings)."""
    text = _require_non_empty_str(value, name)
    if any(ch.isspace() for ch in text):
        raise AnnotationValidationError(f"{name} must not contain whitespace (got {text!r}).")
    if "@" in text or "/" in text or "\\" in text:
        raise AnnotationValidationError(
            f"{name} must be a de-identified research code without path separators or email addresses (got {text!r})."
        )
    return text


def validate_relative_reference_path(path_value: Any, name: str = "external_reference_path") -> str:
    """Ensure external imaging/ROI references are safe relative paths with no parent traversal or host/user root."""
    rel = _require_non_empty_str(path_value, name)
    if (
        rel.startswith("/")
        or _WINDOWS_ABS_PATH_RE.match(rel)
        or _UNC_PATH_RE.match(rel)
        or ".." in rel.replace("\\", "/").split("/")
    ):
        raise AnnotationValidationError(
            f"{name} must be a safe relative path without leading root or '..' traversal (got {rel!r})."
        )
    return rel.replace("\\", "/")


def _validate_coord_system_and_unit(
    coordinate_system: Any,
    coordinate_unit: Any,
    unit_verified: Any,
    *,
    allow_unverified_unit: bool = False,
) -> Tuple[str, str, bool]:
    try:
        frame_name = normalize_coordinate_system(coordinate_system)
    except MorphometryValidationError as exc:
        raise AnnotationValidationError(str(exc)) from exc

    if not isinstance(unit_verified, bool):
        raise AnnotationValidationError("unit_verified must be a strict boolean.")
    if not isinstance(coordinate_unit, str) or not coordinate_unit.strip():
        raise AnnotationValidationError("coordinate_unit must be a non-empty string.")
    unit_key = coordinate_unit.strip().lower()
    if unit_key not in SUPPORTED_LENGTH_TO_MM:
        raise AnnotationValidationError(
            f"Unsupported coordinate_unit '{coordinate_unit}'. Supported: {sorted(SUPPORTED_LENGTH_TO_MM)}."
        )
    if not unit_verified and not allow_unverified_unit:
        raise AnnotationValidationError(
            "Fail-closed unit policy: quantitative annotation requires unit_verified=True."
        )
    return frame_name.value, unit_key, unit_verified


def _validate_vec3_annotation(coords: Sequence[Any], name: str) -> Vec3:
    try:
        return validate_vec3(coords, name=name)
    except Exception as exc:
        raise AnnotationValidationError(str(exc)) from exc


@dataclass(frozen=True)
class ImageMetadata:
    """Lightweight CT acquisition/series metadata without loading full DICOM image volumes."""

    voxel_spacing_mm: Optional[Tuple[float, float, float]] = None
    orientation_direction_cosines: Optional[Tuple[float, ...]] = None
    slice_thickness_mm: Optional[float] = None
    coordinate_system: str = COORDINATE_SYSTEM
    coordinate_unit: str = LENGTH_UNIT
    unit_verified: bool = True
    deidentified_series_code: Optional[str] = None
    relative_series_ref: Optional[str] = None

    def __post_init__(self) -> None:
        cs, cu, uv = _validate_coord_system_and_unit(
            self.coordinate_system,
            self.coordinate_unit,
            self.unit_verified,
            allow_unverified_unit=True,
        )
        object.__setattr__(self, "coordinate_system", cs)
        object.__setattr__(self, "coordinate_unit", cu)
        object.__setattr__(self, "unit_verified", uv)

        if self.voxel_spacing_mm is not None:
            try:
                sp_list = list(self.voxel_spacing_mm)
            except TypeError as exc:
                raise AnnotationValidationError("voxel_spacing_mm must be a 3-element sequence.") from exc
            if len(sp_list) != 3:
                raise AnnotationValidationError(f"voxel_spacing_mm must have 3 elements (got {len(sp_list)}).")
            try:
                validated_sp = tuple(as_positive_float(v, f"voxel_spacing_mm[{idx}]") for idx, v in enumerate(sp_list))
            except MorphometryValidationError as exc:
                raise AnnotationValidationError(str(exc)) from exc
            object.__setattr__(self, "voxel_spacing_mm", validated_sp)

        if self.slice_thickness_mm is not None:
            try:
                st = as_positive_float(self.slice_thickness_mm, "slice_thickness_mm")
            except MorphometryValidationError as exc:
                raise AnnotationValidationError(str(exc)) from exc
            object.__setattr__(self, "slice_thickness_mm", st)

        if self.orientation_direction_cosines is not None:
            try:
                vals = tuple(
                    as_finite_float(v, f"orientation_direction_cosines[{i}]")
                    for i, v in enumerate(self.orientation_direction_cosines)
                )
            except (TypeError, MorphometryValidationError) as exc:
                raise AnnotationValidationError(f"Invalid orientation_direction_cosines: {exc}") from exc
            if len(vals) not in (6, 9):
                raise AnnotationValidationError(
                    f"orientation_direction_cosines must have 6 (DICOM IOP) or 9 (3x3 basis) values (got {len(vals)})."
                )
            r0 = vals[0:3]
            r1 = vals[3:6]
            if abs(vec_norm(r0) - 1.0) > 1e-4 or abs(vec_norm(r1) - 1.0) > 1e-4:
                raise AnnotationValidationError("orientation_direction_cosines row/column basis vectors must be unit length.")
            if abs(vec_dot(r0, r1)) > 1e-4:
                raise AnnotationValidationError("orientation_direction_cosines first two basis vectors must be orthogonal.")
            if len(vals) == 9:
                r2 = vals[6:9]
                if abs(vec_norm(r2) - 1.0) > 1e-4 or abs(vec_dot(r0, r2)) > 1e-4 or abs(vec_dot(r1, r2)) > 1e-4:
                    raise AnnotationValidationError("orientation_direction_cosines third vector must be orthonormal.")
            object.__setattr__(self, "orientation_direction_cosines", vals)

        if self.deidentified_series_code is not None:
            object.__setattr__(
                self,
                "deidentified_series_code",
                validate_deidentified_research_id(self.deidentified_series_code, "deidentified_series_code"),
            )
        if self.relative_series_ref is not None:
            object.__setattr__(
                self,
                "relative_series_ref",
                validate_relative_reference_path(self.relative_series_ref, "relative_series_ref"),
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "voxel_spacing_mm": list(self.voxel_spacing_mm) if self.voxel_spacing_mm is not None else None,
            "orientation_direction_cosines": (
                list(self.orientation_direction_cosines)
                if self.orientation_direction_cosines is not None
                else None
            ),
            "slice_thickness_mm": self.slice_thickness_mm,
            "coordinate_system": self.coordinate_system,
            "coordinate_unit": self.coordinate_unit,
            "unit_verified": self.unit_verified,
            "deidentified_series_code": self.deidentified_series_code,
            "relative_series_ref": self.relative_series_ref,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "ImageMetadata":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("ImageMetadata payload must be a mapping.")
        validate_no_phi_mapping(payload, context="ImageMetadata")
        return cls(
            voxel_spacing_mm=payload.get("voxel_spacing_mm"),
            orientation_direction_cosines=payload.get("orientation_direction_cosines"),
            slice_thickness_mm=payload.get("slice_thickness_mm"),
            coordinate_system=payload.get("coordinate_system", COORDINATE_SYSTEM),
            coordinate_unit=payload.get("coordinate_unit", LENGTH_UNIT),
            unit_verified=payload.get("unit_verified", True),
            deidentified_series_code=payload.get("deidentified_series_code"),
            relative_series_ref=payload.get("relative_series_ref"),
        )


@dataclass(frozen=True)
class LandmarkAnnotation:
    """Single anatomical landmark annotation with explicit coordinate, unit, and provenance metadata."""

    research_case_id: str
    annotation_id: str
    annotator_code: str
    landmark_type: LandmarkType
    coordinates: Optional[Vec3]
    coordinate_system: str = COORDINATE_SYSTEM
    coordinate_unit: str = LENGTH_UNIT
    unit_verified: bool = True
    image_metadata: Optional[ImageMetadata] = None
    annotation_method: AnnotationMethod = AnnotationMethod.MANUAL_CT_SLICE
    confidence_notes: Optional[str] = None
    status: AnnotationCompletenessStatus = AnnotationCompletenessStatus.PRESENT
    schema_version: str = ANNOTATION_SCHEMA_VERSION
    allow_unverified_unit: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != ANNOTATION_SCHEMA_VERSION:
            raise AnnotationValidationError(
                f"Unsupported annotation schema_version '{self.schema_version}'; expected '{ANNOTATION_SCHEMA_VERSION}'."
            )
        if not isinstance(self.allow_unverified_unit, bool):
            raise AnnotationValidationError("allow_unverified_unit must be a bool.")

        case_id = validate_deidentified_research_id(self.research_case_id, "research_case_id")
        ann_id = _require_non_empty_str(self.annotation_id, "annotation_id")
        rater = validate_deidentified_research_id(self.annotator_code, "annotator_code")

        if not isinstance(self.landmark_type, LandmarkType):
            try:
                lm_enum = LandmarkType(self.landmark_type)
            except ValueError as exc:
                raise AnnotationValidationError(f"Unsupported landmark_type: {self.landmark_type!r}") from exc
            object.__setattr__(self, "landmark_type", lm_enum)

        if not isinstance(self.annotation_method, AnnotationMethod):
            try:
                method_enum = AnnotationMethod(self.annotation_method)
            except ValueError as exc:
                raise AnnotationValidationError(f"Unsupported annotation_method: {self.annotation_method!r}") from exc
            object.__setattr__(self, "annotation_method", method_enum)

        if not isinstance(self.status, AnnotationCompletenessStatus):
            try:
                st_enum = AnnotationCompletenessStatus(self.status)
            except ValueError as exc:
                raise AnnotationValidationError(f"Unsupported completeness status: {self.status!r}") from exc
            object.__setattr__(self, "status", st_enum)

        cs, cu, uv = _validate_coord_system_and_unit(
            self.coordinate_system,
            self.coordinate_unit,
            self.unit_verified,
            allow_unverified_unit=(self.allow_unverified_unit or self.status == AnnotationCompletenessStatus.MISSING),
        )

        validated_coords: Optional[Vec3] = None
        if self.status == AnnotationCompletenessStatus.MISSING:
            if self.coordinates is not None:
                raise AnnotationValidationError(
                    f"Landmark '{self.landmark_type.value}' with status='missing' must have coordinates=None."
                )
        elif self.status == AnnotationCompletenessStatus.PRESENT:
            if self.coordinates is None:
                raise AnnotationValidationError(
                    f"Landmark '{self.landmark_type.value}' with status='present' requires non-None 3D coordinates."
                )
            validated_coords = _validate_vec3_annotation(self.coordinates, f"landmark.{self.landmark_type.value}.coordinates")
        else:  # UNCERTAIN
            if self.coordinates is not None:
                validated_coords = _validate_vec3_annotation(self.coordinates, f"landmark.{self.landmark_type.value}.coordinates")

        if self.image_metadata is not None and not isinstance(self.image_metadata, ImageMetadata):
            raise AnnotationValidationError("image_metadata must be an ImageMetadata instance or None.")

        object.__setattr__(self, "research_case_id", case_id)
        object.__setattr__(self, "annotation_id", ann_id)
        object.__setattr__(self, "annotator_code", rater)
        object.__setattr__(self, "coordinate_system", cs)
        object.__setattr__(self, "coordinate_unit", cu)
        object.__setattr__(self, "unit_verified", uv)
        object.__setattr__(self, "coordinates", validated_coords)

    def to_canonical_lps_mm(self) -> Optional[Vec3]:
        """Convert coordinates to canonical DICOM_LPS mm (returns None if missing/no coordinates)."""
        if self.coordinates is None:
            return None
        try:
            return to_canonical_lps_mm(
                self.coordinates,
                coordinate_system=self.coordinate_system,
                coordinate_unit=self.coordinate_unit,
                unit_verified=self.unit_verified,
                name=f"landmark.{self.landmark_type.value}",
            )
        except MorphometryValidationError as exc:
            raise AnnotationValidationError(str(exc)) from exc

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "research_case_id": self.research_case_id,
            "annotation_id": self.annotation_id,
            "annotator_code": self.annotator_code,
            "landmark_type": self.landmark_type.value,
            "coordinates": list(self.coordinates) if self.coordinates is not None else None,
            "coordinate_system": self.coordinate_system,
            "coordinate_unit": self.coordinate_unit,
            "unit_verified": self.unit_verified,
            "image_metadata": self.image_metadata.to_dict() if self.image_metadata is not None else None,
            "annotation_method": self.annotation_method.value,
            "confidence_notes": self.confidence_notes,
            "status": self.status.value,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any], *, allow_unverified_unit: bool = False) -> "LandmarkAnnotation":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("LandmarkAnnotation payload must be a mapping.")
        validate_no_phi_mapping(payload, context="LandmarkAnnotation")
        meta_raw = payload.get("image_metadata")
        meta = ImageMetadata.from_dict(meta_raw) if meta_raw is not None else None
        return cls(
            research_case_id=payload["research_case_id"],
            annotation_id=payload["annotation_id"],
            annotator_code=payload["annotator_code"],
            landmark_type=payload["landmark_type"],
            coordinates=payload.get("coordinates"),
            coordinate_system=payload.get("coordinate_system", COORDINATE_SYSTEM),
            coordinate_unit=payload.get("coordinate_unit", LENGTH_UNIT),
            unit_verified=payload.get("unit_verified", True),
            image_metadata=meta,
            annotation_method=payload.get("annotation_method", AnnotationMethod.MANUAL_CT_SLICE),
            confidence_notes=payload.get("confidence_notes"),
            status=payload.get("status", AnnotationCompletenessStatus.PRESENT),
            schema_version=payload.get("schema_version", ANNOTATION_SCHEMA_VERSION),
            allow_unverified_unit=allow_unverified_unit,
        )


@dataclass(frozen=True)
class ROIAnnotation:
    """
    Lightweight CT region-of-interest / anatomical surface boundary annotation.

    Supports sampled 3D points, mesh face indices, external relative file references
    (never absolute user paths or raw full CT volume blobs), or explicit geometric plane
    references (e.g., native joint line or paleoglenoid/neoglenoid facets).
    """

    research_case_id: str
    annotation_id: str
    annotator_code: str
    roi_type: ROIType
    coordinate_system: str = COORDINATE_SYSTEM
    coordinate_unit: str = LENGTH_UNIT
    unit_verified: bool = True
    points: Optional[Tuple[Vec3, ...]] = None
    faces: Optional[Tuple[Tuple[int, int, int], ...]] = None
    external_reference_path: Optional[str] = None
    point_count: Optional[int] = None
    plane_point: Optional[Vec3] = None
    plane_normal: Optional[Vec3] = None
    excluded_region_verified: Optional[bool] = None
    image_metadata: Optional[ImageMetadata] = None
    annotation_method: AnnotationMethod = AnnotationMethod.MANUAL_3D_MESH
    confidence_notes: Optional[str] = None
    status: AnnotationCompletenessStatus = AnnotationCompletenessStatus.PRESENT
    schema_version: str = ANNOTATION_SCHEMA_VERSION
    allow_unverified_unit: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != ANNOTATION_SCHEMA_VERSION:
            raise AnnotationValidationError(
                f"Unsupported annotation schema_version '{self.schema_version}'; expected '{ANNOTATION_SCHEMA_VERSION}'."
            )
        if not isinstance(self.allow_unverified_unit, bool):
            raise AnnotationValidationError("allow_unverified_unit must be a bool.")

        case_id = validate_deidentified_research_id(self.research_case_id, "research_case_id")
        ann_id = _require_non_empty_str(self.annotation_id, "annotation_id")
        rater = validate_deidentified_research_id(self.annotator_code, "annotator_code")

        if not isinstance(self.roi_type, ROIType):
            try:
                roi_enum = ROIType(self.roi_type)
            except ValueError as exc:
                raise AnnotationValidationError(f"Unsupported roi_type: {self.roi_type!r}") from exc
            object.__setattr__(self, "roi_type", roi_enum)

        if not isinstance(self.annotation_method, AnnotationMethod):
            try:
                method_enum = AnnotationMethod(self.annotation_method)
            except ValueError as exc:
                raise AnnotationValidationError(f"Unsupported annotation_method: {self.annotation_method!r}") from exc
            object.__setattr__(self, "annotation_method", method_enum)

        if not isinstance(self.status, AnnotationCompletenessStatus):
            try:
                st_enum = AnnotationCompletenessStatus(self.status)
            except ValueError as exc:
                raise AnnotationValidationError(f"Unsupported completeness status: {self.status!r}") from exc
            object.__setattr__(self, "status", st_enum)

        cs, cu, uv = _validate_coord_system_and_unit(
            self.coordinate_system,
            self.coordinate_unit,
            self.unit_verified,
            allow_unverified_unit=(self.allow_unverified_unit or self.status == AnnotationCompletenessStatus.MISSING),
        )

        validated_pts: Optional[Tuple[Vec3, ...]] = None
        if self.points is not None:
            validated_pts = tuple(
                _validate_vec3_annotation(pt, f"roi.{self.roi_type.value}.points[{idx}]")
                for idx, pt in enumerate(self.points)
            )

        validated_faces: Optional[Tuple[Tuple[int, int, int], ...]] = None
        if self.faces is not None:
            if validated_pts is None:
                raise AnnotationValidationError("ROI faces cannot be provided without points.")
            n_pts = len(validated_pts)
            face_list: List[Tuple[int, int, int]] = []
            for f_idx, face in enumerate(self.faces):
                if len(face) != 3 or any(isinstance(i, bool) or not isinstance(i, int) for i in face):
                    raise AnnotationValidationError(f"roi.faces[{f_idx}] must contain 3 integer indices.")
                ia, ib, ic = face
                if ia < 0 or ib < 0 or ic < 0 or ia >= n_pts or ib >= n_pts or ic >= n_pts:
                    raise AnnotationValidationError(f"roi.faces[{f_idx}] vertex index out of range.")
                face_list.append((ia, ib, ic))
            validated_faces = tuple(face_list)

        ext_ref: Optional[str] = None
        if self.external_reference_path is not None:
            ext_ref = validate_relative_reference_path(self.external_reference_path, "external_reference_path")

        p_pt = _validate_vec3_annotation(self.plane_point, "plane_point") if self.plane_point is not None else None
        p_norm = _validate_vec3_annotation(self.plane_normal, "plane_normal") if self.plane_normal is not None else None
        if p_norm is not None and vec_norm(p_norm) <= 1e-12:
            raise AnnotationValidationError("ROI plane_normal norm cannot be zero.")

        if self.excluded_region_verified is not None and not isinstance(self.excluded_region_verified, bool):
            raise AnnotationValidationError("excluded_region_verified must be a bool or None.")

        resolved_count = self.point_count
        if resolved_count is not None:
            if isinstance(resolved_count, bool) or not isinstance(resolved_count, int) or resolved_count < 0:
                raise AnnotationValidationError("point_count must be a non-negative integer.")
        elif validated_pts is not None:
            resolved_count = len(validated_pts)

        if self.status == AnnotationCompletenessStatus.PRESENT:
            has_geom = (
                (validated_pts is not None and len(validated_pts) > 0)
                or ext_ref is not None
                or (p_pt is not None and p_norm is not None)
                or (self.excluded_region_verified is True)
            )
            if not has_geom:
                raise AnnotationValidationError(
                    f"ROI '{self.roi_type.value}' with status='present' requires points, "
                    "external_reference_path, plane reference, or excluded_region_verified=True."
                )

        if self.image_metadata is not None and not isinstance(self.image_metadata, ImageMetadata):
            raise AnnotationValidationError("image_metadata must be an ImageMetadata instance or None.")

        object.__setattr__(self, "research_case_id", case_id)
        object.__setattr__(self, "annotation_id", ann_id)
        object.__setattr__(self, "annotator_code", rater)
        object.__setattr__(self, "coordinate_system", cs)
        object.__setattr__(self, "coordinate_unit", cu)
        object.__setattr__(self, "unit_verified", uv)
        object.__setattr__(self, "points", validated_pts)
        object.__setattr__(self, "faces", validated_faces)
        object.__setattr__(self, "external_reference_path", ext_ref)
        object.__setattr__(self, "point_count", resolved_count)
        object.__setattr__(self, "plane_point", p_pt)
        object.__setattr__(self, "plane_normal", p_norm)

    def points_to_canonical_lps_mm(self) -> Optional[Tuple[Vec3, ...]]:
        if self.points is None:
            return None
        try:
            return points_to_canonical_lps_mm(
                self.points,
                coordinate_system=self.coordinate_system,
                coordinate_unit=self.coordinate_unit,
                unit_verified=self.unit_verified,
                name=f"roi.{self.roi_type.value}.points",
            )
        except MorphometryValidationError as exc:
            raise AnnotationValidationError(str(exc)) from exc

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "research_case_id": self.research_case_id,
            "annotation_id": self.annotation_id,
            "annotator_code": self.annotator_code,
            "roi_type": self.roi_type.value,
            "coordinate_system": self.coordinate_system,
            "coordinate_unit": self.coordinate_unit,
            "unit_verified": self.unit_verified,
            "points": [list(p) for p in self.points] if self.points is not None else None,
            "faces": [list(f) for f in self.faces] if self.faces is not None else None,
            "external_reference_path": self.external_reference_path,
            "point_count": self.point_count,
            "plane_point": list(self.plane_point) if self.plane_point is not None else None,
            "plane_normal": list(self.plane_normal) if self.plane_normal is not None else None,
            "excluded_region_verified": self.excluded_region_verified,
            "image_metadata": self.image_metadata.to_dict() if self.image_metadata is not None else None,
            "annotation_method": self.annotation_method.value,
            "confidence_notes": self.confidence_notes,
            "status": self.status.value,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any], *, allow_unverified_unit: bool = False) -> "ROIAnnotation":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("ROIAnnotation payload must be a mapping.")
        validate_no_phi_mapping(payload, context="ROIAnnotation")
        meta_raw = payload.get("image_metadata")
        meta = ImageMetadata.from_dict(meta_raw) if meta_raw is not None else None
        return cls(
            research_case_id=payload["research_case_id"],
            annotation_id=payload["annotation_id"],
            annotator_code=payload["annotator_code"],
            roi_type=payload["roi_type"],
            coordinate_system=payload.get("coordinate_system", COORDINATE_SYSTEM),
            coordinate_unit=payload.get("coordinate_unit", LENGTH_UNIT),
            unit_verified=payload.get("unit_verified", True),
            points=payload.get("points"),
            faces=payload.get("faces"),
            external_reference_path=payload.get("external_reference_path"),
            point_count=payload.get("point_count"),
            plane_point=payload.get("plane_point"),
            plane_normal=payload.get("plane_normal"),
            excluded_region_verified=payload.get("excluded_region_verified"),
            image_metadata=meta,
            annotation_method=payload.get("annotation_method", AnnotationMethod.MANUAL_3D_MESH),
            confidence_notes=payload.get("confidence_notes"),
            status=payload.get("status", AnnotationCompletenessStatus.PRESENT),
            schema_version=payload.get("schema_version", ANNOTATION_SCHEMA_VERSION),
            allow_unverified_unit=allow_unverified_unit,
        )


@dataclass(frozen=True)
class WalchExpertRecord:
    """Explicit expert-confirmed Walch and glenoid erosion morphology annotation."""

    walch_label: str
    annotator_code: str
    annotation_id: str
    reviewed_at_iso: str
    biconcave_neoglenoid_present: Optional[bool] = None
    central_erosion_depth_mm: Optional[float] = None
    dysplastic_glenoid_morphology: Optional[bool] = None
    notes: Optional[str] = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.walch_label, "walch_label")
        validate_deidentified_research_id(self.annotator_code, "annotator_code")
        _require_non_empty_str(self.annotation_id, "annotation_id")
        _require_non_empty_str(self.reviewed_at_iso, "reviewed_at_iso")
        for flag_name in ("biconcave_neoglenoid_present", "dysplastic_glenoid_morphology"):
            val = getattr(self, flag_name)
            if val is not None and not isinstance(val, bool):
                raise AnnotationValidationError(f"{flag_name} must be a bool or None.")
        if self.central_erosion_depth_mm is not None:
            try:
                depth = as_finite_float(self.central_erosion_depth_mm, "central_erosion_depth_mm")
            except MorphometryValidationError as exc:
                raise AnnotationValidationError(str(exc)) from exc
            if depth < 0.0:
                raise AnnotationValidationError("central_erosion_depth_mm must be >= 0.")
            object.__setattr__(self, "central_erosion_depth_mm", depth)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "walch_label": self.walch_label,
            "annotator_code": self.annotator_code,
            "annotation_id": self.annotation_id,
            "reviewed_at_iso": self.reviewed_at_iso,
            "biconcave_neoglenoid_present": self.biconcave_neoglenoid_present,
            "central_erosion_depth_mm": self.central_erosion_depth_mm,
            "dysplastic_glenoid_morphology": self.dysplastic_glenoid_morphology,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "WalchExpertRecord":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("WalchExpertRecord payload must be a mapping.")
        validate_no_phi_mapping(payload, context="WalchExpertRecord")
        return cls(
            walch_label=payload["walch_label"],
            annotator_code=payload["annotator_code"],
            annotation_id=payload["annotation_id"],
            reviewed_at_iso=payload["reviewed_at_iso"],
            biconcave_neoglenoid_present=payload.get("biconcave_neoglenoid_present"),
            central_erosion_depth_mm=payload.get("central_erosion_depth_mm"),
            dysplastic_glenoid_morphology=payload.get("dysplastic_glenoid_morphology"),
            notes=payload.get("notes"),
        )


@dataclass(frozen=True)
class CaseAnnotationBundle:
    """
    Complete set of landmarks, ROIs, image metadata, and optional expert reference scalars
    for one de-identified research case, annotator, and annotation session.
    """

    research_case_id: str
    annotator_code: str
    annotation_session_id: str
    side: Optional[AnatomicalSide] = None
    landmarks: Tuple[LandmarkAnnotation, ...] = ()
    rois: Tuple[ROIAnnotation, ...] = ()
    image_metadata: Optional[ImageMetadata] = None
    walch_expert: Optional[WalchExpertRecord] = None
    reference_scalars: Optional[Dict[str, float]] = None
    is_synthetic: bool = False
    schema_version: str = ANNOTATION_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != ANNOTATION_SCHEMA_VERSION:
            raise AnnotationValidationError(
                f"Unsupported schema_version '{self.schema_version}'; expected '{ANNOTATION_SCHEMA_VERSION}'."
            )
        if not isinstance(self.is_synthetic, bool):
            raise AnnotationValidationError("is_synthetic must be a bool.")

        case_id = validate_deidentified_research_id(self.research_case_id, "research_case_id")
        rater = validate_deidentified_research_id(self.annotator_code, "annotator_code")
        session_id = validate_deidentified_research_id(self.annotation_session_id, "annotation_session_id")
        object.__setattr__(self, "research_case_id", case_id)
        object.__setattr__(self, "annotator_code", rater)
        object.__setattr__(self, "annotation_session_id", session_id)

        if self.side is not None and not isinstance(self.side, AnatomicalSide):
            try:
                object.__setattr__(self, "side", AnatomicalSide(str(self.side).lower()))
            except ValueError as exc:
                raise AnnotationValidationError(f"side must be 'left' or 'right' (got {self.side!r}).") from exc

        lm_tuple = tuple(self.landmarks)
        seen_lm: set[LandmarkType] = set()
        seen_ann_ids: set[str] = set()
        for lm in lm_tuple:
            if not isinstance(lm, LandmarkAnnotation):
                raise AnnotationValidationError("All landmarks entries must be LandmarkAnnotation instances.")
            if lm.research_case_id != case_id:
                raise AnnotationValidationError(
                    f"Landmark '{lm.annotation_id}' case '{lm.research_case_id}' conflicts with bundle case '{case_id}'."
                )
            if lm.landmark_type in seen_lm:
                raise AnnotationValidationError(
                    f"Conflicting duplicate landmark_type '{lm.landmark_type.value}' in bundle '{case_id}/{session_id}'."
                )
            if lm.annotation_id in seen_ann_ids:
                raise AnnotationValidationError(f"Duplicate annotation_id '{lm.annotation_id}' in bundle.")
            seen_lm.add(lm.landmark_type)
            seen_ann_ids.add(lm.annotation_id)
        object.__setattr__(self, "landmarks", lm_tuple)

        roi_tuple = tuple(self.rois)
        seen_roi: set[ROIType] = set()
        for roi in roi_tuple:
            if not isinstance(roi, ROIAnnotation):
                raise AnnotationValidationError("All rois entries must be ROIAnnotation instances.")
            if roi.research_case_id != case_id:
                raise AnnotationValidationError(
                    f"ROI '{roi.annotation_id}' case '{roi.research_case_id}' conflicts with bundle case '{case_id}'."
                )
            if roi.roi_type in seen_roi:
                raise AnnotationValidationError(
                    f"Conflicting duplicate roi_type '{roi.roi_type.value}' in bundle '{case_id}/{session_id}'."
                )
            if roi.annotation_id in seen_ann_ids:
                raise AnnotationValidationError(f"Duplicate annotation_id '{roi.annotation_id}' in bundle.")
            seen_roi.add(roi.roi_type)
            seen_ann_ids.add(roi.annotation_id)
        object.__setattr__(self, "rois", roi_tuple)

        if self.image_metadata is not None and not isinstance(self.image_metadata, ImageMetadata):
            raise AnnotationValidationError("image_metadata must be an ImageMetadata instance or None.")
        if self.walch_expert is not None and not isinstance(self.walch_expert, WalchExpertRecord):
            raise AnnotationValidationError("walch_expert must be a WalchExpertRecord instance or None.")

        if self.reference_scalars is not None:
            if not isinstance(self.reference_scalars, Mapping):
                raise AnnotationValidationError("reference_scalars must be a mapping or None.")
            clean_scalars: Dict[str, float] = {}
            for k, v in self.reference_scalars.items():
                if not isinstance(k, str) or not k.strip():
                    raise AnnotationValidationError("reference_scalars keys must be non-empty strings.")
                try:
                    clean_scalars[k] = as_finite_float(v, f"reference_scalars[{k!r}]")
                except MorphometryValidationError as exc:
                    raise AnnotationValidationError(str(exc)) from exc
            object.__setattr__(self, "reference_scalars", clean_scalars)

    def get_landmark(self, landmark_type: LandmarkType) -> Optional[LandmarkAnnotation]:
        for lm in self.landmarks:
            if lm.landmark_type == landmark_type:
                return lm
        return None

    def get_roi(self, roi_type: ROIType) -> Optional[ROIAnnotation]:
        for roi in self.rois:
            if roi.roi_type == roi_type:
                return roi
        return None

    def to_anatomical_landmark_set(self, *, include_uncertain: bool = False) -> AnatomicalLandmarkSet:
        """
        Convert verified present landmarks to canonical DICOM_LPS mm `AnatomicalLandmarkSet`.
        Never silently substitutes missing landmarks.
        """
        coords_by_field: Dict[str, Vec3] = {}
        mapping = {
            LandmarkType.GLENOID_CENTER: "glenoid_center_mm",
            LandmarkType.GLENOID_SUPERIOR: "glenoid_superior_mm",
            LandmarkType.GLENOID_INFERIOR: "glenoid_inferior_mm",
            LandmarkType.GLENOID_ANTERIOR: "glenoid_anterior_mm",
            LandmarkType.GLENOID_POSTERIOR: "glenoid_posterior_mm",
            LandmarkType.TRIGONUM_SCAPULAE: "trigonum_scapulae_mm",
            LandmarkType.INFERIOR_ANGLE: "inferior_angle_mm",
            LandmarkType.SUPRASPINATUS_FOSSA_MEDIAL: "supraspinatus_fossa_medial_mm",
            LandmarkType.SUPRASPINATUS_FOSSA_LATERAL: "supraspinatus_fossa_lateral_mm",
            LandmarkType.HUMERAL_HEAD_CENTER: "humeral_head_center_mm",
        }
        notes: List[str] = []
        for lm in self.landmarks:
            if lm.status == AnnotationCompletenessStatus.MISSING:
                notes.append(f"Landmark '{lm.landmark_type.value}' explicitly marked MISSING.")
                continue
            if lm.status == AnnotationCompletenessStatus.UNCERTAIN and not include_uncertain:
                notes.append(f"Landmark '{lm.landmark_type.value}' marked UNCERTAIN and excluded.")
                continue
            pt_lps = lm.to_canonical_lps_mm()
            if pt_lps is not None:
                field_name = mapping[lm.landmark_type]
                coords_by_field[field_name] = pt_lps

        return AnatomicalLandmarkSet(
            side=self.side,
            provenance_notes=tuple(notes),
            **coords_by_field,  # type: ignore[arg-type]
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "research_case_id": self.research_case_id,
            "annotator_code": self.annotator_code,
            "annotation_session_id": self.annotation_session_id,
            "side": self.side.value if self.side is not None else None,
            "landmarks": [lm.to_dict() for lm in self.landmarks],
            "rois": [roi.to_dict() for roi in self.rois],
            "image_metadata": self.image_metadata.to_dict() if self.image_metadata is not None else None,
            "walch_expert": self.walch_expert.to_dict() if self.walch_expert is not None else None,
            "reference_scalars": dict(self.reference_scalars) if self.reference_scalars is not None else None,
            "is_synthetic": self.is_synthetic,
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any], *, allow_unverified_unit: bool = False) -> "CaseAnnotationBundle":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("CaseAnnotationBundle payload must be a mapping.")
        validate_no_phi_mapping(payload, context="CaseAnnotationBundle")
        meta_raw = payload.get("image_metadata")
        walch_raw = payload.get("walch_expert")
        landmarks = tuple(
            LandmarkAnnotation.from_dict(item, allow_unverified_unit=allow_unverified_unit)
            for item in payload.get("landmarks", ())
        )
        rois = tuple(
            ROIAnnotation.from_dict(item, allow_unverified_unit=allow_unverified_unit)
            for item in payload.get("rois", ())
        )
        return cls(
            research_case_id=payload["research_case_id"],
            annotator_code=payload["annotator_code"],
            annotation_session_id=payload["annotation_session_id"],
            side=payload.get("side"),
            landmarks=landmarks,
            rois=rois,
            image_metadata=ImageMetadata.from_dict(meta_raw) if meta_raw is not None else None,
            walch_expert=WalchExpertRecord.from_dict(walch_raw) if walch_raw is not None else None,
            reference_scalars=payload.get("reference_scalars"),
            is_synthetic=payload.get("is_synthetic", False),
            schema_version=payload.get("schema_version", ANNOTATION_SCHEMA_VERSION),
        )

    @classmethod
    def from_json(cls, json_text: str, *, allow_unverified_unit: bool = False) -> "CaseAnnotationBundle":
        if not isinstance(json_text, str):
            raise AnnotationValidationError("json_text must be a string.")
        try:
            data = json.loads(json_text)
        except json.JSONDecodeError as exc:
            raise AnnotationValidationError(f"Invalid annotation JSON: {exc}") from exc
        return cls.from_dict(data, allow_unverified_unit=allow_unverified_unit)
