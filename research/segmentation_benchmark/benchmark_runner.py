"""
Comparative CT Segmentation & Downstream Validation Runner.

Orchestrates evaluation across:
- ClassicalThresholdSegmentationAdapter (CPU, zero extra deps)
- TotalSegmentatorAdapter (optional GPU/external weights, license & download gated)
- MonaiSegmentationAdapter (optional GPU/local checkpoint, SHA-256 gated)
- Plus custom registered adapters / ablation configs.

Produces reproducible `BenchmarkCaseRecord`, `CaseSegmentationComparison`,
`MorphometryPropagationCaseResult`, and `ATEImpactCaseResult` objects without ever
fabricating inference outputs when optional dependencies are unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import platform
import sys
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.clinical_validation import CaseAnnotationBundle, QCStatus, run_annotation_qc
from research.ct_segmentation import (
    AnatomicalStructure,
    CTSegmentationError,
    CTVolume,
    CompactMask3D,
    ExtractedMesh,
    InvalidMeshError,
    MonaiSegmentationAdapter,
    OptionalDependencyError,
    PostprocessConfig,
    PreprocessConfig,
    SegmentationModelAdapter,
    SegmentationPrediction,
    TotalSegmentatorAdapter,
    ClassicalThresholdSegmentationAdapter,
    extract_surface_mesh_lps,
    postprocess_prediction,
    preprocess_ct_volume,
)

from .ate_impact import ATEImpactCaseResult, ATEReferencePlanningSpec, analyze_ate_downstream_impact
from .benchmark_schema import (
    BenchmarkCaseRecord,
    BenchmarkCohortType,
    BenchmarkValidationError,
    CTVolumeMetadataContract,
    ExecutionStatus,
    HardwareExecutionProfile,
    ReferenceAnnotationSource,
    SegmentationOutputReferences,
)
from .comparison import (
    CaseSegmentationComparison,
    MethodComparisonAggregate,
    aggregate_method_comparisons,
    compare_case_segmentation,
)
from .morphometry_propagation import (
    MorphometryPropagationAggregate,
    MorphometryPropagationCaseResult,
    aggregate_morphometry_propagation,
    evaluate_case_morphometry_propagation,
)


def detect_host_hardware_profile(*, execution_profile: str = "local", device_requested: str = "cpu", device_used: str = "cpu") -> HardwareExecutionProfile:
    """Inspect local CPU/OS/RAM metadata cleanly via stdlib without requiring psutil."""
    ram_gb: Optional[float] = None
    try:
        if os.path.isfile("/proc/meminfo"):
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        kb = float(line.split()[1])
                        ram_gb = round(kb / (1024.0 * 1024.0), 2)
                        break
    except Exception:
        ram_gb = None

    return HardwareExecutionProfile(
        execution_profile=execution_profile,
        device_requested=device_requested,
        device_used=device_used,
        os_platform=f"{platform.system()} {platform.release()} ({platform.machine()})".strip(),
        python_version=sys.version.split()[0],
        cpu_count=os.cpu_count(),
        ram_total_gb=ram_gb,
        gpu_name=None,
    )


@dataclass(frozen=True)
class BenchmarkInputCase:
    """Single validated input CT study + reference masks + optional independent expert bundle."""

    research_case_id: str
    cohort_type: BenchmarkCohortType
    volume: CTVolume
    reference_masks: Mapping[AnatomicalStructure | str, Optional[CompactMask3D]]
    reference_annotation_source: ReferenceAnnotationSource
    expert_bundle: Optional[CaseAnnotationBundle] = None
    ate_planning_spec: Optional[ATEReferencePlanningSpec] = None
    reproducibility_seed: int = 20261203

    def __post_init__(self) -> None:
        CTVolumeMetadataContract.from_ct_volume(self.volume)


@dataclass(frozen=True)
class RegisteredSegmentationMethod:
    """Named adapter + preprocessing/postprocessing recipe included in a comparative benchmark."""

    method_key: str
    adapter: SegmentationModelAdapter
    preprocess_config: PreprocessConfig = field(default_factory=PreprocessConfig)
    postprocess_config: PostprocessConfig = field(default_factory=PostprocessConfig)
    device_requested: str = "cpu"


@dataclass(frozen=True)
class BenchmarkRunResult:
    """Complete structured output from running one comparative benchmark suite."""

    cohort_type: BenchmarkCohortType
    method_keys: Tuple[str, ...]
    records: Tuple[BenchmarkCaseRecord, ...]
    case_comparisons: Tuple[CaseSegmentationComparison, ...]
    method_aggregates: Dict[str, MethodComparisonAggregate]
    morphometry_cases: Tuple[MorphometryPropagationCaseResult, ...]
    morphometry_aggregates: Dict[str, MorphometryPropagationAggregate]
    ate_cases: Tuple[ATEImpactCaseResult, ...]
    host_hardware: HardwareExecutionProfile


def default_comparative_methods() -> Tuple[RegisteredSegmentationMethod, ...]:
    """Return the canonical trio: Classical HU+CC, optional TotalSegmentator, optional MONAI."""
    return (
        RegisteredSegmentationMethod(
            method_key="classical_hu_cc",
            adapter=ClassicalThresholdSegmentationAdapter(),
            device_requested="cpu",
        ),
        RegisteredSegmentationMethod(
            method_key="totalsegmentator_total",
            adapter=TotalSegmentatorAdapter(),
            device_requested="auto",
        ),
        RegisteredSegmentationMethod(
            method_key="monai_segresnet",
            adapter=MonaiSegmentationAdapter(),
            device_requested="auto",
        ),
    )


def run_comparative_benchmark(
    cases: Sequence[BenchmarkInputCase],
    *,
    methods: Optional[Sequence[RegisteredSegmentationMethod]] = None,
    cohort_type: Optional[BenchmarkCohortType] = None,
) -> BenchmarkRunResult:
    """
    Execute registered segmentation methods over a validated benchmark cohort without mixing
    SYNTHETIC_PHANTOM and EXPERT_REFERENCE cohorts and without mocking unavailable models.
    """
    if not cases:
        raise BenchmarkValidationError("cases must be non-empty.")
    cohorts = {c.cohort_type for c in cases}
    if len(cohorts) > 1:
        raise BenchmarkValidationError(
            "Do not pool SYNTHETIC_PHANTOM and EXPERT_REFERENCE cases into a single BenchmarkRunResult; run per cohort."
        )
    resolved_cohort = next(iter(cohorts))
    if cohort_type is not None and cohort_type != resolved_cohort:
        raise BenchmarkValidationError(
            f"cohort_type={cohort_type.value} disagrees with case cohorts {resolved_cohort.value}."
        )

    reg_methods = tuple(methods) if methods is not None else default_comparative_methods()
    if len({m.method_key for m in reg_methods}) != len(reg_methods):
        raise BenchmarkValidationError("Duplicate method_key detected in registered methods.")

    host_hw = detect_host_hardware_profile()
    records: List[BenchmarkCaseRecord] = []
    comparisons: List[CaseSegmentationComparison] = []
    morph_cases: List[MorphometryPropagationCaseResult] = []
    ate_cases: List[ATEImpactCaseResult] = []

    for case in cases:
        vol_meta = CTVolumeMetadataContract.from_ct_volume(case.volume)
        qc_summary_dict: Optional[Dict[str, Any]] = None
        qc_status_str = "NOT_AVAILABLE"
        if case.expert_bundle is not None:
            qc_rep = run_annotation_qc(case.expert_bundle)
            qc_status_str = qc_rep.overall_status.value
            qc_summary_dict = {
                "overall_status": qc_rep.overall_status.value,
                "pass_count": qc_rep.pass_count,
                "warning_count": qc_rep.warning_count,
                "fail_count": qc_rep.fail_count,
            }

        # Extract reference meshes once per case for surface-area comparison consistency
        ref_meshes: Dict[AnatomicalStructure, ExtractedMesh] = {}
        for bone in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS):
            rm = case.reference_masks.get(bone) or case.reference_masks.get(bone.value)
            if rm is not None and rm.count_foreground() > 0:
                try:
                    ref_meshes[bone] = extract_surface_mesh_lps(
                        rm, case.volume, structure_name=f"ref_{bone.value}", taubin_smoothing_iters=0, validate_quality=False
                    )
                except InvalidMeshError:
                    pass

        for reg in reg_methods:
            adapter = reg.adapter
            meta = adapter.build_metadata()
            avail, avail_reason = adapter.is_available()

            exec_status: ExecutionStatus
            failure_reason: Optional[str] = None
            clean_pred: Optional[SegmentationPrediction] = None
            pred_meshes: Dict[AnatomicalStructure, ExtractedMesh] = {}
            runtime_s: Optional[float] = None
            device_used = "unavailable"
            out_refs = SegmentationOutputReferences()

            if not avail:
                exec_status = ExecutionStatus.UNAVAILABLE_DEPENDENCY
                failure_reason = avail_reason or f"Optional dependencies for '{reg.method_key}' are not installed."
            else:
                t0 = time.perf_counter()
                try:
                    pre = preprocess_ct_volume(case.volume, reg.preprocess_config)
                    raw_pred = adapter.segment(pre)
                    if (
                        raw_pred.coordinate_system != "DICOM_LPS"
                        or raw_pred.length_unit != "mm"
                        or raw_pred.volume_shape != pre.volume.shape
                        or any(abs(a - b) > 1e-4 for a, b in zip(raw_pred.spacing_mm, pre.volume.spacing_mm))
                        or any(abs(a - b) > 1e-4 for a, b in zip(raw_pred.origin_lps_mm, pre.volume.origin_lps_mm))
                        or any(abs(a - b) > 1e-4 for a, b in zip(raw_pred.row_direction_lps, pre.volume.row_direction_lps))
                        or any(abs(a - b) > 1e-4 for a, b in zip(raw_pred.col_direction_lps, pre.volume.col_direction_lps))
                        or any(abs(a - b) > 1e-4 for a, b in zip(raw_pred.normal_direction_lps, pre.volume.normal_direction_lps))
                    ):
                        raise BenchmarkValidationError(
                            f"Coordinate mismatch between prediction "
                            f"({raw_pred.coordinate_system}/{raw_pred.length_unit}/shape={raw_pred.volume_shape}) "
                            f"and preprocessed CTVolume (DICOM_LPS/mm/shape={pre.volume.shape})."
                        )
                    clean_pred = postprocess_prediction(raw_pred, pre.volume, reg.postprocess_config)
                    runtime_s = time.perf_counter() - t0
                    exec_status = ExecutionStatus.EXECUTED
                    device_used = clean_pred.device_used
                    roi_counts: Dict[str, int] = {}
                    for bone in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS):
                        bm = clean_pred.get_mask(bone)
                        if bm is not None and bm.count_foreground() > 0:
                            try:
                                pred_meshes[bone] = extract_surface_mesh_lps(
                                    bm,
                                    pre.volume,
                                    structure_name=bone.value,
                                    taubin_smoothing_iters=0,
                                    validate_quality=False,
                                )
                            except InvalidMeshError:
                                pass
                    for st_enum, rec in clean_pred.structures.items():
                        if rec.mask is not None:
                            roi_counts[st_enum.value] = rec.voxel_count
                    out_refs = SegmentationOutputReferences(roi_point_counts=roi_counts)
                except OptionalDependencyError as exc:
                    runtime_s = time.perf_counter() - t0
                    exec_status = ExecutionStatus.UNAVAILABLE_DEPENDENCY
                    failure_reason = str(exc)
                except CTSegmentationError as exc:
                    runtime_s = time.perf_counter() - t0
                    msg = str(exc)
                    exec_status = (
                        ExecutionStatus.SKIPPED_SAFETY_GATE
                        if "safety gate" in msg.lower() or "license" in msg.lower()
                        else ExecutionStatus.FAILED
                    )
                    failure_reason = msg
                except Exception as exc:
                    runtime_s = time.perf_counter() - t0
                    exec_status = ExecutionStatus.FAILED
                    failure_reason = f"{type(exc).__name__}: {exc}"

            hw_rec = HardwareExecutionProfile(
                execution_profile=meta.execution_profile.value,
                device_requested=reg.device_requested,
                device_used=device_used,
                os_platform=host_hw.os_platform,
                python_version=host_hw.python_version,
                cpu_count=host_hw.cpu_count,
                ram_total_gb=host_hw.ram_total_gb,
                gpu_name=host_hw.gpu_name,
            )

            records.append(
                BenchmarkCaseRecord(
                    research_case_id=case.research_case_id,
                    cohort_type=resolved_cohort,
                    volume_metadata=vol_meta,
                    reference_annotation_source=case.reference_annotation_source,
                    segmentation_method=reg.method_key,
                    model_name=meta.model_name,
                    model_version=meta.model_version,
                    checkpoint_sha256=meta.checkpoint_sha256,
                    inference_config=meta.config_dict,
                    hardware_profile=hw_rec,
                    execution_status=exec_status,
                    reproducibility_seed=case.reproducibility_seed,
                    output_references=out_refs,
                    qc_summary=qc_summary_dict,
                    qc_status=qc_status_str,
                    runtime_seconds=runtime_s,
                    failure_reason=failure_reason,
                    license_id=meta.license_id,
                    commercial_use_permitted=meta.commercial_use_permitted,
                    warnings=(clean_pred.warnings if clean_pred is not None else ()),
                )
            )

            comp = compare_case_segmentation(
                research_case_id=case.research_case_id,
                cohort_type=resolved_cohort,
                method_key=reg.method_key,
                execution_status=exec_status,
                volume=(pre.volume if exec_status == ExecutionStatus.EXECUTED else case.volume),
                prediction=clean_pred,
                reference_masks=case.reference_masks,
                predicted_meshes=pred_meshes,
                reference_meshes=ref_meshes,
                failure_reason=failure_reason,
            )
            comparisons.append(comp)

            morph_res = evaluate_case_morphometry_propagation(
                research_case_id=case.research_case_id,
                cohort_type=resolved_cohort,
                method_key=reg.method_key,
                execution_status=exec_status,
                volume=(pre.volume if exec_status == ExecutionStatus.EXECUTED else case.volume),
                prediction=clean_pred,
                meshes_by_structure=pred_meshes,
                expert_bundle=case.expert_bundle,
                failure_reason=failure_reason,
            )
            morph_cases.append(morph_res)

            ate_res = analyze_ate_downstream_impact(
                research_case_id=case.research_case_id,
                cohort_type=resolved_cohort,
                method_key=reg.method_key,
                morph_result=morph_res,
                planning_spec=case.ate_planning_spec,
            )
            ate_cases.append(ate_res)

    method_aggregates: Dict[str, MethodComparisonAggregate] = {}
    morph_aggregates: Dict[str, MorphometryPropagationAggregate] = {}
    for reg in reg_methods:
        mk = reg.method_key
        m_comps = [c for c in comparisons if c.method_key == mk]
        m_morphs = [m for m in morph_cases if m.method_key == mk]
        method_aggregates[mk] = aggregate_method_comparisons(
            method_key=mk, cohort_type=resolved_cohort, case_comparisons=m_comps
        )
        morph_aggregates[mk] = aggregate_morphometry_propagation(
            method_key=mk, cohort_type=resolved_cohort, prop_results=m_morphs, seg_comparisons=m_comps
        )

    return BenchmarkRunResult(
        cohort_type=resolved_cohort,
        method_keys=tuple(m.method_key for m in reg_methods),
        records=tuple(records),
        case_comparisons=tuple(comparisons),
        method_aggregates=method_aggregates,
        morphometry_cases=tuple(morph_cases),
        morphometry_aggregates=morph_aggregates,
        ate_cases=tuple(ate_cases),
        host_hardware=host_hw,
    )
