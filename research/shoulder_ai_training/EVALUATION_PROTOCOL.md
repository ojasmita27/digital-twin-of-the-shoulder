# ShoulderTwin P4 — Evaluation Protocol

## 1. Strict Cohort Stratification
Evaluation cohorts are **never** pooled into a single aggregate score:
1. `INDEPENDENT_EXPERT_CT` — De-identified clinical CT with independent multi-reader manual annotations.
2. `MODEL_ASSISTED_REFERENCE` — TotalSegmentator CC BY 4.0 scans whose reference labels were created by active-learning nnU-Net + radiologist refinement.
3. `SYNTHETIC_PHANTOM` — Analytical synthetic phantoms for pipeline verification only.

## 2. Metrics & Paired Baselines
Reuses P3 (`research/segmentation_benchmark/`) per bone (`scapula`, `humerus` separately):
- Volumetric overlap: **Dice**, **IoU**, **Sensitivity**, **Specificity**
- Physical surface geometry (mm): **HD95**, **ASSD**, **Hausdorff distance**, **Volume difference (`mm³`, `%`)**
- Structural integrity: **Cross-bone leakage voxels**, **Watertight 2-manifold mesh rate**, **Empty prediction counts**, **Execution failure/exclusion rates**

Methods compared case-for-case on identical held-out `SplitName.TEST` patients:
1. Classical HU + Connected Components (`ClassicalThresholdSegmentationAdapter`)
2. Existing TotalSegmentator baseline (`TotalSegmentatorAdapter`, when GPU deps available)
3. Newly trained P4 MONAI model (`ShoulderAIInferenceAdapter`)

## 3. Uncertainty, Failure Analysis & Downstream Morphometry
- `failure_analysis.py` categorizes `missing_anatomy`, `cross_bone_leakage`, `disconnected_fragments`, `cropped_anatomy`, `orientation_error`, and `severe_surface_defect`, exporting non-overwriting slice-overlay JSON + LPS STL meshes.
- Raw softmax probabilities are explicitly marked **uncalibrated** (`calibrated=False`).
- Downstream `clinical_morphometry` and `round9_ate_ablation` impact analyses run only where independent reference landmarks/ROIs and explicit `ATEReferencePlanningSpec` are supplied (`NOT_COMPUTABLE` otherwise).
