# ShoulderTwin P4 — Kaggle GPU Execution Guide

**Execution Status**: `KAGGLE_EXECUTION_PENDING` (not run in the local CPU-only sandbox).

## Pre-Flight Checklist Before Running on Kaggle

1. **Privacy & De-Identification**: Confirm **zero** private hospital DICOMs or host `data/imaging/` scans are uploaded to Kaggle.
2. **Accelerator & Storage**: Enable GPU (**T4 x2** or **P100 16 GB**) and verify `/tmp` has >= 26 GiB free space (for `Totalsegmentator_dataset_v201.zip`) and `/kaggle/working` has >= 10 GiB for the extracted shoulder subset, checkpoints, and reports.
3. **Clone & Environment**:
   ```bash
   pip install -r research/shoulder_ai_training/environment_lock.txt
   python3 research/kaggle_gpu_workflow/run_kaggle_pipeline.py --stage check
   ```

## Staged Resumable Commands

1. **Stream-download permitted CC BY 4.0 TotalSegmentator v2.0.1 (`10.5281/zenodo.10047292`) & verify MD5**:
   ```bash
   python3 research/kaggle_gpu_workflow/run_kaggle_pipeline.py --stage download --confirm-license --max-subjects 120
   ```
2. **QC Ingestion & Leakage-Free Patient Split**:
   ```bash
   python3 research/kaggle_gpu_workflow/run_kaggle_pipeline.py --stage ingest --max-subjects 120 --seed 20261205
   ```
3. **Pipeline Smoke Test (2 epochs, 64x64x64 patches)**:
   ```bash
   python3 research/kaggle_gpu_workflow/run_kaggle_pipeline.py --stage smoke --max-subjects 12
   ```
4. **Full Training (Resumable across Kaggle timeouts)**:
   ```bash
   python3 research/kaggle_gpu_workflow/run_kaggle_pipeline.py --stage train --max-subjects 120 --resume-checkpoint ./p4_kaggle_work/runs/p4_totalsegmentator_v2_segresnet_main/last_checkpoint.pt
   ```
5. **Untouched Held-Out Test Evaluation & Return Packaging**:
   ```bash
   python3 research/kaggle_gpu_workflow/run_kaggle_pipeline.py --stage evaluate --max-subjects 120
   python3 research/kaggle_gpu_workflow/run_kaggle_pipeline.py --stage package
   ```
