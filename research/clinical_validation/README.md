# ShoulderTwin P1.5 — CT Annotation & Morphometry Validation Engine

**Research-only package (`non-diagnostic`).** Pure Python 3.11 standard-library implementation engineered for low-memory Windows/Linux environments (including 6 GB RAM laptops) without touching production FastAPI routers, clinical databases, or React frontend components.

---

## 1. Purpose & Strict Clinical Scope

This package provides the research infrastructure required to prepare CT validation cohorts and compare ShoulderTwin's algorithmic morphometry (`research.clinical_morphometry`) against expert 3D CT annotations:

- **Versioned Annotation Schema (`annotation_schema.py`)**: Scapular landmarks, humeral articular ROIs & neck/shaft exclusion markers, glenoid articular face & native joint-line / erosion references, image spacing/orientation metadata, and expert Walch records.
- **Automated Quality Control (`quality_control.py`)**: 10 structural, unit, frame, and geometric plausibility checks returning `PASS`, `WARNING`, `FAIL`, or `NOT_ASSESSED`.
- **Morphometry Adapter (`morphometry_adapter.py`)**: Bridges `CaseAnnotationBundle` to `ShoulderMorphometryBridge.evaluate(...)`, checks `DICOM_LPS` / `mm` / anatomical side compatibility, and preserves `MeasurementStatus` (`COMPUTED`, `ESTIMATED_WITH_ASSUMPTIONS`, `EXPERIMENTAL`, `NOT_COMPUTABLE`).
- **Validation & Reliability Engine (`validation_engine.py`)**: Landmark Euclidean errors, circular wrapped angle statistics, 3D glenoid plane & humeral sphere agreement, subluxation agreement, Bland–Altman Limits of Agreement, and balanced two-way `ICC(2,1)` / `ICC(3,1)`.
- **Metadata-Only Cohort Manifest (`dataset_manifest.py`)**: Cohort completeness, missing-data rates, inclusion/exclusion tracking, and safe relative imaging references without loading DICOM pixel arrays or storing PHI.
- **Validation Reports & Analytical Synthetic Benchmark (`report_generator.py`, `synthetic_benchmark.py`)**: Deterministic JSON and Markdown reporting with mandatory `SYNTHETIC BENCHMARK ONLY` banners whenever synthetic cases are present.

> **Important:** Synthetic benchmark pass rates verify mathematical and software behavior under controlled analytical assumptions. They **do not** constitute clinical validation or regulatory evidence on real patient CT cohorts.

---

## 2. Coordinate, Unit, & Landmark Protocol

- **Canonical Coordinate Frame:** `DICOM_LPS` (`+X` Left, `+Y` Posterior, `+Z` Superior). `RAS` inputs are converted explicitly via exact $SO(3)$ rotation `diag(-1, -1, 1)` rather than ad-hoc coordinate heuristics.
- **Canonical Length Unit:** verified physical millimetres (`mm`). Fail-closed policy rejects unverified units (`unit_verified=False`) on quantitative records unless `allow_unverified_unit=True` is passed explicitly for constructing QC-failure test fixtures.
- **Scapular Frame Landmarks (`REQUIRED_SCAPULAR_FRAME_LANDMARKS`):**
  - `glenoid_center`
  - `glenoid_superior`
  - `glenoid_inferior`
  - `trigonum_scapulae` *(explicitly required — scapular spine extrema are **never** silently substituted)*
- **Optional Scapular / Humeral / Erosion Entities:**
  - `glenoid_anterior`, `glenoid_posterior` (Friedman rim version)
  - `supraspinatus_fossa_medial`, `supraspinatus_fossa_lateral` (Maurer beta surrogate — remains `EXPERIMENTAL`)
  - `humeral_head_center`, `humeral_articular_surface_roi`, `humeral_anatomical_neck_boundary`, `humeral_excluded_shaft_region`, `humeral_excluded_tuberosity_region`
  - `glenoid_articular_face_roi`, `glenoid_native_joint_line_ref`, `glenoid_paleoglenoid_region`, `glenoid_neoglenoid_region`, `WalchExpertRecord`

---

## 3. Quality Control Thresholds (Uncalibrated Research Assumptions)

`QCConfig` exposes explicit default thresholds (not validated clinical acceptance bounds):

- `max_slice_thickness_mm = 3.0`
- `max_voxel_anisotropy_ratio = 4.0`
- `min_glenoid_roi_points = 10` (hard failure `< 3`)
- `min_humeral_roi_points = 15` (hard failure `< 6`)
- `min_glenoid_si_span_mm = 5.0`
- `min_glenoid_ap_span_mm = 2.0`
- `min_sin_scapular_angle = sin(5 deg)`

---

## 4. Statistical & Mathematical Conventions

- **Circular Angles:** Signed difference wraps onto $(-P/2, P/2]$ via `circular_signed_difference_deg`, avoiding $\pm 180^\circ$ discontinuity artifacts, alongside vector circular mean bias.
- **Bland–Altman LoA:** Paired difference bias $\bar{d}$ and $\bar{d} \pm 1.96 \cdot s_d$ (sample SD, $n - 1$). Refuses computation when complete paired observations $n < 5$.
- **Balanced Two-Way Random/Mixed Single-Measure ICC (Shrout & Fleiss, 1979):**
  - $\text{ICC}(3,1) = \frac{\text{MS}_R - \text{MS}_E}{\text{MS}_R + (k - 1)\text{MS}_E}$ (consistency)
  - $\text{ICC}(2,1) = \frac{\text{MS}_R - \text{MS}_E}{\text{MS}_R + (k - 1)\text{MS}_E + \frac{k}{n}(\text{MS}_C - \text{MS}_E)}$ (absolute agreement)
  - Refuses computation when complete subjects $n < 5$, raters $k < 2$, or between-subject variance $\text{SS}_R \approx 0$.
- **Measurement Status Integrity:** `EXPERIMENTAL` (e.g., Maurer beta surrogate, algorithmic Walch without expert confirmation) and `ESTIMATED_WITH_ASSUMPTIONS` statuses are propagated verbatim into reports and never upgraded automatically.

---

## 5. Privacy & Dataset Safety Rules

- `validate_no_phi_mapping` rejects payloads or manifests containing keys such as `patient_name`, `dob`, `date_of_birth`, `mrn`, `hospital_id`, `ssn`, `email`, `phone`, or `address`.
- `validate_deidentified_research_id` blocks whitespace, email addresses, and filesystem path separators in `research_case_id` and `annotator_code`.
- `validate_relative_reference_path` enforces safe relative paths (rejecting POSIX `/...`, Windows `C:\...`, UNC `\\...`, and `..` traversal).
- `DatasetManifest` never reads, copies, or uploads CT DICOM pixel data.

---

## 6. Running on Windows 10 / 11 (Python 3.11, 6 GB RAM)

From the repository root in PowerShell or Command Prompt (no `numpy`, `scipy`, `torch`, or heavy C-extensions required):

```powershell
py -3.11 -m unittest discover -s tests/research/clinical_validation -p "test_*.py" -v
py -3.11 -m unittest discover -s tests/research/clinical_morphometry -p "test_*.py" -v
py -3.11 -m unittest discover -s tests/research/round9_ate_ablation -p "test_*.py" -v
```

To print the synthetic analytical benchmark summary locally:

```powershell
py -3.11 -c "import json; from research.clinical_validation import run_synthetic_validation_benchmark; res = run_synthetic_validation_benchmark(); print(json.dumps(res.summary_dict(), indent=2))"
```

---

## 7. Known Limitations & Path to Real Expert CT Validation

1. All accuracy metrics currently produced by `synthetic_benchmark.py` come from closed-form synthetic phantoms with controlled Gaussian noise; osteophyte deformation, severe glenoid bone loss, metal artifact, and CT partial-volume effects remain unvalidated here.
2. Preparing a real study requires IRB/ethics-approved de-identified CT cohorts annotated independently by $\ge 2$ shoulder specialists using the canonical `CaseAnnotationBundle` JSON schema (with repeat sessions on a subset for intra-rater reliability).
3. `EXPERIMENTAL` outputs (such as `maurer_beta_deg` and automated `walch` staging) require dedicated validation against standardized AP radiographs and expert consensus before clinical research reporting.
