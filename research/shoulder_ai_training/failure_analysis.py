"""
Research-only segmentation explainability, uncalibrated probability summary,
physical-space surface error mapping, and clinical-research failure taxonomy.

Guardrails:
- Raw network softmax / entropy summaries are NEVER represented as calibrated clinical uncertainty.
- Surface error maps and slice-overlay exports never fabricate ground truth or clinical conclusions.
- Visual artifact exports refuse to overwrite existing files by default (`overwrite=False`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import json
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    AnatomicalStructure,
    CTVolume,
    CompactMask3D,
    SegmentationPrediction,
    check_cross_bone_leakage,
    compute_surface_distance_metrics,
    connected_components_3d,
    extract_surface_mesh_lps,
    write_mesh_file,
)


class FailureCategory(str, Enum):
    MISSING_ANATOMY = "missing_anatomy"
    CROSS_BONE_LEAKAGE = "cross_bone_leakage"
    DISCONNECTED_FRAGMENTS = "disconnected_fragments"
    CROPPED_ANATOMY = "cropped_anatomy"
    ORIENTATION_ERROR = "orientation_error"
    SEVERE_SURFACE_DEFECT = "severe_surface_defect"
    NONE_DETECTED = "none_detected"


RAW_PROBABILITY_UNCERTAINTY_NOTICE = (
    "Raw softmax probabilities and entropy statistics reflect uncalibrated model confidence only "
    "and MUST NOT be interpreted as calibrated uncertainty or explainability guarantees."
)


@dataclass(frozen=True)
class ProbabilitySummary:
    """Descriptive statistics over optional raw class probability maps (uncalibrated)."""

    structure: str
    available: bool
    mean_foreground_prob: Optional[float]
    min_foreground_prob: Optional[float]
    low_confidence_voxel_fraction: Optional[float]  # fraction of predicted foreground with p < 0.70
    calibrated: bool = False
    disclaimer: str = RAW_PROBABILITY_UNCERTAINTY_NOTICE

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PerStructureFailureReport:
    """Explicit failure diagnostics and physical surface error summary for one bone."""

    structure: str
    predicted_voxel_count: int
    reference_voxel_count: Optional[int]
    connected_component_count: int
    touches_volume_boundary: bool
    cross_bone_leakage_voxels: int
    hd95_mm: Optional[float]
    assd_mm: Optional[float]
    hausdorff_mm: Optional[float]
    failure_categories: Tuple[FailureCategory, ...]
    probability_summary: ProbabilitySummary

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["failure_categories"] = [c.value for c in self.failure_categories]
        return d


@dataclass(frozen=True)
class PerCaseFailureReport:
    """Complete per-case diagnostic audit across target shoulder bones."""

    research_case_id: str
    method_key: str
    coordinate_system: str
    orientation_valid: bool
    overall_failure_categories: Tuple[FailureCategory, ...]
    structures: Dict[str, PerStructureFailureReport]
    mid_axial_slice_z: int
    notes: Tuple[str, ...] = ()
    clinically_validated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "research_case_id": self.research_case_id,
            "method_key": self.method_key,
            "coordinate_system": self.coordinate_system,
            "orientation_valid": self.orientation_valid,
            "overall_failure_categories": [c.value for c in self.overall_failure_categories],
            "structures": {k: v.to_dict() for k, v in self.structures.items()},
            "mid_axial_slice_z": self.mid_axial_slice_z,
            "notes": list(self.notes),
            "clinically_validated": self.clinically_validated,
        }


def _mask_touches_boundary(mask: CompactMask3D) -> bool:
    nz, ny, nx = mask.shape
    for y in range(ny):
        for x in range(nx):
            if mask.get(0, y, x) or mask.get(nz - 1, y, x):
                return True
    for z in range(nz):
        for x in range(nx):
            if mask.get(z, 0, x) or mask.get(z, ny - 1, x):
                return True
    for z in range(nz):
        for y in range(ny):
            if mask.get(z, y, 0) or mask.get(z, y, nx - 1):
                return True
    return False


def _summarize_probabilities(
    structure_name: str,
    mask: Optional[CompactMask3D],
    probs: Optional[Sequence[float]],
    *,
    low_conf_thresh: float = 0.70,
) -> ProbabilitySummary:
    if mask is None or probs is None or mask.count_foreground() == 0 or len(probs) != mask.size:
        return ProbabilitySummary(
            structure=structure_name,
            available=False,
            mean_foreground_prob=None,
            min_foreground_prob=None,
            low_confidence_voxel_fraction=None,
        )
    fg_probs = [float(probs[i]) for i, b in enumerate(mask.raw_bytes) if b]
    mean_p = sum(fg_probs) / float(len(fg_probs))
    low_frac = sum(1 for p in fg_probs if p < low_conf_thresh) / float(len(fg_probs))
    return ProbabilitySummary(
        structure=structure_name,
        available=True,
        mean_foreground_prob=round(mean_p, 6),
        min_foreground_prob=round(min(fg_probs), 6),
        low_confidence_voxel_fraction=round(low_frac, 6),
    )


def analyze_prediction_failures(
    *,
    research_case_id: str,
    method_key: str,
    volume: CTVolume,
    prediction: SegmentationPrediction,
    reference_masks: Mapping[AnatomicalStructure, Optional[CompactMask3D]] = (),  # type: ignore[assignment]
    probability_maps: Optional[Mapping[AnatomicalStructure, Sequence[float]]] = None,
    severe_hd95_threshold_mm: float = 8.0,
) -> PerCaseFailureReport:
    """Classify per-structure failures and physical-space surface errors for one CT volume."""
    orient_ok = (
        prediction.coordinate_system == COORDINATE_SYSTEM
        and prediction.length_unit == "mm"
        and prediction.volume_shape == volume.shape
        and all(abs(a - b) <= 1e-4 for a, b in zip(prediction.spacing_mm, volume.spacing_mm))
    )

    scap_mask = prediction.get_mask(AnatomicalStructure.SCAPULA)
    hum_mask = prediction.get_mask(AnatomicalStructure.HUMERUS)
    leak_voxels = 0
    if scap_mask is not None and hum_mask is not None:
        leak_rep = check_cross_bone_leakage({"scapula": scap_mask, "humerus": hum_mask})
        leak_voxels = int(sum(leak_rep.pairwise_overlap_voxels.values()))

    struct_reports: Dict[str, PerStructureFailureReport] = {}
    all_cats: set[FailureCategory] = set()
    if not orient_ok:
        all_cats.add(FailureCategory.ORIENTATION_ERROR)

    prob_map_dict = probability_maps or {}
    ref_dict = dict(reference_masks) if reference_masks else {}

    for st in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS, AnatomicalStructure.CLAVICLE):
        pred_m = prediction.get_mask(st)
        ref_m = ref_dict.get(st)
        if st == AnatomicalStructure.CLAVICLE and pred_m is None and ref_m is None:
            continue

        cats: List[FailureCategory] = []
        if not orient_ok:
            cats.append(FailureCategory.ORIENTATION_ERROR)

        pred_cnt = pred_m.count_foreground() if pred_m is not None else 0
        ref_cnt = ref_m.count_foreground() if ref_m is not None else None

        comp_cnt = len(connected_components_3d(pred_m)) if (pred_m is not None and pred_cnt > 0) else 0
        touches_bnd = _mask_touches_boundary(pred_m) if (pred_m is not None and pred_cnt > 0) else False

        if pred_cnt == 0 and (ref_cnt is None or ref_cnt > 0):
            cats.append(FailureCategory.MISSING_ANATOMY)
        if comp_cnt > 1:
            cats.append(FailureCategory.DISCONNECTED_FRAGMENTS)
        if touches_bnd:
            cats.append(FailureCategory.CROPPED_ANATOMY)
        if leak_voxels > 0 and st in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS):
            cats.append(FailureCategory.CROSS_BONE_LEAKAGE)

        hd95: Optional[float] = None
        assd: Optional[float] = None
        haus: Optional[float] = None
        if pred_m is not None and pred_cnt > 0 and ref_m is not None and (ref_cnt or 0) > 0:
            sd = compute_surface_distance_metrics(pred_m, ref_m, volume.spacing_mm)
            hd95 = sd.hd95_mm
            assd = sd.assd_mm
            haus = sd.hausdorff_mm
            if hd95 is not None and hd95 > severe_hd95_threshold_mm:
                cats.append(FailureCategory.SEVERE_SURFACE_DEFECT)

        if not cats:
            cats.append(FailureCategory.NONE_DETECTED)
        else:
            all_cats.update(cats)

        struct_reports[st.value] = PerStructureFailureReport(
            structure=st.value,
            predicted_voxel_count=pred_cnt,
            reference_voxel_count=ref_cnt,
            connected_component_count=comp_cnt,
            touches_volume_boundary=touches_bnd,
            cross_bone_leakage_voxels=(leak_voxels if st in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS) else 0),
            hd95_mm=hd95,
            assd_mm=assd,
            hausdorff_mm=haus,
            failure_categories=tuple(cats),
            probability_summary=_summarize_probabilities(st.value, pred_m, prob_map_dict.get(st)),
        )

    if not all_cats:
        all_cats.add(FailureCategory.NONE_DETECTED)

    return PerCaseFailureReport(
        research_case_id=research_case_id,
        method_key=method_key,
        coordinate_system=prediction.coordinate_system,
        orientation_valid=orient_ok,
        overall_failure_categories=tuple(sorted(all_cats, key=lambda c: c.value)),
        structures=struct_reports,
        mid_axial_slice_z=volume.shape[0] // 2,
        notes=(RAW_PROBABILITY_UNCERTAINTY_NOTICE,),
    )


def export_failure_inspection_bundle(
    *,
    failure_report: PerCaseFailureReport,
    volume: CTVolume,
    prediction: SegmentationPrediction,
    output_dir: str,
    reference_masks: Optional[Mapping[AnatomicalStructure, Optional[CompactMask3D]]] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """
    Export non-overwriting mid-slice overlay JSON metadata and LPS STL inspection meshes
    for visual research inspection (no clinical diagnostic claims).
    """
    case_dir = os.path.join(output_dir, f"{failure_report.research_case_id}_{failure_report.method_key}")
    json_path = os.path.join(case_dir, "failure_inspection.json")
    if os.path.exists(json_path) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite inspection bundle: {json_path!r}")

    os.makedirs(case_dir, exist_ok=True)
    z_mid = failure_report.mid_axial_slice_z
    _, ny, nx = volume.shape
    slice_hu = [[int(volume.data.get(z_mid, y, x)) for x in range(nx)] for y in range(ny)]

    pred_meshes_exported: Dict[str, str] = {}
    slice_overlays: Dict[str, List[List[int]]] = {}
    for st in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS):
        pm = prediction.get_mask(st)
        if pm is not None and pm.count_foreground() > 0:
            slice_overlays[f"pred_{st.value}_z{z_mid}"] = [[int(pm.get(z_mid, y, x)) for x in range(nx)] for y in range(ny)]
            try:
                mesh = extract_surface_mesh_lps(pm, volume, structure_name=st.value, validate_quality=False)
                stl_path = os.path.join(case_dir, f"pred_{st.value}.stl")
                write_mesh_file(mesh, stl_path, file_format="stl", overwrite=overwrite)
                pred_meshes_exported[st.value] = stl_path
            except Exception:
                pass
        if reference_masks and reference_masks.get(st) is not None:
            rm = reference_masks[st]
            if rm is not None:
                slice_overlays[f"ref_{st.value}_z{z_mid}"] = [[int(rm.get(z_mid, y, x)) for x in range(nx)] for y in range(ny)]

    payload = {
        "failure_report": failure_report.to_dict(),
        "mid_axial_slice_z": z_mid,
        "mid_axial_hu_yx": slice_hu,
        "mid_axial_mask_overlays": slice_overlays,
        "exported_lps_stl_paths": pred_meshes_exported,
        "clinically_validated": False,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return {"inspection_json": json_path, "stl_paths": pred_meshes_exported}
