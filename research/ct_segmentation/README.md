# ShoulderTwin P2 — AI-Assisted CT Segmentation Research Pipeline

**Isolated research-only package (`non-diagnostic`).** Designed around Python 3.11 stdlib so preprocessing, classical baseline segmentation, post-processing, watertight LPS mesh extraction, physical-spacing evaluation, and morphometry handoffs run cleanly on low-memory laptops (e.g., Windows, 6 GB RAM) without requiring heavy deep-learning packages in the main environment.

---

## 1. Architecture & Coordinate Conventions

- **Canonical Frame & Units:** `DICOM_LPS` (`+X` Left, `+Y` Posterior, `+Z` Superior) in verified physical millimetres (`mm`).
- **Voxel Axis Order:** `(slice_z, row_y, column_x)` aligned with `backend/app/services/dicom_service.py`:
  $$p_{\text{LPS}}(z, y, x) = p_0 + \mathbf{n} (z \cdot \Delta z) + \mathbf{r} (y \cdot \Delta y) + \mathbf{c} (x \cdot \Delta x)$$
- **Memory Discipline:** CT Hounsfield Units are stored in `CompactInt16Volume` (`array('h')`, 2 bytes/voxel) and masks in `CompactMask3D` (`bytearray`, 1 byte/voxel). Preprocessing uses z-chunk iteration rather than whole-volume `float64` duplication.
- **Cartilage & Structure Policy:** Bone masks (`RepresentationKind.BINARY_BONE_MASK`) are strictly distinguished from geometric articular subregions (`glenoid_region`, `humeral_head` -> `RepresentationKind.GEOMETRIC_SUBREGION_MASK`). Standard CT does **not** resolve hyaline cartilage, and no cartilage segmentation is claimed.

---

## 2. Supported Segmentation Adapters & Licenses

| Adapter | Dependencies | License / Terms | Auto-Download | Status |
|---|---|---|---|---|
| `ClassicalThresholdSegmentationAdapter` | None (pure Python 3.11 stdlib) | ShoulderTwin Research | None | Implemented & tested locally |
| `TotalSegmentatorAdapter` | Optional `TotalSegmentator`, `nibabel`, `torch`, `numpy` | Code: **Apache-2.0**. `total` task weights (`scapula_*`, `humerus_*`, `clavicula_*`): **CC BY 4.0**. Specialized subtasks (`appendicular_bones`, `thigh_shoulder_muscles`, `tissue_types`): **Non-Commercial Research Only** unless separate commercial license obtained | Blocked by default (`allow_weight_download=False`) | Optional gated adapter (requires GPU research env) |
| `MonaiSegmentationAdapter` | Optional `monai`, `torch`, `numpy` | Framework: **Apache-2.0** (weights depend on trained checkpoint) | Blocked; verifies checkpoint SHA-256 | Optional sliding-window scaffold |

---

## 3. Dual Hardware Execution Profiles

### Profile A: `LOCAL` (Windows 10/11, 6 GB RAM, CPU-only)
Runs without `torch`, `monai`, `TotalSegmentator`, or `numpy`:
```powershell
py -3.11 -m unittest discover -s tests/research/ct_segmentation -p "test_*.py" -v
```
Supports synthetic phantoms, DICOM/slice validation, ROI cropping, `ClassicalThresholdSegmentationAdapter`, connected-component separation, watertight STL/PLY export (refusing overwrites), physical-spacing Dice/HD95/ASSD evaluation, and `research.clinical_morphometry` / `research.clinical_validation` handoff.

### Profile B: `GPU_RESEARCH` (External Colab / Kaggle / Workstation GPU)
ShoulderTwin does **not** depend on Colab or Kaggle, and **never** uploads PHI. For optional pretrained 3D deep-learning experiments on **de-identified** research NIfTI scans in an isolated Colab/Kaggle GPU session:
```bash
pip install TotalSegmentator
# Set local weights cache path explicitly and restrict to shoulder bones on 'total' task (CC BY 4.0):
TotalSegmentator -i deidentified_shoulder.nii.gz -o seg_out --task total --roi_subset scapula_left scapula_right humerus_left humerus_right clavicula_left clavicula_right
```
Export resulting masks and `SegmentationPipelineResult.to_json()` artifacts locally for offline quantitative comparison via `evaluation.py` and `research/clinical_validation/`.

---

## 4. Limitations & Clinical Safety Notice

1. **No Clinical Validation Yet:** Synthetic phantom evaluations verify coordinate math, HU scaling, surface distances, and topology—**not** real patient CT segmentation accuracy.
2. **Pretrained AI Inference Not Run Locally:** `TotalSegmentator` and `MONAI` require external GPU/PyTorch environments and were not executed in the minimal local environment.
3. **Cartilage & Severe Pathology:** Classical thresholding cannot reliably separate fused arthritic bone without manual review and does not segment non-calcified cartilage.
