"""
Machine-readable dataset manifest, semantic label mapping, and strict ingestion QC.

Enforces:
- Explicit semantic label mapping: {0: background, 1: scapula, 2: humerus, 3: clavicle}.
- Fail-closed rejection of unknown label IDs, coordinate mismatches, and PHI metadata.
- Detection of empty masks, missing/degenerate slices, file truncation / checksum mismatches,
  dimension/spacing/affine mismatches, duplicate scans (file hash), and duplicate patient scans.
- Explicit exclusion log retaining every excluded subject/scan rather than dropping silently.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import IntEnum
import hashlib
import json
import math
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    CTVolume,
    CompactMask3D,
    compute_file_sha256,
)

_DISALLOWED_PHI_TOKENS = (
    "patient_name",
    "patientname",
    "dob",
    "date_of_birth",
    "birthdate",
    "hospital_id",
    "mrn",
    "medical_record_number",
    "ssn",
)


def _contains_phi_token(text: str) -> bool:
    low = text.strip().lower()
    return any(tok in low for tok in _DISALLOWED_PHI_TOKENS)

from .dataset_registry import AnnotationProvenance, DatasetEligibilityStatus


DATASET_MANIFEST_VERSION = "1.0.0-p4"


class SemanticLabel(IntEnum):
    BACKGROUND = 0
    SCAPULA = 1
    HUMERUS = 2
    CLAVICLE = 3


class IngestionValidationError(ValueError):
    """Raised when semantic label mappings or dataset manifest records are malformed."""


def compute_mask_sha256(mask: CompactMask3D) -> str:
    """Compute a deterministic SHA-256 over canonical mask shape + raw bytes."""
    h = hashlib.sha256()
    h.update(f"{mask.shape[0]}x{mask.shape[1]}x{mask.shape[2]}:".encode("ascii"))
    h.update(mask.raw_bytes)
    return h.hexdigest()


def compute_volume_sha256(volume: CTVolume) -> str:
    """Compute a deterministic SHA-256 over CTVolume shape, spacing, origin, cosines, and raw voxel bytes."""
    h = hashlib.sha256()
    header = (
        f"{volume.shape}|{volume.spacing_mm}|{volume.origin_lps_mm}|"
        f"{volume.row_direction_lps}|{volume.col_direction_lps}|{volume.normal_direction_lps}|"
    )
    h.update(header.encode("ascii"))
    h.update(volume.data.raw_array.tobytes())
    return h.hexdigest()


def map_source_label_ids(
    present_label_ids: Sequence[int],
    source_to_semantic: Mapping[int, SemanticLabel],
) -> Dict[int, SemanticLabel]:
    """
    Validate that every non-zero label ID present in a source segmentation mask is explicitly
    mapped to a `SemanticLabel`. Rejects any unmapped/unknown label IDs instead of guessing.
    """
    validated_map: Dict[int, SemanticLabel] = {0: SemanticLabel.BACKGROUND}
    for k, v in source_to_semantic.items():
        if isinstance(k, bool) or not isinstance(k, int) or k < 0:
            raise IngestionValidationError(f"Source label ID must be non-negative int (got {k!r}).")
        if not isinstance(v, SemanticLabel):
            raise IngestionValidationError(f"Mapped target must be SemanticLabel (got {v!r}).")
        validated_map[k] = v

    for raw_id in present_label_ids:
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            raise IngestionValidationError(f"Mask label ID must be integer, not {type(raw_id).__name__}.")
        if raw_id not in validated_map:
            raise IngestionValidationError(
                f"Unknown source label ID {raw_id} encountered; add an explicit mapping or exclude scan."
            )
    return validated_map


@dataclass(frozen=True)
class ClassVolumeStats:
    """Voxel count and physical volume (mm^3) for one semantic bone class."""

    semantic_class: str
    voxel_count: int
    volume_mm3: float


@dataclass(frozen=True)
class IngestedScanRecord:
    """Validated, QC-passed subject/scan record included in the clean training/eval manifest."""

    patient_id: str
    scan_id: str
    dataset_key: str
    annotation_provenance: AnnotationProvenance
    coordinate_system: str
    length_unit: str
    ras_to_lps_converted: bool
    volume_shape_zyx: Tuple[int, int, int]
    spacing_mm: Tuple[float, float, float]
    origin_lps_mm: Tuple[float, float, float]
    orientation_cosines_6: Tuple[float, float, float, float, float, float]
    laterality: Optional[str]
    pathology_group: Optional[str]
    scanner_site: Optional[str]
    image_path: str
    mask_paths: Dict[str, str]
    image_sha256: str
    mask_sha256s: Dict[str, str]
    class_stats: Tuple[ClassVolumeStats, ...]
    warnings: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if _contains_phi_token(self.patient_id) or _contains_phi_token(self.scan_id):
            raise IngestionValidationError("patient_id and scan_id must be de-identified codes.")
        if self.coordinate_system != COORDINATE_SYSTEM or self.length_unit != LENGTH_UNIT:
            raise IngestionValidationError("IngestedScanRecord must be canonicalized in DICOM_LPS / mm.")
        if len(self.volume_shape_zyx) != 3 or any(v <= 0 for v in self.volume_shape_zyx):
            raise IngestionValidationError("Invalid volume_shape_zyx.")
        if len(self.spacing_mm) != 3 or any((not math.isfinite(s) or s <= 0.0) for s in self.spacing_mm):
            raise IngestionValidationError("spacing_mm must have 3 finite positive floats.")

    def spacing_bucket(self) -> str:
        z_sp = self.spacing_mm[0]
        if z_sp <= 1.25:
            return "thin_le_1.25mm"
        if z_sp <= 2.5:
            return "medium_1.25_2.5mm"
        return "thick_gt_2.5mm"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["annotation_provenance"] = self.annotation_provenance.value
        d["volume_shape_zyx"] = list(self.volume_shape_zyx)
        d["spacing_mm"] = list(self.spacing_mm)
        d["origin_lps_mm"] = list(self.origin_lps_mm)
        d["orientation_cosines_6"] = list(self.orientation_cosines_6)
        d["class_stats"] = [asdict(cs) for cs in self.class_stats]
        d["warnings"] = list(self.warnings)
        return d


@dataclass(frozen=True)
class ExclusionLogEntry:
    """Explicit record for every rejected/excluded scan during dataset ingestion QC."""

    patient_id: str
    scan_id: str
    dataset_key: str
    reason_code: str
    reason_detail: str
    source_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DatasetSummaryReport:
    """Aggregate QC & volumetric distribution summary for an ingested cohort."""

    dataset_key: str
    manifest_version: str
    annotation_provenance: AnnotationProvenance
    n_scans_inspected: int
    n_scans_accepted: int
    n_scans_excluded: int
    n_unique_patients_accepted: int
    exclusion_reason_counts: Dict[str, int]
    class_scan_counts: Dict[str, int]
    class_mean_volume_mm3: Dict[str, Optional[float]]
    clinically_validated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["annotation_provenance"] = self.annotation_provenance.value
        return d


@dataclass(frozen=True)
class DatasetManifest:
    """Persisted clean manifest + full exclusion log for reproducible P4 splitting/training."""

    dataset_key: str
    manifest_version: str
    source_version: str
    license_id: str
    annotation_provenance: AnnotationProvenance
    eligibility_status: DatasetEligibilityStatus
    accepted_scans: Tuple[IngestedScanRecord, ...]
    exclusion_log: Tuple[ExclusionLogEntry, ...]
    summary: DatasetSummaryReport

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_key": self.dataset_key,
            "manifest_version": self.manifest_version,
            "source_version": self.source_version,
            "license_id": self.license_id,
            "annotation_provenance": self.annotation_provenance.value,
            "eligibility_status": self.eligibility_status.value,
            "accepted_scans": [s.to_dict() for s in self.accepted_scans],
            "exclusion_log": [e.to_dict() for e in self.exclusion_log],
            "summary": self.summary.to_dict(),
        }


def write_dataset_manifest(manifest: DatasetManifest, output_path: str, *, overwrite: bool = False) -> str:
    if os.path.exists(output_path) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing dataset manifest: {output_path!r}")
    parent = os.path.dirname(os.path.abspath(output_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(manifest.to_dict(), f, indent=2, sort_keys=True)
    return output_path


@dataclass(frozen=True)
class CandidateScanInput:
    """In-memory or file-backed scan candidate submitted to P4 ingestion QC."""

    patient_id: str
    scan_id: str
    volume: Optional[CTVolume]
    class_masks: Dict[SemanticLabel, Optional[CompactMask3D]]
    image_path: str = "in_memory"
    mask_paths: Dict[str, str] = field(default_factory=dict)
    laterality: Optional[str] = None
    pathology_group: Optional[str] = None
    scanner_site: Optional[str] = None
    ras_to_lps_converted: bool = False
    unknown_label_ids_found: Tuple[int, ...] = ()
    declared_file_sha256: Optional[str] = None
    declared_mask_file_paths: Dict[str, str] = field(default_factory=dict)
    min_slices_required: int = 8
    max_empty_slice_tolerance: bool = False
    geometry_mask_specs: Optional[
        Dict[SemanticLabel, Tuple[Tuple[int, int, int], Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float, float, float, float]]]
    ] = None


def _cosine_close(a: Sequence[float], b: Sequence[float], tol: float = 1e-4) -> bool:
    return len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


def ingest_and_qc_cohort(
    candidates: Sequence[CandidateScanInput],
    *,
    dataset_key: str,
    source_version: str,
    license_id: str,
    annotation_provenance: AnnotationProvenance,
    eligibility_status: DatasetEligibilityStatus,
    require_scapula_and_humerus: bool = True,
) -> DatasetManifest:
    """
    Run strict quality control over candidate volumetric scans and produce an immutable
    `DatasetManifest` retaining every excluded case with an explicit `ExclusionLogEntry`.
    """
    accepted: List[IngestedScanRecord] = []
    exclusions: List[ExclusionLogEntry] = []

    seen_image_hashes: Dict[str, str] = {}
    seen_scan_ids: set[str] = set()
    patient_scan_hashes: Dict[str, set[str]] = {}

    for cand in candidates:
        pid = cand.patient_id
        sid = cand.scan_id

        if sid in seen_scan_ids:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="DUPLICATE_SCAN_ID",
                    reason_detail=f"Duplicate scan_id '{sid}' encountered.",
                    source_path=cand.image_path,
                )
            )
            continue
        seen_scan_ids.add(sid)

        if cand.unknown_label_ids_found:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="UNKNOWN_LABEL_IDS",
                    reason_detail=f"Unmapped mask label IDs found: {list(cand.unknown_label_ids_found)}.",
                    source_path=cand.image_path,
                )
            )
            continue

        vol = cand.volume
        if vol is None:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="UNREADABLE_OR_TRUNCATED_VOLUME",
                    reason_detail="Volume payload is missing or failed file decoding.",
                    source_path=cand.image_path,
                )
            )
            continue

        if vol.coordinate_system != COORDINATE_SYSTEM or vol.length_unit != LENGTH_UNIT:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="COORDINATE_CONVENTION_MISMATCH",
                    reason_detail=(
                        f"Expected {COORDINATE_SYSTEM}/{LENGTH_UNIT}, got "
                        f"{vol.coordinate_system}/{vol.length_unit}."
                    ),
                    source_path=cand.image_path,
                )
            )
            continue

        nz, ny, nx = vol.shape
        if nz < cand.min_slices_required or ny < 4 or nx < 4:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="MISSING_OR_INSUFFICIENT_SLICES",
                    reason_detail=f"Volume shape {vol.shape} has fewer than {cand.min_slices_required} z-slices.",
                    source_path=cand.image_path,
                )
            )
            continue

        # Check truncated file vs declared SHA-256 when backed by real file
        img_sha = cand.declared_file_sha256
        if os.path.isfile(cand.image_path):
            actual_sha = compute_file_sha256(cand.image_path)
            if img_sha is not None and actual_sha.lower() != img_sha.lower():
                exclusions.append(
                    ExclusionLogEntry(
                        patient_id=pid,
                        scan_id=sid,
                        dataset_key=dataset_key,
                        reason_code="CHECKSUM_MISMATCH_OR_TRUNCATED_DOWNLOAD",
                        reason_detail=f"Expected SHA-256 {img_sha}, got {actual_sha}.",
                        source_path=cand.image_path,
                    )
                )
                continue
            img_sha = actual_sha
        elif img_sha is None:
            img_sha = compute_volume_sha256(vol)

        # Duplicate image hash detection (same patient OR cross-patient identical volume!)
        if img_sha in seen_image_hashes:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="DUPLICATE_SCAN_CONTENT",
                    reason_detail=f"Identical volume hash {img_sha[:12]} matches prior scan '{seen_image_hashes[img_sha]}'.",
                    source_path=cand.image_path,
                )
            )
            continue

        # Geometry alignment checks against masks
        vol_cos6 = (*vol.row_direction_lps, *vol.col_direction_lps)
        geom_error: Optional[str] = None
        if cand.geometry_mask_specs:
            for lbl, (m_shape, m_sp, m_orig, m_cos6) in cand.geometry_mask_specs.items():
                if m_shape != vol.shape:
                    geom_error = f"Mask '{lbl.name}' shape {m_shape} != volume shape {vol.shape}."
                    break
                if not _cosine_close(m_sp, vol.spacing_mm):
                    geom_error = f"Mask '{lbl.name}' spacing {m_sp} != volume spacing {vol.spacing_mm}."
                    break
                if not _cosine_close(m_orig, vol.origin_lps_mm):
                    geom_error = f"Mask '{lbl.name}' origin {m_orig} != volume origin {vol.origin_lps_mm}."
                    break
                if not _cosine_close(m_cos6, vol_cos6):
                    geom_error = f"Mask '{lbl.name}' orientation cosines {m_cos6} != volume {vol_cos6}."
                    break

        if geom_error is None:
            for lbl, mk in cand.class_masks.items():
                if mk is not None and mk.shape != vol.shape:
                    geom_error = f"Mask '{lbl.name}' array shape {mk.shape} != volume shape {vol.shape}."
                    break

        if geom_error is not None:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="IMAGE_MASK_GRID_MISMATCH",
                    reason_detail=geom_error,
                    source_path=cand.image_path,
                )
            )
            continue

        # Foreground mask presence & volume calculation
        vv_mm3 = vol.spacing_mm[0] * vol.spacing_mm[1] * vol.spacing_mm[2]
        stats_list: List[ClassVolumeStats] = []
        mask_hashes: Dict[str, str] = {}
        mask_paths: Dict[str, str] = dict(cand.mask_paths)
        counts_by_lbl: Dict[SemanticLabel, int] = {}

        for lbl in (SemanticLabel.SCAPULA, SemanticLabel.HUMERUS, SemanticLabel.CLAVICLE):
            mk = cand.class_masks.get(lbl)
            cnt = mk.count_foreground() if mk is not None else 0
            counts_by_lbl[lbl] = cnt
            if cnt > 0 and mk is not None:
                stats_list.append(
                    ClassVolumeStats(
                        semantic_class=lbl.name.lower(),
                        voxel_count=cnt,
                        volume_mm3=round(cnt * vv_mm3, 4),
                    )
                )
                mpath = cand.declared_mask_file_paths.get(lbl.name.lower())
                if mpath and os.path.isfile(mpath):
                    mask_hashes[lbl.name.lower()] = compute_file_sha256(mpath)
                else:
                    mask_hashes[lbl.name.lower()] = compute_mask_sha256(mk)

        if require_scapula_and_humerus:
            if counts_by_lbl[SemanticLabel.SCAPULA] == 0 or counts_by_lbl[SemanticLabel.HUMERUS] == 0:
                missing_cls = [
                    lbl.name.lower()
                    for lbl in (SemanticLabel.SCAPULA, SemanticLabel.HUMERUS)
                    if counts_by_lbl[lbl] == 0
                ]
                exclusions.append(
                    ExclusionLogEntry(
                        patient_id=pid,
                        scan_id=sid,
                        dataset_key=dataset_key,
                        reason_code="EMPTY_TARGET_MASK",
                        reason_detail=f"Empty or missing required foreground mask(s): {', '.join(missing_cls)}.",
                        source_path=cand.image_path,
                    )
                )
                continue
        elif sum(counts_by_lbl.values()) == 0:
            exclusions.append(
                ExclusionLogEntry(
                    patient_id=pid,
                    scan_id=sid,
                    dataset_key=dataset_key,
                    reason_code="EMPTY_ALL_MASKS",
                    reason_detail="All target foreground bone masks are empty.",
                    source_path=cand.image_path,
                )
            )
            continue

        warnings_list: List[str] = []
        if pid in patient_scan_hashes:
            warnings_list.append("Multiple distinct scans belong to same patient_id; must stay in one split.")
        patient_scan_hashes.setdefault(pid, set()).add(img_sha)
        seen_image_hashes[img_sha] = sid

        accepted.append(
            IngestedScanRecord(
                patient_id=pid,
                scan_id=sid,
                dataset_key=dataset_key,
                annotation_provenance=annotation_provenance,
                coordinate_system=vol.coordinate_system,
                length_unit=vol.length_unit,
                ras_to_lps_converted=cand.ras_to_lps_converted,
                volume_shape_zyx=vol.shape,
                spacing_mm=vol.spacing_mm,
                origin_lps_mm=vol.origin_lps_mm,
                orientation_cosines_6=vol_cos6,
                laterality=cand.laterality,
                pathology_group=cand.pathology_group,
                scanner_site=cand.scanner_site,
                image_path=cand.image_path,
                mask_paths=mask_paths,
                image_sha256=img_sha,
                mask_sha256s=mask_hashes,
                class_stats=tuple(stats_list),
                warnings=tuple(warnings_list),
            )
        )

    reason_counts: Dict[str, int] = {}
    for ex in exclusions:
        reason_counts[ex.reason_code] = reason_counts.get(ex.reason_code, 0) + 1

    cls_counts: Dict[str, int] = {}
    cls_vols: Dict[str, List[float]] = {}
    for rec in accepted:
        for st in rec.class_stats:
            cls_counts[st.semantic_class] = cls_counts.get(st.semantic_class, 0) + 1
            cls_vols.setdefault(st.semantic_class, []).append(st.volume_mm3)

    cls_mean_vol = {
        cname: round(sum(vals) / float(len(vals)), 4) if vals else None
        for cname, vals in cls_vols.items()
    }

    summary = DatasetSummaryReport(
        dataset_key=dataset_key,
        manifest_version=DATASET_MANIFEST_VERSION,
        annotation_provenance=annotation_provenance,
        n_scans_inspected=len(candidates),
        n_scans_accepted=len(accepted),
        n_scans_excluded=len(exclusions),
        n_unique_patients_accepted=len({r.patient_id for r in accepted}),
        exclusion_reason_counts=reason_counts,
        class_scan_counts=cls_counts,
        class_mean_volume_mm3=cls_mean_vol,
        clinically_validated=False,
    )
    return DatasetManifest(
        dataset_key=dataset_key,
        manifest_version=DATASET_MANIFEST_VERSION,
        source_version=source_version,
        license_id=license_id,
        annotation_provenance=annotation_provenance,
        eligibility_status=eligibility_status,
        accepted_scans=tuple(accepted),
        exclusion_log=tuple(exclusions),
        summary=summary,
    )
