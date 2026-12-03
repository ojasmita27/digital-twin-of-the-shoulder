"""
Paired statistical analysis & uncertainty summary module for segmentation benchmarks.

Enforces:
- Strictly paired per-case comparisons (never uses inappropriate independent two-sample tests).
- Explicit small-cohort warnings and refusal to compute confidence intervals or p-values
  when paired sample counts are insufficient (e.g., n < 5).
- Deterministic, seed-isolated percentile bootstrap confidence intervals.
- Failure/exclusion rates, quantile distributions, and configuration sensitivity summaries.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .benchmark_schema import BenchmarkCohortType, BenchmarkValidationError, ExecutionStatus, serialize_benchmark_obj
from .comparison import CaseSegmentationComparison, _median

MIN_BOOTSTRAP_SAMPLES_FOR_CI = 5


def _linear_percentile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _exact_two_sided_sign_test_pvalue(diffs: Sequence[float]) -> Optional[float]:
    """Exact two-sided binomial sign test on non-zero paired differences (pure stdlib)."""
    nonzero = [d for d in diffs if abs(d) > 1e-12]
    n = len(nonzero)
    if n < MIN_BOOTSTRAP_SAMPLES_FOR_CI:
        return None
    k_pos = sum(1 for d in nonzero if d > 0.0)
    k_min = min(k_pos, n - k_pos)
    tail = sum(math.comb(n, i) for i in range(k_min + 1)) * (0.5 ** n)
    return min(1.0, 2.0 * tail)


@dataclass(frozen=True)
class BootstrapCIResult:
    """Reproducible percentile bootstrap confidence interval summary."""

    n_valid: int
    statistic_name: str
    point_estimate: Optional[float]
    ci_computable: bool
    confidence_level: float
    n_resamples: int
    seed: int
    ci_low: Optional[float]
    ci_high: Optional[float]
    small_cohort_warning: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


def bootstrap_paired_ci(
    values: Sequence[float],
    *,
    statistic: str = "mean",
    seed: int = 20261203,
    n_resamples: int = 1000,
    confidence_level: float = 0.95,
    min_n_for_ci: int = MIN_BOOTSTRAP_SAMPLES_FOR_CI,
) -> BootstrapCIResult:
    """
    Compute deterministic percentile bootstrap confidence intervals for a 1D sequence of
    paired differences or single-method case values. Withholds CI when `n < min_n_for_ci`.
    """
    if statistic not in {"mean", "median"}:
        raise BenchmarkValidationError(f"Unsupported bootstrap statistic '{statistic}'; use 'mean' or 'median'.")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise BenchmarkValidationError("seed must be an integer.")
    if isinstance(n_resamples, bool) or n_resamples < 100:
        raise BenchmarkValidationError("n_resamples must be >= 100.")
    if not (0.5 <= confidence_level < 1.0):
        raise BenchmarkValidationError("confidence_level must lie in [0.5, 1.0).")

    n = len(values)
    if n == 0:
        return BootstrapCIResult(
            n_valid=0,
            statistic_name=statistic,
            point_estimate=None,
            ci_computable=False,
            confidence_level=confidence_level,
            n_resamples=n_resamples,
            seed=seed,
            ci_low=None,
            ci_high=None,
            small_cohort_warning="No valid observations available.",
        )

    vals = [float(v) for v in values]
    point = (sum(vals) / float(n)) if statistic == "mean" else _median(sorted(vals))

    if n < min_n_for_ci:
        return BootstrapCIResult(
            n_valid=n,
            statistic_name=statistic,
            point_estimate=point,
            ci_computable=False,
            confidence_level=confidence_level,
            n_resamples=n_resamples,
            seed=seed,
            ci_low=None,
            ci_high=None,
            small_cohort_warning=(
                f"Small cohort (n={n} < {min_n_for_ci}): bootstrap CI withheld to avoid overstating precision."
            ),
        )

    rng = random.Random(seed)
    boot_stats: List[float] = []
    for _ in range(n_resamples):
        sample = [vals[rng.randrange(n)] for _ in range(n)]
        if statistic == "mean":
            boot_stats.append(sum(sample) / float(n))
        else:
            boot_stats.append(_median(sorted(sample)))

    boot_stats.sort()
    alpha = 1.0 - confidence_level
    ci_low = _linear_percentile(boot_stats, alpha * 0.5)
    ci_high = _linear_percentile(boot_stats, 1.0 - alpha * 0.5)
    warning = (
        f"Caution: modest paired sample size (n={n}); interpret bootstrap CI as exploratory only."
        if n < 15
        else None
    )
    return BootstrapCIResult(
        n_valid=n,
        statistic_name=statistic,
        point_estimate=point,
        ci_computable=True,
        confidence_level=confidence_level,
        n_resamples=n_resamples,
        seed=seed,
        ci_low=ci_low,
        ci_high=ci_high,
        small_cohort_warning=warning,
    )


@dataclass(frozen=True)
class CaseDistributionSummary:
    """Non-parametric quantile distribution across valid cases for one metric."""

    metric_name: str
    n_total: int
    n_valid: int
    n_missing: int
    mean: Optional[float]
    std: Optional[float]
    min_val: Optional[float]
    p25: Optional[float]
    median: Optional[float]
    p75: Optional[float]
    p95: Optional[float]
    max_val: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


def summarize_case_distribution(name: str, values: Sequence[Optional[float]]) -> CaseDistributionSummary:
    n_total = len(values)
    valid = sorted(float(v) for v in values if v is not None)
    n_valid = len(valid)
    n_miss = n_total - n_valid
    if n_valid == 0:
        return CaseDistributionSummary(
            metric_name=name,
            n_total=n_total,
            n_valid=0,
            n_missing=n_miss,
            mean=None,
            std=None,
            min_val=None,
            p25=None,
            median=None,
            p75=None,
            p95=None,
            max_val=None,
        )
    mean_v = sum(valid) / float(n_valid)
    std_v = math.sqrt(sum((x - mean_v) ** 2 for x in valid) / float(n_valid - 1)) if n_valid >= 2 else None
    return CaseDistributionSummary(
        metric_name=name,
        n_total=n_total,
        n_valid=n_valid,
        n_missing=n_miss,
        mean=mean_v,
        std=std_v,
        min_val=valid[0],
        p25=_linear_percentile(valid, 0.25),
        median=_median(valid),
        p75=_linear_percentile(valid, 0.75),
        p95=_linear_percentile(valid, 0.95),
        max_val=valid[-1],
    )


@dataclass(frozen=True)
class PairedMethodComparisonResult:
    """Strictly paired per-case comparison (method_a - method_b) on identical case IDs."""

    metric_name: str
    cohort_type: BenchmarkCohortType
    method_a: str
    method_b: str
    n_total_cases: int
    n_paired_valid: int
    n_paired_excluded: int
    excluded_case_ids: Tuple[str, ...]
    mean_diff: Optional[float]
    median_diff: Optional[float]
    std_diff: Optional[float]
    min_diff: Optional[float]
    max_diff: Optional[float]
    bootstrap_mean_ci: BootstrapCIResult
    bootstrap_median_ci: BootstrapCIResult
    sign_test_two_sided_p: Optional[float]
    interpretation_note: str

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


def compute_paired_metric_comparison(
    *,
    metric_name: str,
    cohort_type: BenchmarkCohortType,
    method_a_key: str,
    method_b_key: str,
    cases_a: Sequence[CaseSegmentationComparison],
    cases_b: Sequence[CaseSegmentationComparison],
    extractor: Callable[[CaseSegmentationComparison], Optional[float]],
    bootstrap_seed: int = 20261203,
    n_resamples: int = 1000,
) -> PairedMethodComparisonResult:
    """Compare two segmentation methods strictly per case_id (never as independent samples)."""
    map_a = {c.research_case_id: c for c in cases_a if c.cohort_type == cohort_type}
    map_b = {c.research_case_id: c for c in cases_b if c.cohort_type == cohort_type}
    all_ids = sorted(set(map_a.keys()) | set(map_b.keys()))

    diffs: List[float] = []
    excluded: List[str] = []
    for cid in all_ids:
        ca = map_a.get(cid)
        cb = map_b.get(cid)
        if (
            ca is None
            or cb is None
            or ca.execution_status != ExecutionStatus.EXECUTED
            or cb.execution_status != ExecutionStatus.EXECUTED
        ):
            excluded.append(cid)
            continue
        va = extractor(ca)
        vb = extractor(cb)
        if va is None or vb is None:
            excluded.append(cid)
            continue
        diffs.append(float(va) - float(vb))

    n_valid = len(diffs)
    s_diffs = sorted(diffs)
    mean_d = (sum(diffs) / float(n_valid)) if n_valid > 0 else None
    med_d = _median(s_diffs) if n_valid > 0 else None
    std_d = (
        math.sqrt(sum((d - mean_d) ** 2 for d in diffs) / float(n_valid - 1))
        if n_valid >= 2 and mean_d is not None
        else None
    )

    boot_mean = bootstrap_paired_ci(
        diffs, statistic="mean", seed=bootstrap_seed, n_resamples=n_resamples
    )
    boot_med = bootstrap_paired_ci(
        diffs, statistic="median", seed=bootstrap_seed + 1, n_resamples=n_resamples
    )
    sign_p = _exact_two_sided_sign_test_pvalue(diffs)

    if n_valid == 0:
        note = "No valid paired observations (at least one method unavailable, failed, or non-computable)."
    elif not boot_mean.ci_computable:
        note = f"Paired sample count n={n_valid} < {MIN_BOOTSTRAP_SAMPLES_FOR_CI}; CIs and hypothesis tests withheld."
    else:
        note = "Paired comparison computed on matched case IDs (sign test + seeded percentile bootstrap)."

    return PairedMethodComparisonResult(
        metric_name=metric_name,
        cohort_type=cohort_type,
        method_a=method_a_key,
        method_b=method_b_key,
        n_total_cases=len(all_ids),
        n_paired_valid=n_valid,
        n_paired_excluded=len(excluded),
        excluded_case_ids=tuple(excluded),
        mean_diff=mean_d,
        median_diff=med_d,
        std_diff=std_d,
        min_diff=(s_diffs[0] if s_diffs else None),
        max_diff=(s_diffs[-1] if s_diffs else None),
        bootstrap_mean_ci=boot_mean,
        bootstrap_median_ci=boot_med,
        sign_test_two_sided_p=sign_p,
        interpretation_note=note,
    )


@dataclass(frozen=True)
class ConfigurationSensitivityEntry:
    """Sensitivity of segmentation accuracy across varying configuration parameters."""

    config_label: str
    config_params: Dict[str, Any]
    n_cases_total: int
    n_cases_executed: int
    scapula_mean_dice: Optional[float]
    humerus_mean_dice: Optional[float]
    scapula_mean_hd95_mm: Optional[float]
    humerus_mean_hd95_mm: Optional[float]
    empty_mask_case_count: int

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)
