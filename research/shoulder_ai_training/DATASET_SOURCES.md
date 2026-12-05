# ShoulderTwin P4 — Audited Dataset Sources & Eligibility Record

Verification Date: `2026-12-05`
Coordinate Standard: `DICOM_LPS` (+X Left, +Y Posterior, +Z Superior), millimetres, array axes `[z, y, x]`

## Summary Table

| Dataset Key | Format | Subjects Reported | Obtained Locally | Annotation Provenance | License | Eligibility Status | Local Readiness |
|---|---|---:|---:|---|---|---|---|
| `medshoulder` | Unverified (`JSES Int. 2026`) | 180 | 0 | `INDEPENDENT_EXPERT_MANUAL` | Unverified (no public download resolved) | `ACCESS_UNAVAILABLE` | Blocked — no direct repository archive URL |
| `totalsegmentator_v2` | NIfTI (`.nii.gz`) | 1,228 | 0 | `MODEL_ASSISTED_REFINED_REFERENCE` | `CC BY 4.0` | `VERIFIED_ELIGIBLE` | Eligible upstream (`10.5281/zenodo.10047292`); pending Kaggle GPU download |
| `totalsegmentator_v3` | NIfTI (`.nii.gz`) | 1,939 | 0 | `MODEL_ASSISTED_REFINED_REFERENCE` | `CC BY 4.0` | `VERIFIED_ELIGIBLE` | Eligible upstream (`10.5281/zenodo.22688904`); pending Kaggle streamed download |
| `henninger_utah_shoulder_stl` | `.stl` meshes + `.csv` landmarks | Varies | 0 | `SURFACE_MESH_ONLY` | `CC BY 4.0` | `LABELS_INSUFFICIENT` | Not eligible as 3D CT segmentation cohort (surface meshes only) |

---

## Detailed Source Evidence

### A. MedShoulder (First-Choice Requested Source)
- **Paper**: Cremese R, Théo AV, Costantini I, Masson JB, Gauci MO. *"MedShoulder: A Large-Scale Expert-Labeled Publicly Available Dataset for Automated Arthritic Shoulder CT-scan Segmentation Using Active Learning and Neural Networks"*, *JSES International* (2026).
- **Live Checks Performed (`2026-12-05`)**:
  - `https://zenodo.org/api/records?q=MedShoulder` returned `0` hits.
  - Web queries across Zenodo, GitHub, Hugging Face, OSF, and Figshare found the *JSES International* paper record, with no openly indexed direct archive link outside publisher article data-availability / author correspondence.
- **Decision**: **`ACCESS_UNAVAILABLE`**.
- **Rule**: MedShoulder labels are **never** fabricated or proxied. If the authors' repository URL/archive and license are obtained separately, ingest via `GeneralMultiClassNiftiAdapter` under a custom `DatasetSourceRecord`.

### B. TotalSegmentator CT Dataset (Permitted Eligible Fallback Cohort)
- **v2.0.1**:
  - **URL / DOI**: `https://zenodo.org/records/10047292` (`10.5281/zenodo.10047292`), published `2023-10-27`.
  - **Verified Archive**: `Totalsegmentator_dataset_v201.zip`, `23,581,218,285` bytes (`~21.96 GiB`), `md5:fe250e5718e0a3b5df4c4ea9d58a62fe`.
  - **License**: `CC BY 4.0` (verified via Zenodo API). Attribution required to Wasserthal et al. (*Radiology: Artificial Intelligence*, 2023).
- **v3.0.0**:
  - **URL / DOI**: `https://zenodo.org/records/22688904` (`10.5281/zenodo.22688904`, concept DOI `10.5281/zenodo.6802613`), published `2026-09-10`.
  - **Verified Archive**: `Totalsegmentator_dataset_v300.zip`, `37,415,622,057` bytes (`~34.85 GiB`), `md5:0728beea76475e92cdb3160e228265d1`.
  - **License**: `CC BY 4.0`.
- **Shoulder Classes**: `scapula_left`, `scapula_right`, `humerus_left`, `humerus_right`, `clavicula_left`, `clavicula_right`.
- **Provenance Warning (CRITICAL)**: TotalSegmentator annotations were generated with iterative nnU-Net active-learning seeding and human radiologist correction/QA. They are tagged `MODEL_ASSISTED_REFINED_REFERENCE` — **not** `INDEPENDENT_EXPERT_MANUAL` — and must be reported in a separate cohort stratum from independent arthritic shoulder clinical CT cohorts.
- **Coordinate System**: NIfTI files store RAS affines; `dataset_adapters.py` explicitly applies `diag(-1, -1, 1, 1)` to preserve `DICOM_LPS` millimetres.
- **Local Status**: **`VERIFIED_ELIGIBLE`** upstream, **`n_subjects_obtained = 0`** locally (archive kept out of Git/sandbox; Kaggle notebook downloads and verifies MD5 directly on GPU session).

### C. Henninger Lab 3D Shoulder Models (Surface Collection Only)
- **URL / DOI**: `https://zenodo.org/records/19077748` (`10.5281/zenodo.19077748`, `v1.11`), published `2026-03-17`, `CC BY 4.0`.
- **Verified Files**: `database_v1.11.zip` (`1,057,429,297` bytes, `md5:fd87208ea7484b27b6ce0ebfba6711fb`) + `README_v1.11.pdf`.
- **Decision**: **`LABELS_INSUFFICIENT` / `NOT_ELIGIBLE`** as a 3D volumetric CT segmentation cohort (`.stl` surface meshes + `.csv` landmarks only, no paired volumetric CT + voxel labels). May only be referenced for dry-bone morphometric shape ranges, never as training CT data.

### D. Existing App Storage (`data/imaging/`)
- Contains local test/application cases (`SHL-2026-*`) belonging to the host ShoulderTwin app database.
- Excluded from external Kaggle upload and research training to uphold patient-data isolation and Rule 8.
