# ShoulderTwin P4 — Training Protocol

## 1. Framework Selection
- **Primary**: **MONAI 3D `SegResNet`** (with `UNet` alternative) via `train_monai.py` + `training_loop.py`.
  - *Rationale*: Bounded memory footprint (`init_filters=32`, `(96,96,96)` 3D patches, AMP fp16) suitable for Kaggle 16 GB T4/P100 GPUs and resumable epoch checkpoints within Kaggle session time limits, plus direct compatibility with P2's `MonaiSegmentationAdapter`.
- **Secondary**: **`nnU-Net v2`** (`Dataset801_ShoulderCT` exported cleanly via `export_nnunet_dataset_v2` and runnable via `train_nnunet.py`).

## 2. Coordinate & Physical Normalization
- Target space: `DICOM_LPS` (+X Left, +Y Posterior, +Z Superior), millimetres, array axes `[z, y, x]`.
- NIfTI RAS inputs undergo explicit `diag(-1, -1, 1, 1) @ affine_ras` transform; MONAI transforms enforce `Orientationd(axcodes="LPS")` and `Spacingd(pixdim=(1.5, 1.5, 1.5))`.
- CT intensities clipped to `[-200, 1500] HU` and normalized to `[0, 1]` before foreground-balanced patch cropping (`pos:neg = 2:1`).

## 3. Anatomically Safe Augmentations
- **Forbidden**: Random left/right axis flips (`allow_lr_flip=False`) so scapular/humeral laterality conventions are never broken.
- **Permitted**: Mild 3D affine rotation (`±10°–12°`), scaling (`0.90–1.10`), mild HU shift/scale jitter, and low-amplitude Gaussian noise.

## 4. Cohort & Scratch-Training Safeguards
- Separate semantic classes: `0=background`, `1=scapula`, `2=humerus` (and `3=clavicle` enabled only when >= 5 labelled clavicle training scans exist).
- Training from random initialization on `< 20` training patients is blocked unless a verified pretrained checkpoint or explicit `allow_scratch_justification` is recorded.
- Validation and early stopping inspect strictly `SplitName.VAL`; `SplitName.TEST` is blocked by `guard_split_access`.
