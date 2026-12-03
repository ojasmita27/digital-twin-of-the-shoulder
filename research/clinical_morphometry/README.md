# ShoulderTwin — Research Clinical Morphometry & Geometry Bridge (`research.clinical_morphometry`)

> **Research-only software (non-diagnostic).** Implements deterministic, purely geometric morphometry and coordinate bridging in pure Python 3.11 stdlib, reusing verified primitives from `research.round9_ate_ablation` and optionally `backend.app.services.mesh_quality.parse_mesh`. It is isolated from FastAPI production routers, database schemas, and the React frontend, and does not claim clinical validity.

---

## 1. Data Contract, Coordinate Systems & Tolerance Policy

- **Canonical Patient Coordinate System**: `DICOM_LPS` (`+X = Left`, `+Y = Posterior`, `+Z = Superior`), in physical millimetres (`mm`).
- **RAS Input Support**: Inputs labeled `RAS` (`+X = Right`, `+Y = Anterior`, `+Z = Superior`) convert explicitly to `DICOM_LPS` via the proper right-handed similarity rotation $C = \operatorname{diag}(-1, -1, +1) \in SO(3)$ ($\det C = +1$): point $(x, y, z)_{\text{RAS}} \mapsto (-x, -y, z)_{\text{LPS}}$ and rigid pose $T_{\text{LPS}} = C\,T_{\text{RAS}}\,C^T$.
- **Fail-Closed Units**: Only `mm` (`1.0`), `cm` (`10.0`), `in` (`25.4`), and `m` (`1000.0`) with strict boolean `unit_verified=True` are accepted. `unit_verified=False`, non-boolean `unitVerified`, or `coordinate_unit='unknown'` raises `MorphometryValidationError`.
- **Reused Scapular Frame (`ScapularFrame`)**: Built via `research.round9_ate_ablation.ScapularFrame.from_landmarks` from verified `side`, `glenoid_center_mm`, `glenoid_superior_mm`, `glenoid_inferior_mm`, and `trigonum_scapulae_mm`:
  - Origin: `glenoid_center_mm`
  - $+X_{\text{scap}}$: lateral Friedman axis (`Trigonum Scapulae -> Glenoid Center`)
  - $+Z_{\text{scap}}$: Gram-Schmidt orthogonalized `Glenoid Inferior -> Glenoid Superior`
  - $+Y_{\text{scap}} = +Z_{\text{scap}} \times +X_{\text{scap}}$ (Anterior on right arm `anterior_sign=+1`, Posterior on left arm `anterior_sign=-1`)
  - **No Landmark Substitution**: Automated `dicom_service.detect_shoulder_landmarks` outputs `"Scapular spine"` (most posterior point) and lacks `trigonum_scapulae_mm`, `glenoid_anterior_mm`, `glenoid_posterior_mm`, and supraspinatus fossa floor landmarks. This package never substitutes `"Scapular spine"` for Trigonum Scapulae.

---

## 2. Measurement Status Taxonomy

Every implemented measurement reports one of four explicit status categories:

- `COMPUTED`: Analytically/geometrically derived from verified inputs meeting numerical conditioning checks and established 3D geometric definitions without heuristic cropping or sampling-density assumptions.
- `ESTIMATED_WITH_ASSUMPTIONS`: Deterministic geometric computation that relies on documented simplifying or anatomical projection assumptions (e.g., uniform point-cloud density without triangle areas, heuristic articular ROI cropping, discrete rim-only landmarks, or 3D `ScapularFrame` axial projection instead of reformatted 2D CT slices).
- `EXPERIMENTAL`: Mathematical/anatomical surrogate whose definition or required landmarks (`supraspinatus_fossa_*`) lack a validated ShoulderTwin annotation protocol and still require independent anatomical and clinical validation.
- `NOT_COMPUTABLE`: Missing required landmarks/surfaces, rank-deficient/degenerate clouds, unoriented normals, failed conditioning gates, or clinical staging lacking CT morphological criteria.

### Status Classification by Measurement

| Measurement | Default / Typical Status | Condition for `COMPUTED` | Primary Conditions for `ESTIMATED_WITH_ASSUMPTIONS` / `EXPERIMENTAL` / `NOT_COMPUTABLE` | Suitable For Synthetic Research Only? |
| :--- | :--- | :--- | :--- | :--- |
| **Glenoid Plane (`glenoid.plane`)** | `COMPUTED` (mesh) / `ESTIMATED_WITH_ASSUMPTIONS` (point cloud / rim) | Triangle mesh (`faces` provided) + verified `ScapularFrame` + `quality in {GOOD, FAIR}` | Uniform point cloud (no faces), discrete rim landmarks only (`>=3`, excluding recessed center), `outward_reference_point` only, or `POOR` quality -> `ESTIMATED_WITH_ASSUMPTIONS`; `<3` pts / collinear / isotropic / no sign ref -> `NOT_COMPUTABLE` | Geometric primitive verified; requires glenoid face ROI segmentation on real CT |
| **3D Plane Version & Inclination** | Matches `glenoid.plane.status` + `ScapularFrame` | Area-weighted mesh plane + verified `ScapularFrame` + valid normal | Inherits `glenoid.plane` assumptions; `NOT_COMPUTABLE` if `ScapularFrame` missing or plane invalid | Relative to `ScapularFrame`; requires clinical protocol for landmarked CT |
| **Friedman Axial Version (`friedman_version_deg`)** | `ESTIMATED_WITH_ASSUMPTIONS` | N/A (projects 3D rim landmarks onto glenoid-derived `ScapularFrame` axial plane) | Explicit assumption: 3D `ScapularFrame` axial projection orthogonal to glenoid S-I axis instead of clinician-reformatted 2D CT slice (`ESTIMATED_WITH_ASSUMPTIONS`); missing rim/Trigonum or inverted A/P -> `NOT_COMPUTABLE` | Needs mid-glenoid A/P rim & Trigonum annotation protocol on real CT |
| **Maurer Beta Angle (`maurer_beta_deg`)** | `EXPERIMENTAL` | N/A | Marked `EXPERIMENTAL`: 3D glenoid-frame coronal projection proxy using unvalidated supraspinatus fossa landmarks; out-of-plane $> 60^\circ$ / inverted M-L / missing fossa -> `NOT_COMPUTABLE` | **Yes — synthetic / exploratory surrogate only** |
| **Humeral Head Sphere Fit (`humeral_head`)** | `COMPUTED` (dense preisolated) / `ESTIMATED_WITH_ASSUMPTIONS` (ROI / sparse) | Pre-isolated dense articular surface (`n >= 15`) passing conditioning & anatomical bounds | Heuristic ROI crop (`extract_humeral_articular_roi`) or `n < 15` -> `ESTIMATED_WITH_ASSUMPTIONS`; whole-humerus shaft, flat sheet (`R > 5 * bbox`), coplanar/collinear, out-of-bounds radius, or high residual -> `NOT_COMPUTABLE` | Geometric recovery verified; heuristic ROI unvalidated on pathological cartilage loss |
| **Humeral Head Subluxation (`humeral_subluxation`)** | `ESTIMATED_WITH_ASSUMPTIONS` | N/A | Computes 3D scapulohumeral Friedman-line posterior percentage along `ScapularFrame` anterior axis (`50*(1 - d_ant/R)`) rather than a 2D mid-glenoid CT slice or glenoid-plane perpendicular; missing frame or sphere fit -> `NOT_COMPUTABLE` | **Scapular-axis surrogate; do not conflate with glenohumeral perpendicular subluxation** |
| **Implant Frame Bridge (`implant_bridge`)** | `COMPUTED` (outward axis) / `ESTIMATED_WITH_ASSUMPTIONS` (inward axis) | Validated pose + `ScapularFrame` + explicit outward `implant_axis_local` (`c_lat > 1e-6`) | `axis_direction_sense='inward'` negates peg axis (`ESTIMATED_WITH_ASSUMPTIONS`); omitted axis or axis opposite declared sense -> `NOT_COMPUTABLE` | Geometric frame bridge verified for CAD/A/T/E studies |
| **Walch Classification (`walch`)** | `NOT_COMPUTABLE` | N/A (always gated) | Always `NOT_COMPUTABLE` algorithmically until calibrated paleoglenoid/neoglenoid facet segmentation and native joint-line erosion protocols exist; strictly separated from `expert_confirmed` | **Algorithmic label gated (`NOT_COMPUTABLE`)** |

---

## 3. Implemented Mathematical Definitions

### A. Glenoid Center & Best-Fit Plane (`glenoid.py`)
- **Moments**: Given point cloud $\{p_i\}_{i=1}^N$ (or active triangle faces for exact area-weighted first/second moments and continuous area-averaged quadratic/L1/bias residuals), compute centroid $\bar{p}$ and symmetric $3\times 3$ covariance $C$ with eigenvalues $\lambda_1 \le \lambda_2 \le \lambda_3$ via deterministic Jacobi eigendecomposition.
- **Degeneracy Gates**: $N < 3$, $\sqrt{\lambda_2} < 0.5\text{ mm}$ (collinear/collapsed), or $\lambda_1/\lambda_2 > 0.65$ (non-planar isotropic blob) return `NOT_COMPUTABLE`.
- **Normal Orientation**: Eigenvector $v_1$ sign is oriented strictly via `scapular_frame.lateral_axis_lps` or explicit `outward_reference_point_lps_mm`. Without either, outward normal is `NOT_COMPUTABLE`.
- **Discrete Rim Fallback**: When surface vertices are omitted and $\ge 3$ rim landmarks (`sup`, `inf`, `ant`, `post`) are supplied, fits strictly to those rim poles without mixing recessed `glenoid_center_mm` into the plane.

### B. 3D Plane Glenoid Version & Inclination (`glenoid.py`)
- Calls `research.round9_ate_ablation.compute_glenoid_orientation(frame, outward_normal_lps)`:
  - $\text{version} = \operatorname{atan2}(n_{\text{ant}}, n_{\text{lat}})$ (`+` anteversion, `-` retroversion)
  - $\text{inclination} = \operatorname{atan2}(n_{\text{sup}}, n_{\text{lat}})$ (`+` superior, `-` inferior)

### C. Friedman Axial Version (`glenoid.py`)
- Project rim chord $c = p_{\text{ant}} - p_{\text{post}}$ onto `ScapularFrame` axial plane $(X_{\text{scap}}, e_{\text{ant}})$ to obtain $(c_{\text{lat}}, c_{\text{ant}})$ with $c_{\text{ant}} > 0$ and span $\ge \text{min\_ap\_span\_mm}$:
  $$\text{version}_{\text{Friedman}} = \operatorname{atan2}(-c_{\text{lat}}, c_{\text{ant}})$$

### D. Maurer Beta Angle Surrogate (`glenoid.py`) — `EXPERIMENTAL`
- Project medial-pointing fossa floor vector $u = \text{proj}_{XZ}(\text{medial} - \text{lateral})$ and S-I glenoid vector $v = \text{proj}_{XZ}(\text{sup} - \text{inf})$ onto `ScapularFrame` coronal plane $(X_{\text{scap}}, Z_{\text{scap}})$ after verifying medial orientation ($u_{\text{lat}} < 0$) and out-of-coronal-plane angle $\le 60^\circ$:
  $$\beta = \arccos\!\left(\operatorname{clamp}\left(\frac{u \cdot v}{\|u\|\|v\|}, -1, 1\right)\right)$$

### E. Humeral Head Sphere Fitting (`humeral_head.py`)
- Shifts coordinates relative to sample centroid, solves $4\times 4$ centered algebraic normal equations via Jacobi eigendecomposition, and refines via damped Levenberg-Marquardt nonlinear least squares minimizing $\sum (\|p_i - c\| - R)^2$.
- **Whole-Humerus & Flat-Patch Protection**: Rejects flat/under-curved patches ($R > 5 \cdot \text{max\_bbox}$), shaft-elongated clouds (`PCA elongation > 2.6` and `max_bbox > 2.5R` or `R > 2.5 * max_bbox`), radii outside `[5, 60] mm` (when enabled), or excessive radial residuals (`RMS/R > 0.12` or `max_abs/R > 0.30`).

### F. Humeral Head Subluxation (`humeral_head.py`)
- In `ScapularFrame`, $c_{\text{scap}} = T_{\text{scap}\leftarrow\text{lps}}(c_{\text{hum}})$ and $d_{\text{ant}} = \text{anterior\_sign} \cdot c_{\text{scap},y}$:
  $$\text{posterior\_subluxation\_pct} = 50.0 \times \left(1.0 - \frac{d_{\text{ant}}}{R}\right)$$
  ($50\%$ centered on Friedman axis; $>50\%$ posterior; $<50\%$ anterior). Flags $|d_{\text{ant}}| > R$ via `extreme_translation_flag=True` rather than silent clamping.

### G. Geometry Bridge & A/T/E Handoff (`geometry_bridge.py`)
- `ShoulderMorphometryBridge.to_ate_handoff(...)` validates all coordinates, directions, units, and pose coordinate frames before exporting `ScapularLandmarks`, `ScapularFrame`, `GlenoidOrientationMetrics`, `humeral_head_center_scap_mm`, and `t_scap_from_implant` (mapping implant-local mm $\to$ scapular-local mm).

---

## 4. Verification Status: Mathematical vs. Clinical Validation

- **Mathematically Verified (Pure-Python Independent Analytical Tests)**:
  - Exact analytical recovery of tilted planes, spherical caps (including shallow $30^\circ$ caps, far scanner offsets, noisy caps, and outlier rejection), area-weighted vs. skewed mesh centroids/residuals, Friedman version & subluxation trig/diameter identities, left/right mirror symmetry, rigid `SE(3)` invariance, `RAS`/`DICOM_LPS` similarity, `to_ate_handoff` exact composition, and `NOT_COMPUTABLE` / reflection / degeneracy gates.
- **NOT Clinically or Anatomically Validated**:
  - No evaluation has been performed on multi-observer patient CT cohorts, cadaveric specimens, cartilage/subchondral bone segmentation masks, or clinical Walch/Maurer intra-/inter-rater benchmarks. Do **not** use these outputs for clinical diagnosis or surgical planning without dedicated clinical validation.
