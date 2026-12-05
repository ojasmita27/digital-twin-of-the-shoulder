"""
Dataset ingestion adapters for TotalSegmentator NIfTI cohorts, general multi-class
NIfTI datasets (e.g., future authorized MedShoulder releases), and local DICOM series.

Coordinate convention guarantees:
- Canonical ShoulderTwin target space is DICOM patient LPS (+X Left, +Y Posterior, +Z Superior)
  in physical millimetres with array axis order [z, y, x].
- Standard NIfTI affines (+X Right, +Y Anterior, +Z Superior; RAS) are converted explicitly
  via `diag(-1, -1, 1, 1) @ affine_ras`, never silently relabeled.
- Optional `nibabel` / `numpy` / `pydicom` dependencies fail closed cleanly when absent.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import importlib.util
import math
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    CompactMask3D,
    CTSegmentationError,
    CTVolume,
    OptionalDependencyError,
    load_dicom_series_from_files,
    load_nifti_volume,
)

from .dataset_manifest import (
    CandidateScanInput,
    DatasetManifest,
    SemanticLabel,
    ingest_and_qc_cohort,
    map_source_label_ids,
)
from .dataset_registry import (
    AnnotationProvenance,
    DatasetEligibilityStatus,
    DatasetSourceRecord,
)

Mat4 = Tuple[
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
]
Vec3 = Tuple[float, float, float]


def ras_affine_to_lps_affine(affine_ras: Sequence[Sequence[float]]) -> Mat4:
    """
    Explicitly convert a 4x4 voxel->RAS (NIfTI standard) affine into voxel->DICOM_LPS affine
    by left-multiplying with diag(-1, -1, 1, 1).
    """
    if len(affine_ras) != 4 or any(len(row) != 4 for row in affine_ras):
        raise CTSegmentationError("Expected 4x4 affine matrix.")
    for r in range(4):
        for c in range(4):
            val = affine_ras[r][c]
            if isinstance(val, bool) or not math.isfinite(float(val)):
                raise CTSegmentationError(f"Non-finite affine entry at ({r},{c}).")
    signs = (-1.0, -1.0, 1.0, 1.0)
    return tuple(
        tuple(signs[r] * float(affine_ras[r][c]) for c in range(4))
        for r in range(4)
    )  # type: ignore[return-value]


def lps_affine_to_ras_affine(affine_lps: Sequence[Sequence[float]]) -> Mat4:
    """Exact inverse of `ras_affine_to_lps_affine` (involutive diag(-1, -1, 1, 1))."""
    return ras_affine_to_lps_affine(affine_lps)


def parse_affine_lps_geometry(
    affine: Sequence[Sequence[float]],
    *,
    source_coordinate_system: str = "RAS",
) -> Tuple[Tuple[float, float, float], Vec3, Vec3, Vec3, Vec3]:
    """
    Extract canonical ShoulderTwin `(spacing_zyx_mm, origin_lps_mm, row_dir_lps, col_dir_lps, norm_dir_lps)`
    from a 4x4 voxel(x,y,z)->world affine, failing closed on unsupported coordinate conventions or zero spacing.
    """
    if source_coordinate_system not in ("RAS", "DICOM_LPS"):
        raise CTSegmentationError(
            f"Unsupported source_coordinate_system '{source_coordinate_system}'; use 'RAS' or 'DICOM_LPS'."
        )
    aff_lps = ras_affine_to_lps_affine(affine) if source_coordinate_system == "RAS" else tuple(
        tuple(float(affine[r][c]) for c in range(4)) for r in range(4)
    )

    col_vec = (aff_lps[0][0], aff_lps[1][0], aff_lps[2][0])
    row_vec = (aff_lps[0][1], aff_lps[1][1], aff_lps[2][1])
    norm_vec = (aff_lps[0][2], aff_lps[1][2], aff_lps[2][2])

    dx = math.sqrt(sum(v * v for v in col_vec))
    dy = math.sqrt(sum(v * v for v in row_vec))
    dz = math.sqrt(sum(v * v for v in norm_vec))
    if dx <= 1e-8 or dy <= 1e-8 or dz <= 1e-8:
        raise CTSegmentationError(f"Degenerate zero voxel spacing from affine: {(dz, dy, dx)}.")

    cdir: Vec3 = (col_vec[0] / dx, col_vec[1] / dx, col_vec[2] / dx)
    rdir: Vec3 = (row_vec[0] / dy, row_vec[1] / dy, row_vec[2] / dy)
    ndir: Vec3 = (norm_vec[0] / dz, norm_vec[1] / dz, norm_vec[2] / dz)
    origin: Vec3 = (aff_lps[0][3], aff_lps[1][3], aff_lps[2][3])
    return (dz, dy, dx), origin, rdir, cdir, ndir


def _require_nifti_deps() -> Tuple[Any, Any]:
    missing = [pkg for pkg in ("nibabel", "numpy") if importlib.util.find_spec(pkg) is None]
    if missing:
        raise OptionalDependencyError(
            f"Reading real NIfTI files requires optional packages {missing}; use Kaggle GPU environment or mocks."
        )
    import nibabel as nib
    import numpy as np

    return nib, np


def _load_binary_nifti_mask_lps(
    nifti_path: str,
    *,
    source_coordinate_system: str = "RAS",
    expected_shape_zyx: Tuple[int, int, int],
) -> Tuple[CompactMask3D, Tuple[Tuple[int, int, int], Tuple[float, float, float], Vec3, Tuple[float, ...]]]:
    nib, np = _require_nifti_deps()
    img = nib.load(nifti_path)
    arr_xyz = np.asarray(img.dataobj)
    if arr_xyz.ndim != 3:
        raise CTSegmentationError(f"Expected 3D mask NIfTI, got shape {arr_xyz.shape}.")
    nx, ny, nz = arr_xyz.shape
    m_shape = (nz, ny, nx)
    sp, orig, rdir, cdir, _ = parse_affine_lps_geometry(
        img.affine.tolist(), source_coordinate_system=source_coordinate_system
    )
    if m_shape != expected_shape_zyx:
        return CompactMask3D(m_shape), (m_shape, sp, orig, (*rdir, *cdir))

    # Map >0 to binary 1 in [z, y, x]
    buf = bytearray()
    for k in range(nz):
        slice_yx = (arr_xyz[:, :, k].T > 0).astype(np.uint8)
        buf.extend(slice_yx.tobytes())
    return CompactMask3D(m_shape, buf), (m_shape, sp, orig, (*rdir, *cdir))


TOTALSEG_SHOULDER_FILES_BY_SIDE: Dict[str, Dict[SemanticLabel, str]] = {
    "left": {
        SemanticLabel.SCAPULA: "scapula_left.nii.gz",
        SemanticLabel.HUMERUS: "humerus_left.nii.gz",
        SemanticLabel.CLAVICLE: "clavicula_left.nii.gz",
    },
    "right": {
        SemanticLabel.SCAPULA: "scapula_right.nii.gz",
        SemanticLabel.HUMERUS: "humerus_right.nii.gz",
        SemanticLabel.CLAVICLE: "clavicula_right.nii.gz",
    },
}


@dataclass(frozen=True)
class TotalSegmentatorCaseLayout:
    """Discovered TotalSegmentator case folder on disk (never contains PHI)."""

    case_id: str
    ct_path: str
    segmentations_dir: str
    laterality_side: str  # "left" or "right"
    pathology_group: Optional[str] = None
    scanner_site: Optional[str] = None


class TotalSegmentatorDatasetAdapter:
    """
    Reproducible adapter reading extracted TotalSegmentator NIfTI directories into P4 QC ingestion.
    Produces side-aware unilateral or full-scan shoulder candidates while keeping patient_id grouped
    so left and right shoulders from one subject NEVER leak across train/val/test splits.
    """

    def __init__(self, source_record: DatasetSourceRecord) -> None:
        self.source_record = source_record

    def discover_cases(
        self,
        dataset_root: str,
        *,
        max_cases: Optional[int] = None,
        sides: Tuple[str, ...] = ("left", "right"),
    ) -> List[TotalSegmentatorCaseLayout]:
        if not os.path.isdir(dataset_root):
            raise FileNotFoundError(f"TotalSegmentator root does not exist: {dataset_root!r}")

        meta_by_id: Dict[str, Dict[str, str]] = {}
        meta_csv = os.path.join(dataset_root, "meta.csv")
        if os.path.isfile(meta_csv):
            with open(meta_csv, "r", encoding="utf-8", newline="") as f:
                sample = f.read(1024)
                f.seek(0)
                delim = ";" if ";" in sample and "," not in sample else ","
                for row in csv.DictReader(f, delimiter=delim):
                    cid = row.get("image_id") or row.get("subject_id") or ""
                    if cid:
                        meta_by_id[cid.strip()] = {k: (v or "").strip() for k, v in row.items()}

        discovered: List[TotalSegmentatorCaseLayout] = []
        for entry in sorted(os.listdir(dataset_root)):
            case_dir = os.path.join(dataset_root, entry)
            ct_path = os.path.join(case_dir, "ct.nii.gz")
            seg_dir = os.path.join(case_dir, "segmentations")
            if not (os.path.isdir(case_dir) and os.path.isfile(ct_path) and os.path.isdir(seg_dir)):
                continue
            meta = meta_by_id.get(entry, {})
            for side in sides:
                if side not in TOTALSEG_SHOULDER_FILES_BY_SIDE:
                    raise CTSegmentationError(f"Invalid side '{side}'; expected 'left' or 'right'.")
                discovered.append(
                    TotalSegmentatorCaseLayout(
                        case_id=entry,
                        ct_path=ct_path,
                        segmentations_dir=seg_dir,
                        laterality_side=side,
                        pathology_group=meta.get("study_type") or None,
                        scanner_site=meta.get("institute") or None,
                    )
                )
            if max_cases is not None and len({d.case_id for d in discovered}) >= max_cases:
                break
        return discovered

    def ingest_from_directory(
        self,
        dataset_root: str,
        *,
        max_cases: Optional[int] = None,
        unit_verified: bool = True,
        require_scapula_and_humerus: bool = True,
    ) -> DatasetManifest:
        _require_nifti_deps()
        layouts = self.discover_cases(dataset_root, max_cases=max_cases)
        candidates: List[CandidateScanInput] = []

        # Cache loaded CTVolume per case_id so left & right shoulder records do not re-read ct.nii.gz
        vol_cache: Dict[str, Optional[CTVolume]] = {}
        for item in layouts:
            if item.case_id not in vol_cache:
                try:
                    vol_cache[item.case_id] = load_nifti_volume(
                        item.ct_path,
                        research_case_id=item.case_id,
                        source_coordinate_system="RAS",
                        unit_verified=unit_verified,
                    )
                except Exception:
                    vol_cache[item.case_id] = None

            vol = vol_cache[item.case_id]
            class_masks: Dict[SemanticLabel, Optional[CompactMask3D]] = {}
            mask_paths: Dict[str, str] = {}
            geom_specs: Dict[SemanticLabel, Any] = {}

            if vol is not None:
                for lbl, fname in TOTALSEG_SHOULDER_FILES_BY_SIDE[item.laterality_side].items():
                    fpath = os.path.join(item.segmentations_dir, fname)
                    if not os.path.isfile(fpath):
                        continue
                    mask_paths[lbl.name.lower()] = fpath
                    try:
                        mk, gspec = _load_binary_nifti_mask_lps(
                            fpath,
                            source_coordinate_system="RAS",
                            expected_shape_zyx=vol.shape,
                        )
                        class_masks[lbl] = mk
                        geom_specs[lbl] = gspec
                    except Exception:
                        class_masks[lbl] = None

            candidates.append(
                CandidateScanInput(
                    patient_id=item.case_id,
                    scan_id=f"{item.case_id}_{item.laterality_side}",
                    volume=vol,
                    class_masks=class_masks,
                    image_path=item.ct_path,
                    mask_paths=mask_paths,
                    laterality=item.laterality_side,
                    pathology_group=item.pathology_group,
                    scanner_site=item.scanner_site,
                    ras_to_lps_converted=True,
                    geometry_mask_specs=geom_specs,
                )
            )

        return ingest_and_qc_cohort(
            candidates,
            dataset_key=self.source_record.dataset_key,
            source_version=self.source_record.version,
            license_id=self.source_record.license_id,
            annotation_provenance=self.source_record.annotation_provenance,
            eligibility_status=self.source_record.eligibility_decision,
            require_scapula_and_humerus=require_scapula_and_humerus,
        )


class GeneralMultiClassNiftiAdapter:
    """
    Adapter for standard multi-class NIfTI cohorts (1 file per CT, 1 integer-label mask file per scan)
    with explicit source-ID -> `SemanticLabel` mapping and unknown-label rejection.
    """

    def __init__(
        self,
        source_record: DatasetSourceRecord,
        label_mapping: Mapping[int, SemanticLabel],
        *,
        source_coordinate_system: str = "RAS",
    ) -> None:
        self.source_record = source_record
        self.label_mapping = dict(label_mapping)
        self.source_coordinate_system = source_coordinate_system

    def ingest_pairs(
        self,
        pairs: Sequence[Mapping[str, Any]],
        *,
        unit_verified: bool = True,
        require_scapula_and_humerus: bool = True,
    ) -> DatasetManifest:
        nib, np = _require_nifti_deps()
        candidates: List[CandidateScanInput] = []

        for item in pairs:
            pid = str(item["patient_id"])
            sid = str(item["scan_id"])
            img_path = str(item["image_path"])
            lbl_path = str(item["label_path"])
            try:
                vol = load_nifti_volume(
                    img_path,
                    research_case_id=sid,
                    source_coordinate_system=self.source_coordinate_system,
                    unit_verified=unit_verified,
                )
            except Exception:
                vol = None

            class_masks: Dict[SemanticLabel, Optional[CompactMask3D]] = {}
            geom_specs: Dict[SemanticLabel, Any] = {}
            unknown_ids: Tuple[int, ...] = ()

            if vol is not None and os.path.isfile(lbl_path):
                lbl_img = nib.load(lbl_path)
                raw_xyz = np.asarray(lbl_img.dataobj)
                uniq = [int(v) for v in np.unique(raw_xyz).tolist()]
                try:
                    resolved = map_source_label_ids(uniq, self.label_mapping)
                except Exception:
                    unknown_ids = tuple(v for v in uniq if v not in self.label_mapping and v != 0)
                    resolved = {}

                if not unknown_ids and raw_xyz.ndim == 3:
                    nx, ny, nz = raw_xyz.shape
                    sp, orig, rdir, cdir, _ = parse_affine_lps_geometry(
                        lbl_img.affine.tolist(), source_coordinate_system=self.source_coordinate_system
                    )
                    m_shape = (nz, ny, nx)
                    for target_lbl in (SemanticLabel.SCAPULA, SemanticLabel.HUMERUS, SemanticLabel.CLAVICLE):
                        src_ids = [src_k for src_k, dst_v in resolved.items() if dst_v == target_lbl]
                        if not src_ids:
                            continue
                        geom_specs[target_lbl] = (m_shape, sp, orig, (*rdir, *cdir))
                        if m_shape == vol.shape:
                            buf = bytearray()
                            for k in range(nz):
                                sl = np.isin(raw_xyz[:, :, k].T, src_ids).astype(np.uint8)
                                buf.extend(sl.tobytes())
                            class_masks[target_lbl] = CompactMask3D(m_shape, buf)
                        else:
                            class_masks[target_lbl] = CompactMask3D(m_shape)

            candidates.append(
                CandidateScanInput(
                    patient_id=pid,
                    scan_id=sid,
                    volume=vol,
                    class_masks=class_masks,
                    image_path=img_path,
                    mask_paths={"multi_class": lbl_path},
                    laterality=item.get("laterality"),
                    pathology_group=item.get("pathology_group"),
                    scanner_site=item.get("scanner_site"),
                    ras_to_lps_converted=(self.source_coordinate_system == "RAS"),
                    unknown_label_ids_found=unknown_ids,
                    geometry_mask_specs=geom_specs,
                )
            )

        return ingest_and_qc_cohort(
            candidates,
            dataset_key=self.source_record.dataset_key,
            source_version=self.source_record.version,
            license_id=self.source_record.license_id,
            annotation_provenance=self.source_record.annotation_provenance,
            eligibility_status=self.source_record.eligibility_decision,
            require_scapula_and_humerus=require_scapula_and_humerus,
        )


def ingest_dicom_series_cohort(
    studies: Sequence[Mapping[str, Any]],
    *,
    source_record: DatasetSourceRecord,
    label_mapping: Mapping[int, SemanticLabel],
) -> DatasetManifest:
    """
    Ingest local de-identified DICOM CT series paired with aligned NIfTI masks reusing P2's
    `load_dicom_series_from_files` (never auto-runs on app production data/imaging/).
    """
    nib, np = _require_nifti_deps()
    candidates: List[CandidateScanInput] = []
    for st in studies:
        pid = str(st["patient_id"])
        sid = str(st["scan_id"])
        dcm_files = list(st["dicom_files"])
        lbl_path = str(st["label_path"])
        try:
            vol = load_dicom_series_from_files(dcm_files, research_case_id=sid, reject_on_gaps=True)
        except Exception:
            vol = None

        class_masks: Dict[SemanticLabel, Optional[CompactMask3D]] = {}
        unknown_ids: Tuple[int, ...] = ()
        if vol is not None and os.path.isfile(lbl_path):
            lbl_img = nib.load(lbl_path)
            raw_xyz = np.asarray(lbl_img.dataobj)
            uniq = [int(v) for v in np.unique(raw_xyz).tolist()]
            try:
                resolved = map_source_label_ids(uniq, label_mapping)
            except Exception:
                unknown_ids = tuple(v for v in uniq if v not in label_mapping and v != 0)
                resolved = {}
            if not unknown_ids and raw_xyz.ndim == 3:
                nx, ny, nz = raw_xyz.shape
                if (nz, ny, nx) == vol.shape:
                    for target_lbl in (SemanticLabel.SCAPULA, SemanticLabel.HUMERUS, SemanticLabel.CLAVICLE):
                        src_ids = [src_k for src_k, dst_v in resolved.items() if dst_v == target_lbl]
                        if src_ids:
                            buf = bytearray()
                            for k in range(nz):
                                buf.extend(np.isin(raw_xyz[:, :, k].T, src_ids).astype(np.uint8).tobytes())
                            class_masks[target_lbl] = CompactMask3D(vol.shape, buf)

        candidates.append(
            CandidateScanInput(
                patient_id=pid,
                scan_id=sid,
                volume=vol,
                class_masks=class_masks,
                image_path=dcm_files[0] if dcm_files else "missing",
                mask_paths={"multi_class": lbl_path},
                laterality=st.get("laterality"),
                pathology_group=st.get("pathology_group"),
                scanner_site=st.get("scanner_site"),
                ras_to_lps_converted=False,
                unknown_label_ids_found=unknown_ids,
            )
        )

    return ingest_and_qc_cohort(
        candidates,
        dataset_key=source_record.dataset_key,
        source_version=source_record.version,
        license_id=source_record.license_id,
        annotation_provenance=source_record.annotation_provenance,
        eligibility_status=source_record.eligibility_decision,
    )
