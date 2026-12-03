"""
Metadata-only research dataset manifest preparation and tracking for CT shoulder
validation cohorts.

Strict safety and memory guarantees (Windows 6 GB RAM safe):
- Tracks only metadata, de-identified research IDs, relative file references, missing-data
  rates, coordinate/unit provenance, and QC/inclusion statuses.
- Never loads full CT imaging volumes, copies DICOM trees, or stores PHI.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.clinical_morphometry import serialize_dataclass

from .annotation_schema import (
    AnnotationCompletenessStatus,
    AnnotationValidationError,
    CaseAnnotationBundle,
    LandmarkType,
    ROIType,
    validate_deidentified_research_id,
    validate_no_phi_mapping,
    validate_relative_reference_path,
)
from .quality_control import CaseQCReport, QCStatus, run_annotation_qc

DATASET_MANIFEST_VERSION = "1.0.0"


class InclusionStatus(str, Enum):
    INCLUDED = "included"
    EXCLUDED = "excluded"
    PENDING_REVIEW = "pending_review"


@dataclass(frozen=True)
class AnnotationManifestEntry:
    """Metadata summary for one de-identified annotation session bundle."""

    research_case_id: str
    annotator_code: str
    annotation_session_id: str
    schema_version: str
    landmark_count: int
    present_landmark_count: int
    missing_landmark_count: int
    uncertain_landmark_count: int
    roi_count: int
    present_roi_count: int
    coordinate_systems: Tuple[str, ...]
    coordinate_units: Tuple[str, ...]
    all_units_verified: bool
    is_synthetic: bool
    qc_status: str
    relative_annotation_path: Optional[str] = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "research_case_id",
            validate_deidentified_research_id(self.research_case_id, "research_case_id"),
        )
        object.__setattr__(
            self,
            "annotator_code",
            validate_deidentified_research_id(self.annotator_code, "annotator_code"),
        )
        object.__setattr__(
            self,
            "annotation_session_id",
            validate_deidentified_research_id(self.annotation_session_id, "annotation_session_id"),
        )
        if self.relative_annotation_path is not None:
            object.__setattr__(
                self,
                "relative_annotation_path",
                validate_relative_reference_path(self.relative_annotation_path, "relative_annotation_path"),
            )

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "AnnotationManifestEntry":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("AnnotationManifestEntry payload must be a mapping.")
        validate_no_phi_mapping(payload, context="AnnotationManifestEntry")
        return cls(
            research_case_id=payload["research_case_id"],
            annotator_code=payload["annotator_code"],
            annotation_session_id=payload["annotation_session_id"],
            schema_version=payload["schema_version"],
            landmark_count=int(payload["landmark_count"]),
            present_landmark_count=int(payload["present_landmark_count"]),
            missing_landmark_count=int(payload["missing_landmark_count"]),
            uncertain_landmark_count=int(payload["uncertain_landmark_count"]),
            roi_count=int(payload["roi_count"]),
            present_roi_count=int(payload["present_roi_count"]),
            coordinate_systems=tuple(payload["coordinate_systems"]),
            coordinate_units=tuple(payload["coordinate_units"]),
            all_units_verified=bool(payload["all_units_verified"]),
            is_synthetic=bool(payload["is_synthetic"]),
            qc_status=str(payload["qc_status"]),
            relative_annotation_path=payload.get("relative_annotation_path"),
        )


@dataclass(frozen=True)
class CaseManifestEntry:
    """Case-level cohort tracking entry with relative imaging paths, completeness, and inclusion status."""

    research_case_id: str
    side: Optional[str]
    relative_imaging_refs: Tuple[str, ...]
    annotation_session_count: int
    annotator_codes: Tuple[str, ...]
    available_landmarks: Tuple[str, ...]
    missing_landmarks: Tuple[str, ...]
    uncertain_landmarks: Tuple[str, ...]
    available_rois: Tuple[str, ...]
    missing_or_unannotated_rois: Tuple[str, ...]
    coordinate_systems_seen: Tuple[str, ...]
    units_seen: Tuple[str, ...]
    all_units_verified: bool
    is_synthetic: bool
    qc_status: str
    inclusion_status: InclusionStatus
    exclusion_reasons: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "research_case_id",
            validate_deidentified_research_id(self.research_case_id, "research_case_id"),
        )
        validated_refs = tuple(
            validate_relative_reference_path(ref, f"relative_imaging_refs[{idx}]")
            for idx, ref in enumerate(self.relative_imaging_refs)
        )
        object.__setattr__(self, "relative_imaging_refs", validated_refs)
        if not isinstance(self.inclusion_status, InclusionStatus):
            try:
                object.__setattr__(self, "inclusion_status", InclusionStatus(self.inclusion_status))
            except ValueError as exc:
                raise AnnotationValidationError(f"Invalid inclusion_status: {self.inclusion_status!r}") from exc

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "CaseManifestEntry":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("CaseManifestEntry payload must be a mapping.")
        validate_no_phi_mapping(payload, context="CaseManifestEntry")
        return cls(
            research_case_id=payload["research_case_id"],
            side=payload.get("side"),
            relative_imaging_refs=tuple(payload.get("relative_imaging_refs", ())),
            annotation_session_count=int(payload["annotation_session_count"]),
            annotator_codes=tuple(payload.get("annotator_codes", ())),
            available_landmarks=tuple(payload.get("available_landmarks", ())),
            missing_landmarks=tuple(payload.get("missing_landmarks", ())),
            uncertain_landmarks=tuple(payload.get("uncertain_landmarks", ())),
            available_rois=tuple(payload.get("available_rois", ())),
            missing_or_unannotated_rois=tuple(payload.get("missing_or_unannotated_rois", ())),
            coordinate_systems_seen=tuple(payload.get("coordinate_systems_seen", ())),
            units_seen=tuple(payload.get("units_seen", ())),
            all_units_verified=bool(payload["all_units_verified"]),
            is_synthetic=bool(payload["is_synthetic"]),
            qc_status=str(payload["qc_status"]),
            inclusion_status=payload["inclusion_status"],
            exclusion_reasons=tuple(payload.get("exclusion_reasons", ())),
        )


@dataclass(frozen=True)
class DatasetManifest:
    """Versioned, PHI-free metadata manifest for a ShoulderTwin validation cohort."""

    manifest_version: str
    dataset_name: str
    dataset_version: str
    created_at_iso: str
    description: str
    num_cases: int
    num_annotations: int
    included_case_count: int
    excluded_case_count: int
    pending_review_case_count: int
    has_synthetic_cases: bool
    has_real_ct_cases: bool
    landmark_missing_rates: Dict[str, float]
    roi_availability_rates: Dict[str, float]
    qc_status_counts: Dict[str, int]
    cases: Tuple[CaseManifestEntry, ...]
    annotations: Tuple[AnnotationManifestEntry, ...]
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "DatasetManifest":
        if not isinstance(payload, Mapping):
            raise AnnotationValidationError("DatasetManifest payload must be a mapping.")
        validate_no_phi_mapping(payload, context="DatasetManifest")
        if payload.get("manifest_version") != DATASET_MANIFEST_VERSION:
            raise AnnotationValidationError(
                f"Unsupported manifest_version '{payload.get('manifest_version')}'; expected '{DATASET_MANIFEST_VERSION}'."
            )
        cases = tuple(CaseManifestEntry.from_dict(c) for c in payload.get("cases", ()))
        annotations = tuple(AnnotationManifestEntry.from_dict(a) for a in payload.get("annotations", ()))
        return cls(
            manifest_version=payload["manifest_version"],
            dataset_name=str(payload["dataset_name"]),
            dataset_version=str(payload["dataset_version"]),
            created_at_iso=str(payload["created_at_iso"]),
            description=str(payload["description"]),
            num_cases=int(payload["num_cases"]),
            num_annotations=int(payload["num_annotations"]),
            included_case_count=int(payload["included_case_count"]),
            excluded_case_count=int(payload["excluded_case_count"]),
            pending_review_case_count=int(payload["pending_review_case_count"]),
            has_synthetic_cases=bool(payload["has_synthetic_cases"]),
            has_real_ct_cases=bool(payload["has_real_ct_cases"]),
            landmark_missing_rates={str(k): float(v) for k, v in payload["landmark_missing_rates"].items()},
            roi_availability_rates={str(k): float(v) for k, v in payload["roi_availability_rates"].items()},
            qc_status_counts={str(k): int(v) for k, v in payload["qc_status_counts"].items()},
            cases=cases,
            annotations=annotations,
            notes=tuple(str(n) for n in payload.get("notes", ())),
        )

    @classmethod
    def from_json(cls, json_text: str) -> "DatasetManifest":
        if not isinstance(json_text, str):
            raise AnnotationValidationError("json_text must be a string.")
        try:
            data = json.loads(json_text)
        except json.JSONDecodeError as exc:
            raise AnnotationValidationError(f"Invalid manifest JSON: {exc}") from exc
        return cls.from_dict(data)


def _worst_qc_status(statuses: Sequence[str]) -> str:
    order = {
        QCStatus.FAIL.value: 3,
        QCStatus.WARNING.value: 2,
        QCStatus.NOT_ASSESSED.value: 1,
        QCStatus.PASS.value: 0,
    }
    if not statuses:
        return QCStatus.NOT_ASSESSED.value
    return max(statuses, key=lambda s: order.get(s, 1))


def build_dataset_manifest(
    bundles: Sequence[CaseAnnotationBundle],
    *,
    qc_reports: Optional[Sequence[CaseQCReport]] = None,
    relative_imaging_refs_by_case: Optional[Mapping[str, Sequence[str]]] = None,
    relative_annotation_paths: Optional[Mapping[Tuple[str, str, str], str]] = None,
    explicit_exclusions: Optional[Mapping[str, str]] = None,
    dataset_name: str = "shouldertwin_validation_cohort",
    dataset_version: str = "0.1.0",
    created_at_iso: Optional[str] = None,
    description: str = "Metadata-only CT annotation cohort manifest (no raw volumes or PHI stored).",
    exclude_on_qc_fail: bool = True,
    exclude_on_qc_warning: bool = False,
    notes: Sequence[str] = (),
) -> DatasetManifest:
    """
    Construct a versioned metadata-only `DatasetManifest` from annotation bundles and QC reports.
    """
    if qc_reports is not None and len(qc_reports) != len(bundles):
        raise AnnotationValidationError("qc_reports length must match bundles length.")
    if not isinstance(dataset_name, str) or not dataset_name.strip():
        raise AnnotationValidationError("dataset_name must be a non-empty string.")
    if not isinstance(dataset_version, str) or not dataset_version.strip():
        raise AnnotationValidationError("dataset_version must be a non-empty string.")

    resolved_qc: List[CaseQCReport] = (
        list(qc_reports) if qc_reports is not None else [run_annotation_qc(b) for b in bundles]
    )
    timestamp = created_at_iso or datetime.now(timezone.utc).isoformat()
    img_refs_map = relative_imaging_refs_by_case or {}
    ann_paths_map = relative_annotation_paths or {}
    manual_excl = explicit_exclusions or {}

    annotation_entries: List[AnnotationManifestEntry] = []
    by_case: Dict[str, List[Tuple[CaseAnnotationBundle, CaseQCReport]]] = {}
    qc_counts: Dict[str, int] = {s.value: 0 for s in QCStatus}

    for bundle, qc in zip(bundles, resolved_qc):
        if (
            qc.research_case_id != bundle.research_case_id
            or qc.annotator_code != bundle.annotator_code
            or qc.annotation_session_id != bundle.annotation_session_id
        ):
            raise AnnotationValidationError(
                f"QC report ({qc.research_case_id}/{qc.annotator_code}/{qc.annotation_session_id}) "
                f"does not match bundle ({bundle.research_case_id}/{bundle.annotator_code}/{bundle.annotation_session_id})."
            )

        qc_counts[qc.overall_status.value] = qc_counts.get(qc.overall_status.value, 0) + 1
        present_lm = sum(1 for lm in bundle.landmarks if lm.status == AnnotationCompletenessStatus.PRESENT)
        missing_lm = sum(1 for lm in bundle.landmarks if lm.status == AnnotationCompletenessStatus.MISSING)
        uncertain_lm = sum(1 for lm in bundle.landmarks if lm.status == AnnotationCompletenessStatus.UNCERTAIN)
        present_roi = sum(1 for r in bundle.rois if r.status == AnnotationCompletenessStatus.PRESENT)

        coords = sorted(
            {lm.coordinate_system for lm in bundle.landmarks}
            | {r.coordinate_system for r in bundle.rois}
            | ({bundle.image_metadata.coordinate_system} if bundle.image_metadata else set())
        )
        units = sorted(
            {lm.coordinate_unit for lm in bundle.landmarks if lm.status != AnnotationCompletenessStatus.MISSING}
            | {r.coordinate_unit for r in bundle.rois if r.status != AnnotationCompletenessStatus.MISSING}
            | ({bundle.image_metadata.coordinate_unit} if bundle.image_metadata else set())
        )
        all_verified = (
            all(lm.unit_verified for lm in bundle.landmarks if lm.status != AnnotationCompletenessStatus.MISSING)
            and all(r.unit_verified for r in bundle.rois if r.status != AnnotationCompletenessStatus.MISSING)
            and (bundle.image_metadata.unit_verified if bundle.image_metadata else True)
        )
        rel_ann = ann_paths_map.get(
            (bundle.research_case_id, bundle.annotator_code, bundle.annotation_session_id)
        )

        annotation_entries.append(
            AnnotationManifestEntry(
                research_case_id=bundle.research_case_id,
                annotator_code=bundle.annotator_code,
                annotation_session_id=bundle.annotation_session_id,
                schema_version=bundle.schema_version,
                landmark_count=len(bundle.landmarks),
                present_landmark_count=present_lm,
                missing_landmark_count=missing_lm,
                uncertain_landmark_count=uncertain_lm,
                roi_count=len(bundle.rois),
                present_roi_count=present_roi,
                coordinate_systems=tuple(coords),
                coordinate_units=tuple(units),
                all_units_verified=all_verified,
                is_synthetic=bundle.is_synthetic,
                qc_status=qc.overall_status.value,
                relative_annotation_path=rel_ann,
            )
        )
        by_case.setdefault(bundle.research_case_id, []).append((bundle, qc))

    case_entries: List[CaseManifestEntry] = []
    all_lm_types = [lt.value for lt in LandmarkType]
    all_roi_types = [rt.value for rt in ROIType]
    lm_missing_counts: Dict[str, int] = {k: 0 for k in all_lm_types}
    roi_present_counts: Dict[str, int] = {k: 0 for k in all_roi_types}

    for case_id in sorted(by_case.keys()):
        pairs = by_case[case_id]
        sides = {b.side.value for b, _ in pairs if b.side is not None}
        if len(sides) > 1:
            raise AnnotationValidationError(f"Case '{case_id}' has conflicting anatomical sides across sessions: {sorted(sides)}.")
        side_val = next(iter(sides)) if sides else None

        refs: List[str] = list(img_refs_map.get(case_id, ()))
        for b, _ in pairs:
            if b.image_metadata and b.image_metadata.relative_series_ref:
                refs.append(b.image_metadata.relative_series_ref)
            for roi in b.rois:
                if roi.external_reference_path:
                    refs.append(roi.external_reference_path)
        dedup_refs = tuple(sorted(set(refs)))

        raters = tuple(sorted({b.annotator_code for b, _ in pairs}))
        avail_lm: set[str] = set()
        uncert_lm: set[str] = set()
        avail_roi: set[str] = set()
        coords_seen: set[str] = set()
        units_seen: set[str] = set()
        all_verified_case = True
        any_synth = any(b.is_synthetic for b, _ in pairs)
        qc_statuses_case = [q.overall_status.value for _, q in pairs]

        for b, _ in pairs:
            for lm in b.landmarks:
                if lm.status == AnnotationCompletenessStatus.PRESENT:
                    avail_lm.add(lm.landmark_type.value)
                elif lm.status == AnnotationCompletenessStatus.UNCERTAIN:
                    uncert_lm.add(lm.landmark_type.value)
                coords_seen.add(lm.coordinate_system)
                if lm.status != AnnotationCompletenessStatus.MISSING:
                    units_seen.add(lm.coordinate_unit)
                    if not lm.unit_verified:
                        all_verified_case = False
            for roi in b.rois:
                if roi.status == AnnotationCompletenessStatus.PRESENT:
                    avail_roi.add(roi.roi_type.value)
                coords_seen.add(roi.coordinate_system)
                if roi.status != AnnotationCompletenessStatus.MISSING:
                    units_seen.add(roi.coordinate_unit)
                    if not roi.unit_verified:
                        all_verified_case = False
            if b.image_metadata is not None:
                coords_seen.add(b.image_metadata.coordinate_system)
                units_seen.add(b.image_metadata.coordinate_unit)
                if not b.image_metadata.unit_verified:
                    all_verified_case = False

        missing_lm_list = sorted(lt for lt in all_lm_types if lt not in avail_lm)
        missing_roi_list = sorted(rt for rt in all_roi_types if rt not in avail_roi)
        for lt in missing_lm_list:
            lm_missing_counts[lt] += 1
        for rt in avail_roi:
            if rt in roi_present_counts:
                roi_present_counts[rt] += 1

        worst_qc = _worst_qc_status(qc_statuses_case)
        excl_reasons: List[str] = []
        if case_id in manual_excl:
            excl_reasons.append(f"Explicit exclusion: {manual_excl[case_id]}")
        if not all_verified_case:
            excl_reasons.append("Contains unverified physical length unit metadata.")
        if exclude_on_qc_fail and worst_qc == QCStatus.FAIL.value:
            excl_reasons.append("Automated annotation QC status is FAIL.")
        if exclude_on_qc_warning and worst_qc == QCStatus.WARNING.value:
            excl_reasons.append("Automated annotation QC status is WARNING.")

        if excl_reasons:
            incl_status = InclusionStatus.EXCLUDED
        elif worst_qc == QCStatus.WARNING.value:
            incl_status = InclusionStatus.PENDING_REVIEW
        else:
            incl_status = InclusionStatus.INCLUDED

        case_entries.append(
            CaseManifestEntry(
                research_case_id=case_id,
                side=side_val,
                relative_imaging_refs=dedup_refs,
                annotation_session_count=len(pairs),
                annotator_codes=raters,
                available_landmarks=tuple(sorted(avail_lm)),
                missing_landmarks=tuple(missing_lm_list),
                uncertain_landmarks=tuple(sorted(uncert_lm)),
                available_rois=tuple(sorted(avail_roi)),
                missing_or_unannotated_rois=tuple(missing_roi_list),
                coordinate_systems_seen=tuple(sorted(coords_seen)),
                units_seen=tuple(sorted(units_seen)),
                all_units_verified=all_verified_case,
                is_synthetic=any_synth,
                qc_status=worst_qc,
                inclusion_status=incl_status,
                exclusion_reasons=tuple(excl_reasons),
            )
        )

    n_cases = len(case_entries)
    lm_missing_rates = {
        k: (lm_missing_counts[k] / float(n_cases)) if n_cases > 0 else 0.0 for k in all_lm_types
    }
    roi_avail_rates = {
        k: (roi_present_counts[k] / float(n_cases)) if n_cases > 0 else 0.0 for k in all_roi_types
    }

    incl_cnt = sum(1 for c in case_entries if c.inclusion_status == InclusionStatus.INCLUDED)
    excl_cnt = sum(1 for c in case_entries if c.inclusion_status == InclusionStatus.EXCLUDED)
    pend_cnt = sum(1 for c in case_entries if c.inclusion_status == InclusionStatus.PENDING_REVIEW)

    return DatasetManifest(
        manifest_version=DATASET_MANIFEST_VERSION,
        dataset_name=dataset_name.strip(),
        dataset_version=dataset_version.strip(),
        created_at_iso=timestamp,
        description=description,
        num_cases=n_cases,
        num_annotations=len(annotation_entries),
        included_case_count=incl_cnt,
        excluded_case_count=excl_cnt,
        pending_review_case_count=pend_cnt,
        has_synthetic_cases=any(b.is_synthetic for b in bundles),
        has_real_ct_cases=any(not b.is_synthetic for b in bundles),
        landmark_missing_rates=lm_missing_rates,
        roi_availability_rates=roi_avail_rates,
        qc_status_counts=qc_counts,
        cases=tuple(case_entries),
        annotations=tuple(annotation_entries),
        notes=tuple(notes),
    )
