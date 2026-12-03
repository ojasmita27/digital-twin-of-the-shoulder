"""
Physical-spacing segmentation validation engine for ShoulderTwin CT studies.

Implements:
- Dice, Jaccard/IoU, sensitivity, specificity, and volume differences (mm^3 and %)
- Physical-space surface boundary extraction in mm -> Hausdorff distance, HD95, and ASSD
- Strict empty-mask & missing-label refusal (never emits misleading 0 mm surface errors)
- Cross-bone overlap & off-target reference leakage checks
- Explicit separation between `synthetic_phantom`, `expert_reference_ct`, and `clinical_validation_gated`
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .model_interface import AnatomicalStructure, SegmentationPrediction
from .volume_io import CTSegmentationError, CTVolume, CompactMask3D

Point3D = Tuple[float, float, float]


class EvaluationCohortKind(str, Enum):
    SYNTHETIC_PHANTOM = "synthetic_phantom"
    EXPERT_REFERENCE_CT = "expert_reference_ct"
    CLINICAL_VALIDATION_GATED = "clinical_validation_gated"


@dataclass(frozen=True)
class SurfaceDistanceResult:
    """Physical surface distance metrics in millimetres (or explicit NOT_COMPUTABLE)."""

    computable: bool
    pred_surface_voxels: int
    ref_surface_voxels: int
    hausdorff_mm: Optional[float]
    hd95_mm: Optional[float]
    assd_mm: Optional[float]
    reason_not_computable: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "computable": self.computable,
            "pred_surface_voxels": self.pred_surface_voxels,
            "ref_surface_voxels": self.ref_surface_voxels,
            "hausdorff_mm": self.hausdorff_mm,
            "hd95_mm": self.hd95_mm,
            "assd_mm": self.assd_mm,
            "reason_not_computable": self.reason_not_computable,
        }


@dataclass(frozen=True)
class StructureEvaluationMetrics:
    """Overlap, confusion, volume, and surface-distance metrics for one anatomical structure."""

    structure: str
    status: str
    pred_voxels: int
    ref_voxels: int
    tp: int
    fp: int
    tn: int
    fn: int
    dice: Optional[float]
    jaccard_iou: Optional[float]
    sensitivity: Optional[float]
    specificity: Optional[float]
    volume_pred_mm3: float
    volume_ref_mm3: float
    volume_diff_mm3: float
    relative_volume_diff_pct: Optional[float]
    surface_distances: SurfaceDistanceResult
    off_target_leakage_voxels: Dict[str, int]
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "structure": self.structure,
            "status": self.status,
            "pred_voxels": self.pred_voxels,
            "ref_voxels": self.ref_voxels,
            "tp": self.tp,
            "fp": self.fp,
            "tn": self.tn,
            "fn": self.fn,
            "dice": self.dice,
            "jaccard_iou": self.jaccard_iou,
            "sensitivity": self.sensitivity,
            "specificity": self.specificity,
            "volume_pred_mm3": round(self.volume_pred_mm3, 4),
            "volume_ref_mm3": round(self.volume_ref_mm3, 4),
            "volume_diff_mm3": round(self.volume_diff_mm3, 4),
            "relative_volume_diff_pct": self.relative_volume_diff_pct,
            "surface_distances": self.surface_distances.to_dict(),
            "off_target_leakage_voxels": dict(self.off_target_leakage_voxels),
            "notes": self.notes,
        }


@dataclass(frozen=True)
class CrossBoneLeakageReport:
    """Overlapping voxel counts across predicted masks and false-positive leakage into neighboring bones."""

    pairwise_overlap_voxels: Dict[str, int]
    pairwise_overlap_pct_of_smaller: Dict[str, float]
    has_cross_bone_overlap: bool
    off_target_reference_leakage: Dict[str, Dict[str, int]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pairwise_overlap_voxels": dict(self.pairwise_overlap_voxels),
            "pairwise_overlap_pct_of_smaller": dict(self.pairwise_overlap_pct_of_smaller),
            "has_cross_bone_overlap": self.has_cross_bone_overlap,
            "off_target_reference_leakage": {k: dict(v) for k, v in self.off_target_reference_leakage.items()},
        }


@dataclass(frozen=True)
class SegmentationEvaluationReport:
    """Complete segmentation accuracy & cross-bone leakage evaluation report."""

    cohort_kind: EvaluationCohortKind
    clinical_validation_claim_permitted: bool
    spacing_mm: Tuple[float, float, float]
    per_structure: Dict[str, StructureEvaluationMetrics]
    cross_bone_leakage: CrossBoneLeakageReport
    cohort_notice: str
    warnings: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cohort_kind": self.cohort_kind.value,
            "clinical_validation_claim_permitted": self.clinical_validation_claim_permitted,
            "spacing_mm": list(self.spacing_mm),
            "cohort_notice": self.cohort_notice,
            "warnings": list(self.warnings),
            "per_structure": {k: v.to_dict() for k, v in self.per_structure.items()},
            "cross_bone_leakage": self.cross_bone_leakage.to_dict(),
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)


def _linear_percentile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _extract_surface_points_mm(mask: CompactMask3D, spacing_mm: Tuple[float, float, float]) -> List[Point3D]:
    """
    Return physical metric coordinates (z*dz, y*dy, x*dx) in mm of 6-connected boundary voxels.
    Using orthogonal metric space preserves exact Euclidean distances regardless of global SE(3) pose.
    """
    nz, ny, nx = mask.shape
    stride_z = ny * nx
    dz, dy, dx = spacing_mm
    raw = mask.raw_bytes
    pts: List[Point3D] = []

    for idx, val in enumerate(raw):
        if not val:
            continue
        z = idx // stride_z
        rem = idx - z * stride_z
        y = rem // nx
        x = rem - y * nx
        is_boundary = (
            x == 0
            or x == nx - 1
            or y == 0
            or y == ny - 1
            or z == 0
            or z == nz - 1
            or raw[idx - 1] == 0
            or raw[idx + 1] == 0
            or raw[idx - nx] == 0
            or raw[idx + nx] == 0
            or raw[idx - stride_z] == 0
            or raw[idx + stride_z] == 0
        )
        if is_boundary:
            pts.append((z * dz, y * dy, x * dx))
    return pts


def _directed_surface_distances(
    query_pts: Sequence[Point3D],
    target_pts: Sequence[Point3D],
    cell_size_mm: float,
) -> List[float]:
    """Exact Euclidean nearest-neighbor distance from each query point to target surface using 3D spatial hash."""
    inv_cell = 1.0 / cell_size_mm
    grid: Dict[Tuple[int, int, int], List[Point3D]] = {}
    t_min_c = [math.inf, math.inf, math.inf]
    t_max_c = [-math.inf, -math.inf, -math.inf]

    for pt in target_pts:
        c0 = int(math.floor(pt[0] * inv_cell))
        c1 = int(math.floor(pt[1] * inv_cell))
        c2 = int(math.floor(pt[2] * inv_cell))
        grid.setdefault((c0, c1, c2), []).append(pt)
        if c0 < t_min_c[0]:
            t_min_c[0] = c0
        if c0 > t_max_c[0]:
            t_max_c[0] = c0
        if c1 < t_min_c[1]:
            t_min_c[1] = c1
        if c1 > t_max_c[1]:
            t_max_c[1] = c1
        if c2 < t_min_c[2]:
            t_min_c[2] = c2
        if c2 > t_max_c[2]:
            t_max_c[2] = c2

    # Fallback direct check if grid sparse; otherwise expanding shell guarantees exact nearest neighbor
    use_bruteforce = len(target_pts) <= 64
    distances: List[float] = []

    for qx, qy, qz in query_pts:
        if use_bruteforce:
            best_d2 = math.inf
            for tx, ty, tz in target_pts:
                d2 = (qx - tx) ** 2 + (qy - ty) ** 2 + (qz - tz) ** 2
                if d2 < best_d2:
                    best_d2 = d2
            distances.append(math.sqrt(best_d2))
            continue

        qc0 = int(math.floor(qx * inv_cell))
        qc1 = int(math.floor(qy * inv_cell))
        qc2 = int(math.floor(qz * inv_cell))
        best_d2 = math.inf

        max_shell = int(
            max(
                abs(qc0 - t_min_c[0]),
                abs(qc0 - t_max_c[0]),
                abs(qc1 - t_min_c[1]),
                abs(qc1 - t_max_c[1]),
                abs(qc2 - t_min_c[2]),
                abs(qc2 - t_max_c[2]),
            )
        )

        # Quick upper bound via nearest occupied target bucket or BFS-style radius expansion
        r = 0
        while r <= max_shell + 1:
            if best_d2 < math.inf and ((r - 1) * cell_size_mm) ** 2 >= best_d2:
                break
            for dz_c in range(-r, r + 1):
                for dy_c in range(-r, r + 1):
                    for dx_c in range(-r, r + 1):
                        if r > 0 and abs(dz_c) < r and abs(dy_c) < r and abs(dx_c) < r:
                            continue
                        bucket = grid.get((qc0 + dz_c, qc1 + dy_c, qc2 + dx_c))
                        if not bucket:
                            continue
                        for tx, ty, tz in bucket:
                            d2 = (qx - tx) ** 2 + (qy - ty) ** 2 + (qz - tz) ** 2
                            if d2 < best_d2:
                                best_d2 = d2
            r += 1

        if best_d2 == math.inf:
            # Should never happen, safe global fallback
            best_d2 = min((qx - tx) ** 2 + (qy - ty) ** 2 + (qz - tz) ** 2 for tx, ty, tz in target_pts)
        distances.append(math.sqrt(best_d2))

    return distances


def compute_surface_distance_metrics(
    pred_mask: CompactMask3D,
    ref_mask: CompactMask3D,
    spacing_mm: Tuple[float, float, float],
) -> SurfaceDistanceResult:
    """
    Compute Hausdorff, HD95, and Average Symmetric Surface Distance (ASSD) in millimetres.
    Explicitly refuses computation if either mask is empty.
    """
    if pred_mask.shape != ref_mask.shape:
        raise CTSegmentationError("pred_mask and ref_mask shapes must match.")
    if len(spacing_mm) != 3 or any(s <= 0.0 or not math.isfinite(s) for s in spacing_mm):
        raise CTSegmentationError("spacing_mm must contain 3 strictly positive finite values.")

    p_cnt = pred_mask.count_foreground()
    r_cnt = ref_mask.count_foreground()
    if p_cnt == 0 or r_cnt == 0:
        return SurfaceDistanceResult(
            computable=False,
            pred_surface_voxels=0 if p_cnt == 0 else -1,
            ref_surface_voxels=0 if r_cnt == 0 else -1,
            hausdorff_mm=None,
            hd95_mm=None,
            assd_mm=None,
            reason_not_computable=(
                f"Surface distances undefined when pred_voxels={p_cnt} or ref_voxels={r_cnt} is zero."
            ),
        )

    p_pts = _extract_surface_points_mm(pred_mask, spacing_mm)
    r_pts = _extract_surface_points_mm(ref_mask, spacing_mm)
    cell_mm = max(2.0 * max(spacing_mm), 3.0)

    d_pr = _directed_surface_distances(p_pts, r_pts, cell_mm)
    d_rp = _directed_surface_distances(r_pts, p_pts, cell_mm)

    d_pr_sorted = sorted(d_pr)
    d_rp_sorted = sorted(d_rp)

    hd = max(d_pr_sorted[-1], d_rp_sorted[-1])
    hd95 = max(_linear_percentile(d_pr_sorted, 0.95), _linear_percentile(d_rp_sorted, 0.95))
    assd = (sum(d_pr) + sum(d_rp)) / float(len(d_pr) + len(d_rp))

    return SurfaceDistanceResult(
        computable=True,
        pred_surface_voxels=len(p_pts),
        ref_surface_voxels=len(r_pts),
        hausdorff_mm=hd,
        hd95_mm=hd95,
        assd_mm=assd,
    )


def evaluate_binary_segmentation(
    structure_name: str,
    pred_mask: Optional[CompactMask3D],
    ref_mask: Optional[CompactMask3D],
    spacing_mm: Tuple[float, float, float],
    *,
    other_reference_masks: Optional[Mapping[str, Optional[CompactMask3D]]] = None,
) -> StructureEvaluationMetrics:
    """
    Evaluate predicted vs. reference 3D binary masks using physical voxel spacing.
    Handles missing/empty masks without fabricating misleading zero surface errors.
    """
    if len(spacing_mm) != 3 or any(s <= 0.0 or not math.isfinite(s) for s in spacing_mm):
        raise CTSegmentationError("spacing_mm must have 3 strictly positive finite values.")
    vox_vol = spacing_mm[0] * spacing_mm[1] * spacing_mm[2]

    if pred_mask is None or ref_mask is None:
        return StructureEvaluationMetrics(
            structure=structure_name,
            status="NOT_AVAILABLE",
            pred_voxels=pred_mask.count_foreground() if pred_mask is not None else 0,
            ref_voxels=ref_mask.count_foreground() if ref_mask is not None else 0,
            tp=0,
            fp=0,
            tn=0,
            fn=0,
            dice=None,
            jaccard_iou=None,
            sensitivity=None,
            specificity=None,
            volume_pred_mm3=(pred_mask.count_foreground() * vox_vol) if pred_mask is not None else 0.0,
            volume_ref_mm3=(ref_mask.count_foreground() * vox_vol) if ref_mask is not None else 0.0,
            volume_diff_mm3=0.0,
            relative_volume_diff_pct=None,
            surface_distances=SurfaceDistanceResult(
                computable=False,
                pred_surface_voxels=0,
                ref_surface_voxels=0,
                hausdorff_mm=None,
                hd95_mm=None,
                assd_mm=None,
                reason_not_computable="Predicted or reference mask is None.",
            ),
            off_target_leakage_voxels={},
            notes="Evaluation skipped due to missing predicted or reference mask.",
        )

    if pred_mask.shape != ref_mask.shape:
        raise CTSegmentationError(
            f"Shape mismatch for '{structure_name}': pred={pred_mask.shape}, ref={ref_mask.shape}."
        )

    p_raw = pred_mask.raw_bytes
    r_raw = ref_mask.raw_bytes
    tp = fp = tn = fn = 0
    for pv, rv in zip(p_raw, r_raw):
        if pv and rv:
            tp += 1
        elif pv and not rv:
            fp += 1
        elif not pv and rv:
            fn += 1
        else:
            tn += 1

    pred_vox = tp + fp
    ref_vox = tp + fn
    denom_dice = 2 * tp + fp + fn
    denom_iou = tp + fp + fn

    dice = (2.0 * tp / float(denom_dice)) if denom_dice > 0 else None
    iou = (tp / float(denom_iou)) if denom_iou > 0 else None
    sens = (tp / float(ref_vox)) if ref_vox > 0 else None
    spec = (tn / float(tn + fp)) if (tn + fp) > 0 else None

    vol_p = pred_vox * vox_vol
    vol_r = ref_vox * vox_vol
    vol_diff = vol_p - vol_r
    rel_vol_pct = (100.0 * vol_diff / vol_r) if vol_r > 0.0 else None

    surf = compute_surface_distance_metrics(pred_mask, ref_mask, spacing_mm)

    leakage: Dict[str, int] = {}
    if other_reference_masks:
        for other_name, other_ref in other_reference_masks.items():
            if other_name == structure_name or other_ref is None:
                continue
            if other_ref.shape != pred_mask.shape:
                raise CTSegmentationError(f"Reference shape mismatch for leakage target '{other_name}'.")
            o_raw = other_ref.raw_bytes
            overlap_cnt = sum(1 for a, b in zip(p_raw, o_raw) if a and b)
            leakage[other_name] = overlap_cnt

    empty_flag = pred_vox == 0 or ref_vox == 0
    status_str = "NOT_COMPUTABLE_EMPTY_MASK" if empty_flag else "EVALUATED"
    note = None
    if empty_flag:
        note = "One or both masks are empty; surface metrics withheld to prevent misleading values."

    return StructureEvaluationMetrics(
        structure=structure_name,
        status=status_str,
        pred_voxels=pred_vox,
        ref_voxels=ref_vox,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        dice=dice,
        jaccard_iou=iou,
        sensitivity=sens,
        specificity=spec,
        volume_pred_mm3=vol_p,
        volume_ref_mm3=vol_r,
        volume_diff_mm3=vol_diff,
        relative_volume_diff_pct=rel_vol_pct,
        surface_distances=surf,
        off_target_leakage_voxels=leakage,
        notes=note,
    )


def check_cross_bone_leakage(
    predicted_masks: Mapping[str, Optional[CompactMask3D]],
    *,
    reference_masks: Optional[Mapping[str, Optional[CompactMask3D]]] = None,
    bone_keys: Sequence[str] = ("scapula", "humerus", "clavicle"),
) -> CrossBoneLeakageReport:
    """
    Detect voxel overlap across disjoint anatomical bone predictions and measure false-positive
    leakage into adjacent reference bone masks.
    """
    active = {k: predicted_masks[k] for k in bone_keys if k in predicted_masks and predicted_masks[k] is not None}
    names = sorted(active.keys())
    pairwise_vox: Dict[str, int] = {}
    pairwise_pct: Dict[str, float] = {}

    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            ka, kb = names[i], names[j]
            ma = active[ka]
            mb = active[kb]
            assert ma is not None and mb is not None
            if ma.shape != mb.shape:
                raise CTSegmentationError(f"Mask shapes differ between '{ka}' and '{kb}'.")
            ov = sum(1 for a, b in zip(ma.raw_bytes, mb.raw_bytes) if a and b)
            key = f"{ka}__vs__{kb}"
            pairwise_vox[key] = ov
            smaller = min(ma.count_foreground(), mb.count_foreground())
            pairwise_pct[key] = (100.0 * ov / float(smaller)) if smaller > 0 else 0.0

    off_target: Dict[str, Dict[str, int]] = {}
    if reference_masks is not None:
        for pk, pm in active.items():
            assert pm is not None
            per_ref: Dict[str, int] = {}
            for rk, rm in reference_masks.items():
                if rk == pk or rm is None or rk not in bone_keys:
                    continue
                if rm.shape != pm.shape:
                    raise CTSegmentationError(f"Reference shape mismatch for '{rk}'.")
                per_ref[rk] = sum(1 for a, b in zip(pm.raw_bytes, rm.raw_bytes) if a and b)
            if per_ref:
                off_target[pk] = per_ref

    has_leak = any(v > 0 for v in pairwise_vox.values()) or any(
        cnt > 0 for inner in off_target.values() for cnt in inner.values()
    )
    return CrossBoneLeakageReport(
        pairwise_overlap_voxels=pairwise_vox,
        pairwise_overlap_pct_of_smaller=pairwise_pct,
        has_cross_bone_overlap=has_leak,
        off_target_reference_leakage=off_target,
    )


def evaluate_segmentation_prediction(
    prediction: SegmentationPrediction,
    reference_masks: Mapping[AnatomicalStructure | str, Optional[CompactMask3D]],
    *,
    cohort_kind: EvaluationCohortKind = EvaluationCohortKind.SYNTHETIC_PHANTOM,
) -> SegmentationEvaluationReport:
    """Evaluate a multi-structure `SegmentationPrediction` against reference masks."""
    if not isinstance(prediction, SegmentationPrediction):
        raise CTSegmentationError("prediction must be a SegmentationPrediction instance.")
    kind = EvaluationCohortKind(cohort_kind)

    ref_by_str: Dict[str, Optional[CompactMask3D]] = {
        (k.value if isinstance(k, AnatomicalStructure) else str(k)): v
        for k, v in reference_masks.items()
    }
    pred_by_str: Dict[str, Optional[CompactMask3D]] = {
        k.value: v.mask for k, v in prediction.structures.items()
    }

    all_keys = sorted(set(ref_by_str.keys()) | set(pred_by_str.keys()))
    per_struct: Dict[str, StructureEvaluationMetrics] = {}
    for k in all_keys:
        if k not in ref_by_str:
            continue
        per_struct[k] = evaluate_binary_segmentation(
            k,
            pred_by_str.get(k),
            ref_by_str.get(k),
            prediction.spacing_mm,
            other_reference_masks=ref_by_str,
        )

    leakage = check_cross_bone_leakage(pred_by_str, reference_masks=ref_by_str)

    if kind == EvaluationCohortKind.SYNTHETIC_PHANTOM:
        notice = (
            "SYNTHETIC PHANTOM EVALUATION ONLY: Results verify pipeline geometry and metrics on "
            "analytical synthetic volumes and DO NOT represent real CT clinical segmentation accuracy."
        )
    elif kind == EvaluationCohortKind.EXPERT_REFERENCE_CT:
        notice = (
            "EXPERT CT RESEARCH EVALUATION: Results derived against de-identified expert CT annotations; "
            "requires multi-center review prior to clinical claims."
        )
    else:
        notice = "CLINICAL VALIDATION GATED: Not cleared for clinical use."

    return SegmentationEvaluationReport(
        cohort_kind=kind,
        clinical_validation_claim_permitted=False,
        spacing_mm=prediction.spacing_mm,
        per_structure=per_struct,
        cross_bone_leakage=leakage,
        cohort_notice=notice,
        warnings=prediction.warnings,
    )
