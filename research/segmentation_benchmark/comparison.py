"""
Segmentation comparison engine for Scapula and Humerus (reusing `research.ct_segmentation.evaluation`).

Calculates per-bone (Scapula, Humerus separately):
- Dice, IoU (Jaccard), Sensitivity, Specificity
- Physical-spacing HD95, ASSD, Hausdorff distance
- Volume difference (mm^3 and %)
- Surface area difference (mm^2 and %)
- Cross-bone leakage voxels and overlap flags
- Explicit empty-mask and failure/exclusion tracking (never drops failed cases from reports)
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.ct_segmentation import (
    AnatomicalStructure,
    CTVolume,
    CompactMask3D,
    CrossBoneLeakageReport,
    ExtractedMesh,
    InvalidMeshError,
    SegmentationPrediction,
    StructureEvaluationMetrics,
    check_cross_bone_leakage,
    evaluate_binary_segmentation,
    extract_surface_mesh_lps,
)

from .benchmark_schema import (
    BenchmarkCohortType,
    BenchmarkValidationError,
    ExecutionStatus,
    serialize_benchmark_obj,
)

PRIMARY_BENCHMARK_BONES: Tuple[AnatomicalStructure, ...] = (
    AnatomicalStructure.SCAPULA,
    AnatomicalStructure.HUMERUS,
)


def _median(sorted_vals: Sequence[float]) -> float:
    n = len(sorted_vals)
    mid = n // 2
    if n % 2 == 1:
        return sorted_vals[mid]
    return 0.5 * (sorted_vals[mid - 1] + sorted_vals[mid])


def _safe_surface_area_mm2(
    mask: Optional[CompactMask3D],
    volume: CTVolume,
    *,
    structure_name: str,
    precomputed_mesh: Optional[ExtractedMesh] = None,
) -> Tuple[Optional[float], Optional[str]]:
    if precomputed_mesh is not None:
        return precomputed_mesh.surface_area_mm2, None
    if mask is None or mask.count_foreground() == 0:
        return None, "Mask is None or empty."
    try:
        mesh = extract_surface_mesh_lps(
            mask,
            volume,
            structure_name=structure_name,
            taubin_smoothing_iters=0,
            validate_quality=False,
        )
        return mesh.surface_area_mm2, None
    except InvalidMeshError as exc:
        return None, str(exc)


@dataclass(frozen=True)
class BoneComparisonMetrics:
    """Complete segmentation accuracy and geometric comparison for one target bone."""

    structure: str
    status: str
    pred_voxels: int
    ref_voxels: int
    empty_mask_pred: bool
    empty_mask_ref: bool
    dice: Optional[float]
    iou: Optional[float]
    sensitivity: Optional[float]
    specificity: Optional[float]
    hd95_mm: Optional[float]
    assd_mm: Optional[float]
    hausdorff_mm: Optional[float]
    volume_pred_mm3: float
    volume_ref_mm3: float
    volume_diff_mm3: Optional[float]
    relative_volume_diff_pct: Optional[float]
    surface_area_pred_mm2: Optional[float]
    surface_area_ref_mm2: Optional[float]
    surface_area_diff_mm2: Optional[float]
    relative_surface_area_diff_pct: Optional[float]
    cross_bone_leakage_voxels: int
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


@dataclass(frozen=True)
class CaseSegmentationComparison:
    """Per-case, per-method comparison record (tracks EXECUTED as well as FAILED/UNAVAILABLE cases)."""

    research_case_id: str
    cohort_type: BenchmarkCohortType
    method_key: str
    execution_status: ExecutionStatus
    scapula: Optional[BoneComparisonMetrics]
    humerus: Optional[BoneComparisonMetrics]
    cross_bone_leakage: Optional[CrossBoneLeakageReport]
    has_any_empty_pred_mask: bool
    failure_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "research_case_id": self.research_case_id,
            "cohort_type": self.cohort_type.value,
            "method_key": self.method_key,
            "execution_status": self.execution_status.value,
            "scapula": self.scapula.to_dict() if self.scapula is not None else None,
            "humerus": self.humerus.to_dict() if self.humerus is not None else None,
            "cross_bone_leakage": (
                self.cross_bone_leakage.to_dict() if self.cross_bone_leakage is not None else None
            ),
            "has_any_empty_pred_mask": self.has_any_empty_pred_mask,
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True)
class MetricAggregateSummary:
    """Distribution summary across evaluated cases for one numeric metric."""

    metric_name: str
    n_evaluated: int
    n_missing: int
    mean: Optional[float]
    median: Optional[float]
    std: Optional[float]
    min_val: Optional[float]
    max_val: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


@dataclass(frozen=True)
class BoneAggregateComparison:
    """Aggregate benchmark accuracy & failure summary for a single structure (Scapula or Humerus)."""

    structure: str
    n_cases_total: int
    n_cases_executed: int
    n_valid_metrics: int
    empty_mask_count: int
    empty_mask_rate: Optional[float]
    dice: MetricAggregateSummary
    iou: MetricAggregateSummary
    sensitivity: MetricAggregateSummary
    specificity: MetricAggregateSummary
    hd95_mm: MetricAggregateSummary
    assd_mm: MetricAggregateSummary
    volume_diff_mm3: MetricAggregateSummary
    surface_area_diff_mm2: MetricAggregateSummary
    cross_bone_leakage_voxels: MetricAggregateSummary

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


@dataclass(frozen=True)
class MethodComparisonAggregate:
    """Aggregate benchmark metrics across all cases for one segmentation method."""

    method_key: str
    cohort_type: BenchmarkCohortType
    n_cases_total: int
    n_cases_executed: int
    n_cases_unavailable: int
    n_cases_failed_or_skipped: int
    failure_or_exclusion_rate: float
    cross_bone_overlap_case_count: int
    cross_bone_overlap_rate: Optional[float]
    scapula: BoneAggregateComparison
    humerus: BoneAggregateComparison
    excluded_case_reasons: Dict[str, str]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


def _summarize_metric(name: str, values: Sequence[Optional[float]]) -> MetricAggregateSummary:
    valid = [float(v) for v in values if v is not None]
    n_valid = len(valid)
    n_miss = len(values) - n_valid
    if n_valid == 0:
        return MetricAggregateSummary(
            metric_name=name,
            n_evaluated=0,
            n_missing=n_miss,
            mean=None,
            median=None,
            std=None,
            min_val=None,
            max_val=None,
        )
    s = sorted(valid)
    mean_v = sum(s) / float(n_valid)
    std_v = (
        math.sqrt(sum((x - mean_v) ** 2 for x in s) / float(n_valid - 1))
        if n_valid >= 2
        else None
    )
    return MetricAggregateSummary(
        metric_name=name,
        n_evaluated=n_valid,
        n_missing=n_miss,
        mean=mean_v,
        median=_median(s),
        std=std_v,
        min_val=s[0],
        max_val=s[-1],
    )


def compare_case_segmentation(
    *,
    research_case_id: str,
    cohort_type: BenchmarkCohortType,
    method_key: str,
    execution_status: ExecutionStatus,
    volume: Optional[CTVolume],
    prediction: Optional[SegmentationPrediction],
    reference_masks: Mapping[AnatomicalStructure | str, Optional[CompactMask3D]],
    predicted_meshes: Optional[Mapping[AnatomicalStructure, ExtractedMesh]] = None,
    reference_meshes: Optional[Mapping[AnatomicalStructure, ExtractedMesh]] = None,
    failure_reason: Optional[str] = None,
) -> CaseSegmentationComparison:
    """
    Evaluate predicted scapula & humerus masks vs reference masks in verified physical spacing.
    Never discards failed/unavailable runs; records explicit status & reason.
    """
    if execution_status != ExecutionStatus.EXECUTED or prediction is None or volume is None:
        return CaseSegmentationComparison(
            research_case_id=research_case_id,
            cohort_type=cohort_type,
            method_key=method_key,
            execution_status=execution_status,
            scapula=None,
            humerus=None,
            cross_bone_leakage=None,
            has_any_empty_pred_mask=False,
            failure_reason=failure_reason or f"Execution did not succeed ({execution_status.value}).",
        )

    ref_by_str: Dict[str, Optional[CompactMask3D]] = {
        (k.value if isinstance(k, AnatomicalStructure) else str(k)): v
        for k, v in reference_masks.items()
    }
    pred_by_str: Dict[str, Optional[CompactMask3D]] = {
        k.value: v.mask for k, v in prediction.structures.items()
    }
    pred_mesh_map = predicted_meshes or {}
    ref_mesh_map = reference_meshes or {}

    leak_report = check_cross_bone_leakage(pred_by_str, reference_masks=ref_by_str)
    bone_metrics: Dict[AnatomicalStructure, BoneComparisonMetrics] = {}

    for bone in PRIMARY_BENCHMARK_BONES:
        b_key = bone.value
        pm = pred_by_str.get(b_key)
        rm = ref_by_str.get(b_key)
        ev: StructureEvaluationMetrics = evaluate_binary_segmentation(
            b_key,
            pm,
            rm,
            volume.spacing_mm,
            other_reference_masks=ref_by_str,
        )
        p_vox = pm.count_foreground() if pm is not None else 0
        r_vox = rm.count_foreground() if rm is not None else 0
        empty_p = p_vox == 0
        empty_r = r_vox == 0

        sa_pred, sa_p_err = _safe_surface_area_mm2(
            pm,
            volume,
            structure_name=f"pred_{b_key}",
            precomputed_mesh=pred_mesh_map.get(bone),
        )
        sa_ref, sa_r_err = _safe_surface_area_mm2(
            rm,
            volume,
            structure_name=f"ref_{b_key}",
            precomputed_mesh=ref_mesh_map.get(bone),
        )
        sa_diff: Optional[float] = None
        sa_rel_pct: Optional[float] = None
        if sa_pred is not None and sa_ref is not None:
            sa_diff = sa_pred - sa_ref
            sa_rel_pct = (100.0 * sa_diff / sa_ref) if sa_ref > 0.0 else None

        leak_sum = sum(ev.off_target_leakage_voxels.values())
        notes_list: List[str] = []
        if ev.notes:
            notes_list.append(ev.notes)
        if sa_p_err and empty_p:
            notes_list.append("Predicted surface area unavailable due to empty mask.")
        elif sa_p_err:
            notes_list.append(f"Predicted surface area note: {sa_p_err}")
        if sa_r_err and not empty_r:
            notes_list.append(f"Reference surface area note: {sa_r_err}")

        bone_metrics[bone] = BoneComparisonMetrics(
            structure=b_key,
            status=ev.status,
            pred_voxels=p_vox,
            ref_voxels=r_vox,
            empty_mask_pred=empty_p,
            empty_mask_ref=empty_r,
            dice=ev.dice,
            iou=ev.jaccard_iou,
            sensitivity=ev.sensitivity,
            specificity=ev.specificity,
            hd95_mm=ev.surface_distances.hd95_mm,
            assd_mm=ev.surface_distances.assd_mm,
            hausdorff_mm=ev.surface_distances.hausdorff_mm,
            volume_pred_mm3=ev.volume_pred_mm3,
            volume_ref_mm3=ev.volume_ref_mm3,
            volume_diff_mm3=(ev.volume_diff_mm3 if (pm is not None and rm is not None) else None),
            relative_volume_diff_pct=ev.relative_volume_diff_pct,
            surface_area_pred_mm2=sa_pred,
            surface_area_ref_mm2=sa_ref,
            surface_area_diff_mm2=sa_diff,
            relative_surface_area_diff_pct=sa_rel_pct,
            cross_bone_leakage_voxels=leak_sum,
            notes=("; ".join(notes_list) if notes_list else None),
        )

    has_empty = bone_metrics[AnatomicalStructure.SCAPULA].empty_mask_pred or bone_metrics[AnatomicalStructure.HUMERUS].empty_mask_pred
    return CaseSegmentationComparison(
        research_case_id=research_case_id,
        cohort_type=cohort_type,
        method_key=method_key,
        execution_status=execution_status,
        scapula=bone_metrics[AnatomicalStructure.SCAPULA],
        humerus=bone_metrics[AnatomicalStructure.HUMERUS],
        cross_bone_leakage=leak_report,
        has_any_empty_pred_mask=has_empty,
        failure_reason=failure_reason,
    )


def _aggregate_bone(
    structure: str,
    n_cases_total: int,
    executed_cases: Sequence[CaseSegmentationComparison],
    getter: Any,
) -> BoneAggregateComparison:
    metrics: List[BoneComparisonMetrics] = []
    for c in executed_cases:
        bm = getter(c)
        if bm is not None:
            metrics.append(bm)
    n_exec = len(metrics)
    empty_cnt = sum(1 for m in metrics if m.empty_mask_pred)
    valid_cnt = sum(1 for m in metrics if m.dice is not None and not m.empty_mask_pred and not m.empty_mask_ref)

    return BoneAggregateComparison(
        structure=structure,
        n_cases_total=n_cases_total,
        n_cases_executed=n_exec,
        n_valid_metrics=valid_cnt,
        empty_mask_count=empty_cnt,
        empty_mask_rate=(empty_cnt / float(n_exec)) if n_exec > 0 else None,
        dice=_summarize_metric("dice", [m.dice for m in metrics]),
        iou=_summarize_metric("iou", [m.iou for m in metrics]),
        sensitivity=_summarize_metric("sensitivity", [m.sensitivity for m in metrics]),
        specificity=_summarize_metric("specificity", [m.specificity for m in metrics]),
        hd95_mm=_summarize_metric("hd95_mm", [m.hd95_mm for m in metrics]),
        assd_mm=_summarize_metric("assd_mm", [m.assd_mm for m in metrics]),
        volume_diff_mm3=_summarize_metric("volume_diff_mm3", [m.volume_diff_mm3 for m in metrics]),
        surface_area_diff_mm2=_summarize_metric(
            "surface_area_diff_mm2", [m.surface_area_diff_mm2 for m in metrics]
        ),
        cross_bone_leakage_voxels=_summarize_metric(
            "cross_bone_leakage_voxels", [float(m.cross_bone_leakage_voxels) for m in metrics]
        ),
    )


def aggregate_method_comparisons(
    *,
    method_key: str,
    cohort_type: BenchmarkCohortType,
    case_comparisons: Sequence[CaseSegmentationComparison],
) -> MethodComparisonAggregate:
    """Aggregate case-level segmentation comparisons for one method without hiding failures."""
    if any(c.method_key != method_key for c in case_comparisons):
        raise BenchmarkValidationError("All CaseSegmentationComparison entries must share method_key.")
    if any(c.cohort_type != cohort_type for c in case_comparisons):
        raise BenchmarkValidationError(
            "Do not mix SYNTHETIC_PHANTOM and EXPERT_REFERENCE cohorts inside one aggregate."
        )

    n_total = len(case_comparisons)
    executed = [c for c in case_comparisons if c.execution_status == ExecutionStatus.EXECUTED]
    unavail = [c for c in case_comparisons if c.execution_status == ExecutionStatus.UNAVAILABLE_DEPENDENCY]
    failed_or_skip = [
        c
        for c in case_comparisons
        if c.execution_status in (ExecutionStatus.FAILED, ExecutionStatus.SKIPPED_SAFETY_GATE)
    ]
    n_exec = len(executed)
    fail_rate = ((n_total - n_exec) / float(n_total)) if n_total > 0 else 0.0

    leak_cnt = sum(
        1 for c in executed if c.cross_bone_leakage is not None and c.cross_bone_leakage.has_cross_bone_overlap
    )
    excluded_reasons = {
        c.research_case_id: f"{c.execution_status.value}: {c.failure_reason or 'no reason specified'}"
        for c in case_comparisons
        if c.execution_status != ExecutionStatus.EXECUTED
    }

    return MethodComparisonAggregate(
        method_key=method_key,
        cohort_type=cohort_type,
        n_cases_total=n_total,
        n_cases_executed=n_exec,
        n_cases_unavailable=len(unavail),
        n_cases_failed_or_skipped=len(failed_or_skip),
        failure_or_exclusion_rate=fail_rate,
        cross_bone_overlap_case_count=leak_cnt,
        cross_bone_overlap_rate=(leak_cnt / float(n_exec)) if n_exec > 0 else None,
        scapula=_aggregate_bone("scapula", n_total, executed, lambda c: c.scapula),
        humerus=_aggregate_bone("humerus", n_total, executed, lambda c: c.humerus),
        excluded_case_reasons=excluded_reasons,
    )
