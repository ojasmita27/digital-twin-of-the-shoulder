"""
JSON & Markdown scientific report generation for ShoulderTwin P3 CT segmentation benchmarks.

Produces:
- Structured JSON report (`to_json()`)
- Publication-oriented Markdown report (`to_markdown()`)
- Per-case records, Scapula/Humerus model comparison tables, downstream morphometry error tables,
  A/T/E impact tables, paired statistical tests, reproducibility manifest, and failure/exclusion notes.
- Strict distinction between SYNTHETIC_PHANTOM and EXPERT_REFERENCE cohorts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .benchmark_runner import BenchmarkRunResult
from .benchmark_schema import (
    BENCHMARK_SCHEMA_VERSION,
    BenchmarkCohortType,
    BenchmarkValidationError,
    ExecutionStatus,
    serialize_benchmark_obj,
)
from .statistics import (
    ConfigurationSensitivityEntry,
    PairedMethodComparisonResult,
    compute_paired_metric_comparison,
)

REPORT_PACKAGE_VERSION = "1.0.0-p3"


def _fmt(val: Optional[float], digits: int = 3) -> str:
    if val is None:
        return "N/A"
    return f"{val:.{digits}f}"


@dataclass(frozen=True)
class ReproducibilityManifest:
    schema_version: str
    report_package_version: str
    cohort_type: str
    coordinate_system: str
    length_unit: str
    clinically_validated: bool
    models_evaluated: Tuple[Dict[str, Any], ...]
    seeds_used: Tuple[int, ...]
    host_hardware: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


@dataclass(frozen=True)
class BenchmarkScientificReport:
    """Complete JSON/Markdown serializable P3 benchmark & downstream error-propagation report."""

    study_title: str
    cohort_type: BenchmarkCohortType
    cohort_disclaimer: str
    clinically_validated: bool
    reproducibility_manifest: ReproducibilityManifest
    per_case_records: Tuple[Dict[str, Any], ...]
    model_comparisons: Dict[str, Any]
    downstream_morphometry: Dict[str, Any]
    per_case_morphometry: Tuple[Dict[str, Any], ...]
    per_case_ate_impact: Tuple[Dict[str, Any], ...]
    paired_comparisons: Tuple[PairedMethodComparisonResult, ...] = ()
    configuration_sensitivity: Tuple[ConfigurationSensitivityEntry, ...] = ()
    limitations_and_exclusions: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    def to_markdown(self) -> str:
        lines: List[str] = [
            f"# {self.study_title}",
            "",
            f"- **Cohort Type:** `{self.cohort_type.value}`",
            f"- **Clinical Validation Permitted:** `{self.clinically_validated}`",
            f"- **Notice:** {self.cohort_disclaimer}",
            "",
            "## 1. Segmentation Model Comparison (Scapula & Humerus Separately)",
            "",
            "| Method | Status (Exec / Total) | Failure Rate | Cross-Bone Leak | Scapula Dice (Mean/Med) | Scapula HD95 (mm) | Humerus Dice (Mean/Med) | Humerus HD95 (mm) |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]

        for mkey, agg in self.model_comparisons.items():
            sc = agg["scapula"]
            hu = agg["humerus"]
            fail_pct = f"{100.0 * agg['failure_or_exclusion_rate']:.1f}%"
            leak_str = (
                f"{100.0 * agg['cross_bone_overlap_rate']:.1f}%"
                if agg["cross_bone_overlap_rate"] is not None
                else "N/A"
            )
            lines.append(
                f"| `{mkey}` | {agg['n_cases_executed']} / {agg['n_cases_total']} | {fail_pct} | {leak_str} | "
                f"{_fmt(sc['dice']['mean'])} / {_fmt(sc['dice']['median'])} | {_fmt(sc['hd95_mm']['mean'], 2)} | "
                f"{_fmt(hu['dice']['mean'])} / {_fmt(hu['dice']['median'])} | {_fmt(hu['hd95_mm']['mean'], 2)} |"
            )

        lines.extend(
            [
                "",
                "### Volumetric & Surface Area Discrepancies",
                "",
                "| Method | Scapula IoU | Scapula Vol Diff (mm^3) | Scapula Area Diff (mm^2) | Scapula Empty Rate | Humerus IoU | Humerus Vol Diff (mm^3) | Humerus Area Diff (mm^2) | Humerus Empty Rate |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for mkey, agg in self.model_comparisons.items():
            sc = agg["scapula"]
            hu = agg["humerus"]
            lines.append(
                f"| `{mkey}` | {_fmt(sc['iou']['mean'])} | {_fmt(sc['volume_diff_mm3']['mean'], 2)} | "
                f"{_fmt(sc['surface_area_diff_mm2']['mean'], 2)} | {_fmt(sc['empty_mask_rate'], 3)} | "
                f"{_fmt(hu['iou']['mean'])} | {_fmt(hu['volume_diff_mm3']['mean'], 2)} | "
                f"{_fmt(hu['surface_area_diff_mm2']['mean'], 2)} | {_fmt(hu['empty_mask_rate'], 3)} |"
            )

        lines.extend(
            [
                "",
                "## 2. Downstream Morphometry Error Propagation",
                "",
                "| Method | Cases Eval / No-Ref / Fail | Glenoid Center Err (mm) | Plane Normal Err (deg) | Version Diff (deg) | Inclination Diff (deg) | Humeral Center Err (mm) | Humeral Radius Diff (mm) | Subluxation Diff (%) | NOT_COMPUTABLE Count |",
                "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for mkey, dm in self.downstream_morphometry.items():
            lines.append(
                f"| `{mkey}` | {dm['n_cases_evaluated']} / {dm['n_cases_no_expert_ref']} / {dm['n_cases_failed_or_unavailable']} | "
                f"{_fmt(dm['glenoid_center_error_mm']['mean_abs'], 2)} | "
                f"{_fmt(dm['glenoid_plane_normal_error_deg']['mean_abs'], 2)} | "
                f"{_fmt(dm['plane_version_diff_deg']['signed_mean'], 2)} | "
                f"{_fmt(dm['plane_inclination_diff_deg']['signed_mean'], 2)} | "
                f"{_fmt(dm['humeral_center_error_mm']['mean_abs'], 2)} | "
                f"{_fmt(dm['humeral_radius_diff_mm']['signed_mean'], 2)} | "
                f"{_fmt(dm['subluxation_diff_pct']['signed_mean'], 2)} | "
                f"{dm['total_not_computable_measurements']} |"
            )

        lines.extend(
            [
                "",
                "## 3. Downstream A/T/E Impact Records",
                "",
                "| Case ID | Method | Input Perturbation | Planning Impact | Glenoid Shift (mm) | Candidate Changed | True Feas Delta | Robust Count Delta |",
                "|---|---|---|---|---:|---|---:|---:|",
            ]
        )
        for rec in self.per_case_ate_impact:
            chg = "N/A" if rec["candidate_changed"] is None else str(rec["candidate_changed"])
            lines.append(
                f"| `{rec['research_case_id']}` | `{rec['method_key']}` | `{rec['input_perturbation_status']}` | "
                f"`{rec['planning_impact_status']}` | {_fmt(rec['glenoid_center_shift_mm'], 2)} | {chg} | "
                f"{_fmt(rec['feasibility_delta_under_ref_eval'], 3)} | "
                f"{rec['robust_feasible_count_delta'] if rec['robust_feasible_count_delta'] is not None else 'N/A'} |"
            )

        if self.paired_comparisons:
            lines.extend(
                [
                    "",
                    "## 4. Paired Statistical Comparisons",
                    "",
                    "| Metric | Method A vs B | Paired Valid / Excl | Mean Diff | Median Diff | Bootstrap Mean 95% CI | Sign-Test p | Note |",
                    "|---|---|---|---:|---:|---|---:|---|",
                ]
            )
            for pc in self.paired_comparisons:
                ci = pc.bootstrap_mean_ci
                ci_str = (
                    f"[{_fmt(ci.ci_low, 4)}, {_fmt(ci.ci_high, 4)}] (seed={ci.seed})"
                    if ci.ci_computable
                    else f"Withheld ({ci.small_cohort_warning or 'n too small'})"
                )
                lines.append(
                    f"| `{pc.metric_name}` | `{pc.method_a}` vs `{pc.method_b}` | {pc.n_paired_valid} / {pc.n_paired_excluded} | "
                    f"{_fmt(pc.mean_diff, 4)} | {_fmt(pc.median_diff, 4)} | {ci_str} | {_fmt(pc.sign_test_two_sided_p, 4)} | "
                    f"{pc.interpretation_note} |"
                )

        if self.configuration_sensitivity:
            lines.extend(
                [
                    "",
                    "## 5. Configuration Sensitivity Analysis",
                    "",
                    "| Config Label | Exec / Total | Scapula Mean Dice | Humerus Mean Dice | Scapula Mean HD95 (mm) | Humerus Mean HD95 (mm) | Empty Cases |",
                    "|---|---|---:|---:|---:|---:|---:|",
                ]
            )
            for cs in self.configuration_sensitivity:
                lines.append(
                    f"| `{cs.config_label}` | {cs.n_cases_executed} / {cs.n_cases_total} | "
                    f"{_fmt(cs.scapula_mean_dice)} | {_fmt(cs.humerus_mean_dice)} | "
                    f"{_fmt(cs.scapula_mean_hd95_mm, 2)} | {_fmt(cs.humerus_mean_hd95_mm, 2)} | {cs.empty_mask_case_count} |"
                )

        lines.extend(
            [
                "",
                "## 6. Reproducibility Manifest",
                "",
                f"- **Schema Version:** `{self.reproducibility_manifest.schema_version}`",
                f"- **Report Package Version:** `{self.reproducibility_manifest.report_package_version}`",
                f"- **Coordinate System / Unit:** `{self.reproducibility_manifest.coordinate_system}` / `{self.reproducibility_manifest.length_unit}`",
                f"- **Seeds:** `{list(self.reproducibility_manifest.seeds_used)}`",
                f"- **Host Hardware:** `{json.dumps(self.reproducibility_manifest.host_hardware, sort_keys=True)}`",
                "",
                "## 7. Limitations, Missing Data, Failures & Exclusions",
                "",
            ]
        )
        for item in self.limitations_and_exclusions:
            lines.append(f"- {item}")
        lines.append("")
        return "\n".join(lines)


def build_benchmark_report(
    run_result: BenchmarkRunResult,
    *,
    study_title: str = "ShoulderTwin P3 CT Segmentation & Downstream Validation Benchmark",
    paired_baseline_method: str = "classical_hu_cc",
    bootstrap_seed: int = 20261203,
    configuration_sensitivity: Sequence[ConfigurationSensitivityEntry] = (),
) -> BenchmarkScientificReport:
    """Construct a complete JSON + Markdown `BenchmarkScientificReport` from a `BenchmarkRunResult`."""
    if not isinstance(run_result, BenchmarkRunResult):
        raise BenchmarkValidationError("run_result must be a BenchmarkRunResult instance.")

    cohort = run_result.cohort_type
    if cohort == BenchmarkCohortType.SYNTHETIC_PHANTOM:
        disclaimer = (
            "SYNTHETIC PHANTOM BENCHMARK ONLY: Quantitative scores verify geometric pipeline correctness and "
            "propagation behavior on analytical phantoms and DO NOT demonstrate real clinical CT segmentation accuracy."
        )
    else:
        disclaimer = (
            "EXPERT REFERENCE RESEARCH BENCHMARK: De-identified research CT evaluation only; "
            "not cleared for clinical deployment or automated diagnosis."
        )

    models_seen: Dict[str, Dict[str, Any]] = {}
    for rec in run_result.records:
        if rec.segmentation_method not in models_seen:
            models_seen[rec.segmentation_method] = {
                "method_key": rec.segmentation_method,
                "model_name": rec.model_name,
                "model_version": rec.model_version,
                "checkpoint_sha256": rec.checkpoint_sha256,
                "license_id": rec.license_id,
                "commercial_use_permitted": rec.commercial_use_permitted,
                "execution_status_summary": rec.execution_status.value,
            }

    manifest = ReproducibilityManifest(
        schema_version=BENCHMARK_SCHEMA_VERSION,
        report_package_version=REPORT_PACKAGE_VERSION,
        cohort_type=cohort.value,
        coordinate_system="DICOM_LPS",
        length_unit="mm",
        clinically_validated=False,
        models_evaluated=tuple(models_seen.values()),
        seeds_used=tuple(sorted({r.reproducibility_seed for r in run_result.records})),
        host_hardware=serialize_benchmark_obj(run_result.host_hardware),
    )

    # Paired comparisons against baseline method if >= 2 methods registered
    paired_list: List[PairedMethodComparisonResult] = []
    if paired_baseline_method in run_result.method_keys:
        base_cases = [c for c in run_result.case_comparisons if c.method_key == paired_baseline_method]
        for other in run_result.method_keys:
            if other == paired_baseline_method:
                continue
            other_cases = [c for c in run_result.case_comparisons if c.method_key == other]
            paired_list.append(
                compute_paired_metric_comparison(
                    metric_name="scapula_dice",
                    cohort_type=cohort,
                    method_a_key=other,
                    method_b_key=paired_baseline_method,
                    cases_a=other_cases,
                    cases_b=base_cases,
                    extractor=lambda c: c.scapula.dice if c.scapula else None,
                    bootstrap_seed=bootstrap_seed,
                )
            )
            paired_list.append(
                compute_paired_metric_comparison(
                    metric_name="humerus_dice",
                    cohort_type=cohort,
                    method_a_key=other,
                    method_b_key=paired_baseline_method,
                    cases_a=other_cases,
                    cases_b=base_cases,
                    extractor=lambda c: c.humerus.dice if c.humerus else None,
                    bootstrap_seed=bootstrap_seed + 10,
                )
            )

    limitations: List[str] = [disclaimer]
    for mkey, agg in run_result.method_aggregates.items():
        if agg.excluded_case_reasons:
            sample_reason = next(iter(agg.excluded_case_reasons.values()))
            limitations.append(
                f"Method '{mkey}' had {len(agg.excluded_case_reasons)} non-executed/excluded case(s): {sample_reason}"
            )
    no_exp = sum(1 for m in run_result.morphometry_cases if m.status == "NOT_AVAILABLE_NO_EXPERT_REF")
    if no_exp > 0:
        limitations.append(
            f"{no_exp} case-method record(s) lacked independent expert landmarks/annotations and reported NOT_AVAILABLE_NO_EXPERT_REF."
        )
    ate_nc = sum(1 for a in run_result.ate_cases if a.planning_impact_status == "NOT_COMPUTABLE")
    if ate_nc > 0:
        limitations.append(
            f"{ate_nc} case-method A/T/E optimization impact check(s) reported NOT_COMPUTABLE (missing explicit implant/vault planning specs or valid frame)."
        )

    return BenchmarkScientificReport(
        study_title=study_title,
        cohort_type=cohort,
        cohort_disclaimer=disclaimer,
        clinically_validated=False,
        reproducibility_manifest=manifest,
        per_case_records=tuple(r.to_dict() for r in run_result.records),
        model_comparisons={k: v.to_dict() for k, v in run_result.method_aggregates.items()},
        downstream_morphometry={k: v.to_dict() for k, v in run_result.morphometry_aggregates.items()},
        per_case_morphometry=tuple(m.to_summary_dict() for m in run_result.morphometry_cases),
        per_case_ate_impact=tuple(a.to_dict() for a in run_result.ate_cases),
        paired_comparisons=tuple(paired_list),
        configuration_sensitivity=tuple(configuration_sensitivity),
        limitations_and_exclusions=tuple(limitations),
    )


def write_benchmark_report_files(
    report: BenchmarkScientificReport,
    output_dir: str,
    *,
    stem: str = "benchmark_report",
    overwrite: bool = False,
) -> Tuple[str, str]:
    """Write JSON and Markdown benchmark reports cleanly without overwriting unless permitted."""
    if not isinstance(report, BenchmarkScientificReport):
        raise BenchmarkValidationError("report must be a BenchmarkScientificReport instance.")
    json_path = os.path.join(output_dir, f"{stem}.json")
    md_path = os.path.join(output_dir, f"{stem}.md")
    for p in (json_path, md_path):
        if os.path.exists(p) and not overwrite:
            raise FileExistsError(f"Refusing to overwrite existing benchmark report file: {p!r}")

    os.makedirs(output_dir, exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        f.write(report.to_json())
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(report.to_markdown())
    return json_path, md_path
