"""
ShoulderTwin Research-Only P3 Segmentation Benchmark & Downstream Validation Package.

Provides reproducible dataset contracts, multi-method comparative runner, separate Scapula/Humerus
physical-spacing segmentation comparison, downstream clinical_morphometry error propagation,
research-only A/T/E impact analysis, paired bootstrap statistics, external GPU workflows,
and JSON/Markdown reporting.
"""

from .ate_impact import ATEImpactCaseResult, ATEReferencePlanningSpec, analyze_ate_downstream_impact
from .benchmark_runner import (
    BenchmarkInputCase,
    BenchmarkRunResult,
    RegisteredSegmentationMethod,
    default_comparative_methods,
    detect_host_hardware_profile,
    run_comparative_benchmark,
)
from .benchmark_schema import (
    BENCHMARK_SCHEMA_VERSION,
    BenchmarkCaseRecord,
    BenchmarkCohortType,
    BenchmarkValidationError,
    CTVolumeMetadataContract,
    ExecutionStatus,
    HardwareExecutionProfile,
    ReferenceAnnotationSource,
    SegmentationOutputReferences,
    serialize_benchmark_obj,
)
from .comparison import (
    PRIMARY_BENCHMARK_BONES,
    BoneAggregateComparison,
    BoneComparisonMetrics,
    CaseSegmentationComparison,
    MethodComparisonAggregate,
    MetricAggregateSummary,
    aggregate_method_comparisons,
    compare_case_segmentation,
)
from .gpu_workflow import (
    GpuArtifactVerificationResult,
    GpuWorkflowPlan,
    ReturnedGpuArtifactManifest,
    build_monai_gpu_workflow,
    build_totalsegmentator_gpu_workflow,
    verify_returned_gpu_artifact,
)
from .morphometry_propagation import (
    ErrorPropagationCoupling,
    MorphometryPropagationAggregate,
    MorphometryPropagationCaseResult,
    PropagationMetricSummary,
    aggregate_morphometry_propagation,
    evaluate_case_morphometry_propagation,
)
from .reporting import (
    REPORT_PACKAGE_VERSION,
    BenchmarkScientificReport,
    ReproducibilityManifest,
    build_benchmark_report,
    write_benchmark_report_files,
)
from .statistics import (
    MIN_BOOTSTRAP_SAMPLES_FOR_CI,
    BootstrapCIResult,
    CaseDistributionSummary,
    ConfigurationSensitivityEntry,
    PairedMethodComparisonResult,
    bootstrap_paired_ci,
    compute_paired_metric_comparison,
    summarize_case_distribution,
)

__all__ = [
    "BENCHMARK_SCHEMA_VERSION",
    "MIN_BOOTSTRAP_SAMPLES_FOR_CI",
    "PRIMARY_BENCHMARK_BONES",
    "REPORT_PACKAGE_VERSION",
    "ATEImpactCaseResult",
    "ATEReferencePlanningSpec",
    "BenchmarkCaseRecord",
    "BenchmarkCohortType",
    "BenchmarkInputCase",
    "BenchmarkRunResult",
    "BenchmarkScientificReport",
    "BenchmarkValidationError",
    "BoneAggregateComparison",
    "BoneComparisonMetrics",
    "BootstrapCIResult",
    "CTVolumeMetadataContract",
    "CaseDistributionSummary",
    "CaseSegmentationComparison",
    "ConfigurationSensitivityEntry",
    "ErrorPropagationCoupling",
    "ExecutionStatus",
    "GpuArtifactVerificationResult",
    "GpuWorkflowPlan",
    "HardwareExecutionProfile",
    "MethodComparisonAggregate",
    "MetricAggregateSummary",
    "MorphometryPropagationAggregate",
    "MorphometryPropagationCaseResult",
    "PairedMethodComparisonResult",
    "PropagationMetricSummary",
    "ReferenceAnnotationSource",
    "RegisteredSegmentationMethod",
    "ReproducibilityManifest",
    "ReturnedGpuArtifactManifest",
    "SegmentationOutputReferences",
    "aggregate_method_comparisons",
    "aggregate_morphometry_propagation",
    "analyze_ate_downstream_impact",
    "bootstrap_paired_ci",
    "build_benchmark_report",
    "build_monai_gpu_workflow",
    "build_totalsegmentator_gpu_workflow",
    "compare_case_segmentation",
    "compute_paired_metric_comparison",
    "default_comparative_methods",
    "detect_host_hardware_profile",
    "evaluate_case_morphometry_propagation",
    "run_comparative_benchmark",
    "serialize_benchmark_obj",
    "summarize_case_distribution",
    "verify_returned_gpu_artifact",
    "write_benchmark_report_files",
]
