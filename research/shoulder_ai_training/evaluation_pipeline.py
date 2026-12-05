"""
Cohort-separated P4 evaluation orchestrator reusing P2 and P3 pipelines.

Enforces strict separation across evaluation cohorts:
- `INDEPENDENT_EXPERT_CT` (e.g., future MedShoulder / clinical multi-reader CT cohorts)
- `MODEL_ASSISTED_REFERENCE` (e.g., TotalSegmentator human-refined CT cohort)
- `SYNTHETIC_PHANTOM` (analytical test phantoms strictly for pipeline smoke/geometry verification)

Computes:
- Per-bone (Scapula, Humerus) Dice, IoU, Sensitivity, Specificity, HD95/ASSD/Hausdorff (mm),
  volume difference, empty mask counts, cross-bone leakage, watertight mesh extraction rate,
  and explicit failure/exclusion rates via P3 `run_comparative_benchmark`.
- Paired method comparisons across Classical HU+CC, optional TotalSegmentator baseline, and P4 model.
- Separated downstream morphometry & A/T/E perturbation impact only where expert landmarks and
  explicit planning specifications exist (`NOT_COMPUTABLE` otherwise).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import json
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from research.ct_segmentation import (
    AnatomicalStructure,
    CTVolume,
    CompactMask3D,
    ClassicalThresholdSegmentationAdapter,
    ExtractedMesh,
    PreprocessConfig,
    TotalSegmentatorAdapter,
    extract_surface_mesh_lps,
    preprocess_ct_volume,
)
from research.segmentation_benchmark import (
    BenchmarkCohortType,
    BenchmarkInputCase,
    BenchmarkRunResult,
    BenchmarkScientificReport,
    ExecutionStatus,
    ReferenceAnnotationSource,
    RegisteredSegmentationMethod,
    build_benchmark_report,
    run_comparative_benchmark,
    write_benchmark_report_files,
)

from .failure_analysis import PerCaseFailureReport, analyze_prediction_failures


class EvaluationCohortStratum(str, Enum):
    INDEPENDENT_EXPERT_CT = "INDEPENDENT_EXPERT_CT"
    MODEL_ASSISTED_REFERENCE = "MODEL_ASSISTED_REFERENCE"
    SYNTHETIC_PHANTOM = "SYNTHETIC_PHANTOM"


@dataclass(frozen=True)
class MeshWatertightSummary:
    method_key: str
    structure: str
    n_non_empty_predictions: int
    n_watertight_meshes: int
    watertight_rate: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class P4EvaluationReport:
    """Combined P4 comparative evaluation, watertightness audit, and separated provenance disclosures."""

    cohort_stratum: EvaluationCohortStratum
    benchmark_report: BenchmarkScientificReport
    watertight_summaries: Tuple[MeshWatertightSummary, ...]
    failure_reports: Tuple[PerCaseFailureReport, ...]
    provenance_notice: str
    clinically_validated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cohort_stratum": self.cohort_stratum.value,
            "provenance_notice": self.provenance_notice,
            "clinically_validated": self.clinically_validated,
            "watertight_summaries": [w.to_dict() for w in self.watertight_summaries],
            "failure_reports": [f.to_dict() for f in self.failure_reports],
            "benchmark_report": self.benchmark_report.to_dict(),
        }


def _stratum_to_p3_cohort(stratum: EvaluationCohortStratum) -> BenchmarkCohortType:
    if stratum == EvaluationCohortStratum.SYNTHETIC_PHANTOM:
        return BenchmarkCohortType.SYNTHETIC_PHANTOM
    return BenchmarkCohortType.EXPERT_REFERENCE


def _default_p4_comparison_methods(
    trained_method: Optional[RegisteredSegmentationMethod] = None,
    *,
    include_totalsegmentator: bool = True,
) -> Tuple[RegisteredSegmentationMethod, ...]:
    methods: List[RegisteredSegmentationMethod] = [
        RegisteredSegmentationMethod(
            method_key="classical_hu_cc",
            adapter=ClassicalThresholdSegmentationAdapter(),
            device_requested="cpu",
        )
    ]
    if include_totalsegmentator:
        methods.append(
            RegisteredSegmentationMethod(
                method_key="totalsegmentator_total",
                adapter=TotalSegmentatorAdapter(),
                device_requested="auto",
            )
        )
    if trained_method is not None:
        methods.append(trained_method)
    return tuple(methods)


def evaluate_p4_cohort(
    *,
    cohort_stratum: EvaluationCohortStratum,
    cases: Sequence[BenchmarkInputCase],
    trained_method: Optional[RegisteredSegmentationMethod] = None,
    methods: Optional[Sequence[RegisteredSegmentationMethod]] = None,
    paired_baseline_method: str = "classical_hu_cc",
    bootstrap_seed: int = 20261205,
    study_title: str = "ShoulderTwin P4 Comparative Evaluation Report",
) -> Tuple[BenchmarkRunResult, P4EvaluationReport]:
    """
    Run P3 comparative benchmarking strictly within a single cohort stratum, auditing
    watertight mesh extraction rates and per-case failure categories without mixing cohorts.
    """
    expected_p3 = _stratum_to_p3_cohort(cohort_stratum)
    for c in cases:
        if c.cohort_type != expected_p3:
            raise ValueError(
                f"Case '{c.research_case_id}' has P3 cohort_type={c.cohort_type.value}, incompatible with stratum={cohort_stratum.value}."
            )
        if (
            cohort_stratum == EvaluationCohortStratum.INDEPENDENT_EXPERT_CT
            and c.reference_annotation_source == ReferenceAnnotationSource.ANALYTICAL_SYNTHETIC_PHANTOM
        ):
            raise ValueError("Synthetic phantom case cannot enter INDEPENDENT_EXPERT_CT evaluation stratum.")

    reg_methods = (
        tuple(methods)
        if methods is not None
        else _default_p4_comparison_methods(trained_method=trained_method)
    )
    run_res = run_comparative_benchmark(cases, methods=reg_methods, cohort_type=expected_p3)
    bench_report = build_benchmark_report(
        run_res,
        study_title=study_title,
        paired_baseline_method=paired_baseline_method,
        bootstrap_seed=bootstrap_seed,
    )

    # Audit watertight mesh extraction rate and per-case failure taxonomy across executed methods
    watertight_rows: List[MeshWatertightSummary] = []
    failure_rows: List[PerCaseFailureReport] = []
    case_by_id = {c.research_case_id: c for c in cases}

    for reg in reg_methods:
        avail, _ = reg.adapter.is_available()
        non_empty_counts: Dict[str, int] = {"scapula": 0, "humerus": 0}
        watertight_counts: Dict[str, int] = {"scapula": 0, "humerus": 0}
        if avail:
            for c in cases:
                rec = next(
                    (
                        r
                        for r in run_res.records
                        if r.research_case_id == c.research_case_id and r.segmentation_method == reg.method_key
                    ),
                    None,
                )
                if rec is None or rec.execution_status != ExecutionStatus.EXECUTED:
                    continue
                try:
                    pre = preprocess_ct_volume(c.volume, reg.preprocess_config)
                    pred = reg.adapter.segment(pre)
                except Exception:
                    continue
                ref_map = {
                    k: c.reference_masks.get(k) or c.reference_masks.get(k.value)
                    for k in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS)
                }
                failure_rows.append(
                    analyze_prediction_failures(
                        research_case_id=c.research_case_id,
                        method_key=reg.method_key,
                        volume=pre.volume,
                        prediction=pred,
                        reference_masks=ref_map,
                    )
                )
                for st in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS):
                    mk = pred.get_mask(st)
                    if mk is not None and mk.count_foreground() > 0:
                        non_empty_counts[st.value] += 1
                        try:
                            mesh = extract_surface_mesh_lps(mk, pre.volume, structure_name=st.value, validate_quality=True)
                            if mesh.quality_report and mesh.quality_report.get("isWatertight", False):
                                watertight_counts[st.value] += 1
                        except Exception:
                            pass

        for st_name in ("scapula", "humerus"):
            ne = non_empty_counts[st_name]
            wt = watertight_counts[st_name]
            watertight_rows.append(
                MeshWatertightSummary(
                    method_key=reg.method_key,
                    structure=st_name,
                    n_non_empty_predictions=ne,
                    n_watertight_meshes=wt,
                    watertight_rate=(wt / float(ne) if ne > 0 else None),
                )
            )

    if cohort_stratum == EvaluationCohortStratum.MODEL_ASSISTED_REFERENCE:
        notice = (
            "MODEL-ASSISTED REFINED REFERENCE COHORT: Metrics reflect agreement against "
            "human-in-the-loop refined nnU-Net labels (e.g., TotalSegmentator CC BY 4.0) and "
            "MUST NOT be equated with independent de novo shoulder-specialist ground truth."
        )
    elif cohort_stratum == EvaluationCohortStratum.SYNTHETIC_PHANTOM:
        notice = (
            "SYNTHETIC PHANTOM COHORT: Verifies geometric/pipeline correctness only; zero clinical CT validity."
        )
    else:
        notice = "INDEPENDENT EXPERT CT REFERENCE: De-identified research evaluation only; not clinically validated."

    p4_rep = P4EvaluationReport(
        cohort_stratum=cohort_stratum,
        benchmark_report=bench_report,
        watertight_summaries=tuple(watertight_rows),
        failure_reports=tuple(failure_rows),
        provenance_notice=notice,
        clinically_validated=False,
    )
    return run_res, p4_rep


def write_p4_evaluation_reports(
    report: P4EvaluationReport,
    output_dir: str,
    *,
    stem: str = "p4_evaluation_report",
    overwrite: bool = False,
) -> Dict[str, str]:
    """Write combined P4 JSON + Markdown reports cleanly via P3 serializers without silent overwrites."""
    p4_json_path = os.path.join(output_dir, f"{stem}_full.json")
    if os.path.exists(p4_json_path) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing P4 report: {p4_json_path!r}")

    json_p3, md_p3 = write_benchmark_report_files(
        report.benchmark_report,
        output_dir,
        stem=f"{stem}_p3_benchmark",
        overwrite=overwrite,
    )
    with open(p4_json_path, "w", encoding="utf-8") as f:
        json.dump(report.to_dict(), f, indent=2, sort_keys=True)
    return {"p4_full_json": p4_json_path, "p3_json": json_p3, "p3_markdown": md_p3}
