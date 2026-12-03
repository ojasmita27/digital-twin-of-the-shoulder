# ShoulderTwin P3 — Segmentation Benchmark & Downstream Validation Framework

**Isolated research-only package (`non-diagnostic`).** Pure Python 3.11 stdlib orchestrating comparative segmentation benchmarking, Scapula/Humerus accuracy metrics, downstream `clinical_morphometry` propagation, research-only `round9_ate_ablation` impact analysis, paired bootstrap statistics, external GPU workflow manifests, and JSON/Markdown reporting.

---

## 1. Module Map

- `benchmark_schema.py`: Versioned PHI-free data contracts (`BenchmarkCaseRecord`, `CTVolumeMetadataContract`, `BenchmarkCohortType`, `ExecutionStatus`) enforcing `DICOM_LPS` millimetres and fail-closed `unit_verified=True`.
- `benchmark_runner.py`: Comparative runner for `ClassicalThresholdSegmentationAdapter`, `TotalSegmentatorAdapter`, and `MonaiSegmentationAdapter` with honest status tracking (`EXECUTED`, `UNAVAILABLE_DEPENDENCY`, `SKIPPED_SAFETY_GATE`, `FAILED`).
- `comparison.py`: Separate Scapula & Humerus evaluation (Dice, IoU, Sensitivity, Specificity, HD95, ASSD, Volume Diff, Watertight Surface Area Diff, Cross-bone Leakage, Empty-Mask & Failure Rates).
- `morphometry_propagation.py`: Connects predicted meshes/ROIs into `research.clinical_morphometry.ShoulderMorphometryBridge` and compares against independent `ExpertReferenceGeometry` (glenoid center, plane normal, version/inclination, humeral center/radius, subluxation, plus `NOT_COMPUTABLE` tracking and seg-to-morphometry error correlation).
- `ate_impact.py`: Research-only adapter quantifying anatomical input perturbations and optional Round 9/10 A/T/E robust-feasibility impacts (reports `NOT_COMPUTABLE` when planning hardware/vault inputs are omitted).
- `statistics.py`: Strictly paired per-case diffs, reproducible seeded percentile bootstrap CIs (withheld below minimum cohort size `n < 5`), sign test, distributions, and config sensitivity.
- `gpu_workflow.py`: License-checked GPU execution guide (`TotalSegmentator` `total` task CC BY 4.0 vs gated non-commercial subtasks, `MONAI` sliding window) + local post-transfer SHA-256 artifact verifier.
- `reporting.py`: Deterministic JSON and Markdown report generator distinguishing `SYNTHETIC_PHANTOM` from `EXPERT_REFERENCE`.

---

## 2. Running Locally (Windows 6 GB RAM, CPU-Only)

```powershell
py -3.11 -m unittest discover -s tests/research/segmentation_benchmark -p "test_*.py" -v
```

No `torch`, `monai`, `TotalSegmentator`, or `numpy` installation is required on the local CPU workstation. Missing deep-learning backends fail gracefully with `UNAVAILABLE_DEPENDENCY` rather than mocking outputs.
