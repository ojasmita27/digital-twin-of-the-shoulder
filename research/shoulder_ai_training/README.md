# ShoulderTwin P4 — `research/shoulder_ai_training`

Isolated research module implementing public CT dataset auditing, strict volumetric QC ingestion, leakage-safe patient splitting, Kaggle-ready MONAI 3D / nnU-Net v2 training pipelines, failure analysis, and P2/P3 benchmark integration.

## Key Principles & Honest Status
- **Production Isolation**: Zero imports in `backend/` or `src/`, zero changes to `data/shoulder_twin.db`.
- **Execution Status**: `KAGGLE_EXECUTION_PENDING` — local sandbox is CPU-only Python 3.11 stdlib without `torch`, `monai`, `nnunetv2`, `nibabel`, GPU, or downloaded CT archives. No weights or clinical metrics were fabricated.
- **Clinical Disclaimer**: Research-only engineering; NOT clinically validated and NOT approved for surgical or diagnostic decision-making.

## Package Structure
- `dataset_registry.py`, `dataset_eligibility.py`, `dataset_adapters.py`, `dataset_manifest.py` — Dataset audit, RAS↔LPS affine checks, semantic label mapping, QC exclusion logging, SHA-256 manifests.
- `data_splitting.py` — Stratified patient-level 70/15/15 split & K-fold CV with leakage + test-misuse guards.
- `training_config.py`, `dataset_conversion.py`, `augmentation.py`, `checkpoint_manager.py`, `training_metrics.py`, `training_loop.py`, `train_monai.py`, `train_nnunet.py` — Configurable 3D training pipelines.
- `inference_adapter.py`, `failure_analysis.py`, `evaluation_pipeline.py` — P2/P3 integration, failure taxonomy, watertight mesh audit, and cohort-separated benchmarking.
