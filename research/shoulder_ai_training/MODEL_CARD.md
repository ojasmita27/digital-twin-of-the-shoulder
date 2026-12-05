# ShoulderTwin P4 — Model Card (`ShoulderTwin-P4-monai_segresnet`)

- **Status**: **Architecture & Pipeline Implemented; No Trained Checkpoint Present (`KAGGLE_EXECUTION_PENDING`)**
- **Intended Use**: Preclinical orthopaedic biomechanics and segmentation benchmark research within ShoulderTwin (`research/`).
- **Prohibited Uses**: Clinical diagnosis, surgical navigation, patient-specific implant sizing/selection, preoperative decision support, or automated clinical reporting.
- **Target Anatomy**: Proximal humerus and scapula (`clavicle` optional where eligible labels exist). Does **not** segment glenohumeral cartilage.
- **Coordinate Standard**: Canonical `DICOM_LPS` millimetres (`[z, y, x]`), fail-closed checkpoint SHA-256 verification.
- **Known Limitations**:
  - Local environment lacks GPU, PyTorch, MONAI, and downloaded CT datasets.
  - Primary public dataset MedShoulder (`JSES Int. 2026`) resolved as `ACCESS_UNAVAILABLE`; eligible fallback `TotalSegmentator v2.0.1` (`CC BY 4.0`) contains routine clinical scans rather than specifically curated arthritic reverse-shoulder-arthroplasty pre-op CT cohorts and uses model-assisted refined labels.
