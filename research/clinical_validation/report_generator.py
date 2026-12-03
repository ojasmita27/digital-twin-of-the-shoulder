"""
Machine-readable (JSON) and human-readable (Markdown) validation report generation
for ShoulderTwin CT morphometry and reliability studies.

Strictly distinguishes synthetic analytical benchmarks from real expert CT validation.
Preserves `MeasurementStatus` levels (never promoting EXPERIMENTAL metrics).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.clinical_morphometry import MeasurementStatus, serialize_dataclass
from research.round9_ate_ablation.se3 import COORDINATE_SYSTEM, LENGTH_UNIT

from .annotation_schema import ANNOTATION_SCHEMA_VERSION, AnnotationValidationError
from .dataset_manifest import DATASET_MANIFEST_VERSION, DatasetManifest
from .quality_control import CaseQCReport, QCStatus
from .validation_engine import MorphometryStudyValidation, ReliabilityAssessment

REPORT_SCHEMA_VERSION = "1.0.0"

_SYNTHETIC_BANNER = (
    "SYNTHETIC BENCHMARK ONLY: Results below are derived from controlled analytical synthetic "
    "test fixtures and DO NOT constitute clinical CT validation or diagnostic accuracy evidence."
)


class ValidationKind(str, Enum):
    SYNTHETIC_BENCHMARK = "synthetic_benchmark"
    EXPERT_CT_VALIDATION = "expert_ct_validation"


@dataclass(frozen=True)
class MeasurementValidationReportBlock:
    """Validation metrics and status provenance for one morphometric quantity."""

    measurement_name: str
    measurement_status: str
    reference_method: str
    sample_count: int
    valid_count: int
    missing_count: int
    missing_data_rate: float
    error_statistics: Dict[str, Any]
    status_counts: Dict[str, int]
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


@dataclass(frozen=True)
class ValidationStudyReport:
    """Complete JSON- and Markdown-serializable validation study report."""

    report_schema_version: str
    validation_kind: ValidationKind
    synthetic_only_banner: Optional[str]
    dataset_name: str
    dataset_version: str
    num_cases: int
    num_annotations: int
    included_case_count: int
    excluded_case_count: int
    compatible_case_count: int
    compatibility_issues: Tuple[str, ...]
    measurements: Tuple[MeasurementValidationReportBlock, ...]
    landmark_pooled_summary: Dict[str, Any]
    per_landmark_summaries: Dict[str, Dict[str, Any]]
    subluxation_direction_agreement: Dict[str, Any]
    quality_control_outcomes: Dict[str, Any]
    reliability_outcomes: Tuple[Dict[str, Any], ...]
    limitations: Tuple[str, ...]
    reproducibility: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    def to_markdown(self) -> str:
        lines: List[str] = []
        title = (
            "ShoulderTwin Synthetic Morphometry Validation Report"
            if self.validation_kind == ValidationKind.SYNTHETIC_BENCHMARK
            else "ShoulderTwin Expert CT Morphometry Validation Report"
        )
        lines.append(f"# {title}")
        lines.append("")
        if self.synthetic_only_banner:
            lines.append(f"> **NOTICE:** {self.synthetic_only_banner}")
            lines.append("")

        lines.append("## Cohort & Dataset Provenance")
        lines.append(f"- **Validation kind:** `{self.validation_kind.value}`")
        lines.append(f"- **Dataset:** `{self.dataset_name}` (version `{self.dataset_version}`)")
        lines.append(f"- **Cases / Annotations:** {self.num_cases} cases, {self.num_annotations} annotation sessions")
        lines.append(
            f"- **Cohort status:** {self.included_case_count} included, {self.excluded_case_count} excluded"
        )
        lines.append(
            f"- **Schema/Unit compatibility:** {self.compatible_case_count}/{self.num_cases} paired cases compatible"
        )
        lines.append("")

        lines.append("## Measurement Validation Summary")
        lines.append("")
        lines.append(
            "| Measurement | Status | Reference Method | Valid / Total | Missing Rate | MAE / Mean Err | Median Abs | 95th Pct | Max Abs |"
        )
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
        for m in self.measurements:
            es = m.error_statistics
            lines.append(
                "| {name} | `{status}` | {ref} | {valid}/{total} | {miss:.1%} | {mean} | {med} | {p95} | {mx} |".format(
                    name=m.measurement_name,
                    status=m.measurement_status,
                    ref=m.reference_method,
                    valid=m.valid_count,
                    total=m.sample_count,
                    miss=m.missing_data_rate,
                    mean=_fmt_num(es.get("mean_abs")),
                    med=_fmt_num(es.get("median_abs")),
                    p95=_fmt_num(es.get("percentile_95_abs")),
                    mx=_fmt_num(es.get("max_abs")),
                )
            )
        lines.append("")

        lines.append("## Pooled Landmark 3D Localization Summary (mm)")
        lp = self.landmark_pooled_summary
        lines.append(
            f"- Valid landmarks: {lp.get('n_valid', 0)}/{lp.get('n_total', 0)} "
            f"(missing rate: {lp.get('missing_rate', 0.0):.1%})"
        )
        lines.append(
            f"- Mean: {_fmt_num(lp.get('mean_abs'))} mm | Median: {_fmt_num(lp.get('median_abs'))} mm | "
            f"SD: {_fmt_num(lp.get('std_abs'))} mm | 95th pct: {_fmt_num(lp.get('percentile_95_abs'))} mm | "
            f"Max: {_fmt_num(lp.get('max_abs'))} mm"
        )
        lines.append("")

        lines.append("## Quality Control Outcomes")
        qco = self.quality_control_outcomes
        lines.append(f"- **Overall annotation QC counts:** `{qco.get('overall_status_counts', {})}`")
        if qco.get("threshold_assumptions_note"):
            lines.append(f"- **Assumptions:** {qco['threshold_assumptions_note']}")
        lines.append("")

        lines.append("## Intra-Rater & Inter-Rater Reliability")
        if not self.reliability_outcomes:
            lines.append("- No multi-session or multi-rater reliability runs included.")
        else:
            for rel in self.reliability_outcomes:
                ba = rel.get("bland_altman")
                icc = rel.get("icc", {})
                ba_str = (
                    f"bias={_fmt_num(ba.get('mean_bias'))}, LoA=[{_fmt_num(ba.get('loa_lower'))}, {_fmt_num(ba.get('loa_upper'))}]"
                    if ba and ba.get("computable")
                    else f"not computable ({ba.get('reason_not_computable') if ba else 'k>2'})"
                )
                icc_str = (
                    f"ICC(2,1)={_fmt_num(icc.get('icc_2_1_absolute_agreement'))}, ICC(3,1)={_fmt_num(icc.get('icc_3_1_consistency'))}"
                    if icc.get("computable")
                    else f"not computable ({icc.get('reason_not_computable')})"
                )
                lines.append(
                    f"- **{rel['comparison_kind']} / {rel['metric_name']}** ({', '.join(rel['rater_or_session_labels'])}, "
                    f"complete={rel['n_complete_cases']}/{rel['n_cases_total']}): {ba_str}; {icc_str}"
                )
        lines.append("")

        lines.append("## Limitations & Clinical Safety Boundaries")
        for lim in self.limitations:
            lines.append(f"- {lim}")
        lines.append("")

        lines.append("## Reproducibility Metadata")
        for key in sorted(self.reproducibility.keys()):
            lines.append(f"- **{key}:** `{self.reproducibility[key]}`")
        lines.append("")
        return "\n".join(lines)


def _fmt_num(val: Any) -> str:
    if val is None:
        return "N/A"
    if isinstance(val, (int, float)):
        return f"{val:.3f}"
    return str(val)


def _collapse_status_label(status_counts: Mapping[str, int], default_status: str = MeasurementStatus.COMPUTED.value) -> str:
    active = [k for k, v in status_counts.items() if v > 0]
    if not active:
        return default_status
    if len(active) == 1:
        return active[0]
    return "MIXED(" + ", ".join(f"{k}:{status_counts[k]}" for k in active) + ")"


def generate_validation_report(
    study_validation: MorphometryStudyValidation,
    dataset_manifest: DatasetManifest,
    qc_reports: Sequence[CaseQCReport],
    *,
    validation_kind: Optional[ValidationKind] = None,
    reliability_assessments: Sequence[ReliabilityAssessment] = (),
    reference_methods: Optional[Mapping[str, str]] = None,
    limitations: Sequence[str] = (),
    random_seed: Optional[int] = None,
    reproducibility_extras: Optional[Mapping[str, Any]] = None,
) -> ValidationStudyReport:
    """
    Assemble a structured `ValidationStudyReport` (JSON + Markdown) from validation outputs,
    manifest metadata, QC checks, and optional rater reliability results.
    """
    if not isinstance(dataset_manifest, DatasetManifest):
        raise AnnotationValidationError("dataset_manifest must be a DatasetManifest instance.")

    if validation_kind is None:
        inferred_kind = (
            ValidationKind.SYNTHETIC_BENCHMARK
            if dataset_manifest.has_synthetic_cases and not dataset_manifest.has_real_ct_cases
            else ValidationKind.EXPERT_CT_VALIDATION
        )
    else:
        inferred_kind = ValidationKind(validation_kind)

    banner: Optional[str] = None
    if inferred_kind == ValidationKind.SYNTHETIC_BENCHMARK or dataset_manifest.has_synthetic_cases:
        banner = _SYNTHETIC_BANNER

    ref_map = dict(reference_methods or {})
    default_refs = {
        "landmark_localization_pooled_mm": "Expert 3D anatomical landmarks (DICOM_LPS mm)",
        "glenoid_center_error_mm": "Expert glenoid center / native articular centroid (DICOM_LPS mm)",
        "glenoid_normal_angular_error_deg": "Expert glenoid articular plane / native joint-line normal",
        "glenoid_plane_rms_diff_mm": "Expert glenoid articular plane RMS residual (mm)",
        "humeral_sphere_center_error_mm": "Expert humeral head center / articular ROI sphere fit (mm)",
        "humeral_sphere_radius_error_mm": "Expert humeral head radius / articular ROI sphere fit (mm)",
        "plane_version_deg": "Expert CT scapular-plane glenoid version reference (deg)",
        "plane_inclination_deg": "Expert CT scapular-plane glenoid inclination reference (deg)",
        "friedman_version_deg": "Expert CT Friedman axial glenoid version reference (deg)",
        "maurer_beta_deg": "Expert CT Maurer glenoid beta-angle reference (deg)",
        "friedman_posterior_subluxation_pct": "Expert CT scapulohumeral posterior subluxation index (%)",
    }
    default_refs.update(ref_map)

    blocks: List[MeasurementValidationReportBlock] = []

    def _add_scalar_block(
        name: str,
        summary_dict: Dict[str, Any],
        *,
        status_counts: Optional[Dict[str, int]] = None,
        default_status: str = MeasurementStatus.COMPUTED.value,
        notes: Optional[str] = None,
    ) -> None:
        sc = status_counts or {default_status: int(summary_dict["n_valid"])}
        blocks.append(
            MeasurementValidationReportBlock(
                measurement_name=name,
                measurement_status=_collapse_status_label(sc, default_status=default_status),
                reference_method=default_refs.get(name, "Expert CT reference"),
                sample_count=int(summary_dict["n_total"]),
                valid_count=int(summary_dict["n_valid"]),
                missing_count=int(summary_dict["n_missing"]),
                missing_data_rate=float(summary_dict["missing_rate"]),
                error_statistics=summary_dict,
                status_counts=sc,
                notes=notes or summary_dict.get("notes"),
            )
        )

    lm_pool_d = study_validation.landmark_validation.pooled.to_dict()
    _add_scalar_block("landmark_localization_pooled_mm", lm_pool_d)

    geom = study_validation.geometry_validation
    _add_scalar_block("glenoid_center_error_mm", geom.glenoid_center_error_mm.to_dict())
    _add_scalar_block("glenoid_normal_angular_error_deg", geom.glenoid_normal_angular_error_deg.to_dict())
    _add_scalar_block("glenoid_plane_rms_diff_mm", geom.glenoid_plane_rms_diff_mm.to_dict())
    _add_scalar_block("humeral_sphere_center_error_mm", geom.humeral_sphere_center_error_mm.to_dict())
    _add_scalar_block("humeral_sphere_radius_error_mm", geom.humeral_sphere_radius_error_mm.to_dict())

    for ang in (
        study_validation.plane_version_validation,
        study_validation.plane_inclination_validation,
        study_validation.friedman_version_validation,
        study_validation.maurer_beta_validation,
    ):
        _add_scalar_block(
            ang.metric_name,
            ang.error_summary.to_dict(),
            status_counts=dict(ang.status_counts),
            notes=ang.notes,
        )

    sub = study_validation.subluxation_validation
    _add_scalar_block(
        "friedman_posterior_subluxation_pct",
        sub.index_difference_pct.to_dict(),
        default_status=MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS.value,
        notes="; ".join(sub.missing_reasons) if sub.missing_reasons else None,
    )

    qc_overall_counts: Dict[str, int] = {s.value: 0 for s in QCStatus}
    check_fail_counts: Dict[str, int] = {}
    check_warn_counts: Dict[str, int] = {}
    for rep in qc_reports:
        qc_overall_counts[rep.overall_status.value] = qc_overall_counts.get(rep.overall_status.value, 0) + 1
        for chk in rep.checks:
            if chk.status == QCStatus.FAIL:
                check_fail_counts[chk.check_name] = check_fail_counts.get(chk.check_name, 0) + 1
            elif chk.status == QCStatus.WARNING:
                check_warn_counts[chk.check_name] = check_warn_counts.get(chk.check_name, 0) + 1

    qc_outcomes = {
        "total_bundles_checked": len(qc_reports),
        "overall_status_counts": qc_overall_counts,
        "failed_checks_by_name": check_fail_counts,
        "warning_checks_by_name": check_warn_counts,
        "threshold_assumptions_note": (
            "All QC spacing, anisotropy, minimum point-count, and span thresholds are uncalibrated "
            "research sanity assumptions, not validated clinical acceptance limits."
        ),
    }

    default_limitations = [
        "Research-only validation package; not cleared for clinical diagnosis or surgical decision-making.",
        "EXPERIMENTAL morphometric quantities (e.g., algorithmic Walch staging without expert review, uncalibrated implant-bridge angles) remain marked EXPERIMENTAL and are not promoted to clinically validated.",
        "QC thresholds and minimum paired reliability sample counts (n >= 5) are explicit uncalibrated research assumptions.",
    ]
    if dataset_manifest.has_synthetic_cases:
        default_limitations.insert(
            0,
            "Includes synthetic geometric cases generated with known analytical parameters; cannot establish clinical CT generalization.",
        )
    all_limitations = tuple(default_limitations) + tuple(limitations)

    repro: Dict[str, Any] = {
        "python_version": sys.version.split()[0],
        "canonical_coordinate_system": COORDINATE_SYSTEM,
        "canonical_length_unit": LENGTH_UNIT,
        "annotation_schema_version": ANNOTATION_SCHEMA_VERSION,
        "dataset_manifest_version": DATASET_MANIFEST_VERSION,
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "cohort_has_synthetic_cases": dataset_manifest.has_synthetic_cases,
        "cohort_has_real_ct_cases": dataset_manifest.has_real_ct_cases,
    }
    if random_seed is not None:
        repro["random_seed"] = int(random_seed)
    if reproducibility_extras:
        repro.update(reproducibility_extras)

    return ValidationStudyReport(
        report_schema_version=REPORT_SCHEMA_VERSION,
        validation_kind=inferred_kind,
        synthetic_only_banner=banner,
        dataset_name=dataset_manifest.dataset_name,
        dataset_version=dataset_manifest.dataset_version,
        num_cases=study_validation.num_cases,
        num_annotations=dataset_manifest.num_annotations,
        included_case_count=dataset_manifest.included_case_count,
        excluded_case_count=dataset_manifest.excluded_case_count,
        compatible_case_count=study_validation.compatible_case_count,
        compatibility_issues=study_validation.compatibility_issues,
        measurements=tuple(blocks),
        landmark_pooled_summary=lm_pool_d,
        per_landmark_summaries={
            k: v.to_dict() for k, v in study_validation.landmark_validation.per_landmark.items()
        },
        subluxation_direction_agreement={
            "agreement_count": sub.direction_agreement_count,
            "evaluated_count": sub.direction_evaluated_count,
            "agreement_rate": sub.direction_agreement_rate,
            "neutral_band_half_width_pct": sub.neutral_band_half_width_pct,
        },
        quality_control_outcomes=qc_outcomes,
        reliability_outcomes=tuple(r.to_dict() for r in reliability_assessments),
        limitations=all_limitations,
        reproducibility=repro,
    )
