"""
DICOM Processing Service for Digital Twin of the Shoulder.

Provides safe DICOM parsing, geometry validation, privacy stripping,
Hounsfield unit scaling, and slice preview rendering using pydicom, numpy, and Pillow.
"""

import base64
import io
import math
import os
import struct
import uuid
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

try:
    import pydicom
    from pydicom.dataset import FileDataset
    PYDICOM_AVAILABLE = True
except ImportError:
    PYDICOM_AVAILABLE = False

try:
    import numpy as np
    from PIL import Image
    IMAGING_AVAILABLE = True
except ImportError:
    IMAGING_AVAILABLE = False


class DicomValidationError(ValueError):
    """Raised when an uploaded file is not a valid or readable DICOM."""
    pass


_VOLUME_CACHE: "OrderedDict[Tuple[str, ...], Tuple[Tuple[int, ...], Any, Dict[str, Any]]]" = OrderedDict()
_VOLUME_CACHE_LIMIT = 2


def voxel_to_patient(
    voxel: Tuple[float, float, float],
    origin_mm: List[float],
    orientation: List[float],
    spacing_mm: List[float],
) -> List[float]:
    """Map volume indices [slice,row,column] into DICOM patient LPS millimetres."""
    row = np.asarray(orientation[:3], dtype=np.float64)
    column = np.asarray(orientation[3:], dtype=np.float64)
    normal = np.cross(row, column)
    index = np.asarray(voxel, dtype=np.float64)
    point = np.asarray(origin_mm, dtype=np.float64) + (
        normal * index[0] * float(spacing_mm[0])
        + row * index[1] * float(spacing_mm[1])
        + column * index[2] * float(spacing_mm[2])
    )
    return [round(float(value), 5) for value in point]


def patient_to_voxel(
    patient_mm: List[float],
    origin_mm: List[float],
    orientation: List[float],
    spacing_mm: List[float],
) -> List[float]:
    """Map DICOM patient LPS millimetres into fractional [slice,row,column] indices."""
    row = np.asarray(orientation[:3], dtype=np.float64)
    column = np.asarray(orientation[3:], dtype=np.float64)
    normal = np.cross(row, column)
    basis = np.column_stack((normal, row, column))
    coordinates = np.linalg.solve(basis, np.asarray(patient_mm, dtype=np.float64) - np.asarray(origin_mm, dtype=np.float64))
    return [round(float(coordinates[index] / float(spacing_mm[index])), 5) for index in range(3)]


def volume_plane_geometry(analysis: Dict[str, Any]) -> Dict[str, Any]:
    dimensions = [int(value) for value in analysis["volumeDimensionsVoxels"]]
    origin = analysis.get("originMm")
    orientation = analysis.get("orientation")
    spacing = analysis.get("spacingMm")
    valid = bool(origin and orientation and spacing)
    return {
        "coordinateSystem": "DICOM patient LPS" if valid else "unavailable",
        "originMm": [float(value) for value in origin] if origin else None,
        "orientationPatient": [float(value) for value in orientation] if orientation else None,
        "spacingMm": [float(value) for value in spacing] if spacing else None,
        "dimensionsVoxels": dimensions,
        "planes": {
            "axial": {"sliceCount": dimensions[0], "rowAxis": "row", "columnAxis": "column"},
            "coronal": {"sliceCount": dimensions[1], "rowAxis": "slice", "columnAxis": "column"},
            "sagittal": {"sliceCount": dimensions[2], "rowAxis": "slice", "columnAxis": "row"},
        },
    }


def validate_dicom_preamble(file_bytes: bytes) -> bool:
    """Check standard 128-byte preamble + 4-byte 'DICM' signature."""
    if len(file_bytes) < 132:
        return False
    return file_bytes[128:132] == b"DICM"


def parse_dicom_dataset(file_bytes: bytes, filename: str = "upload.dcm") -> Any:
    """Safely parse DICOM bytes with pydicom, handling both preamble and preamble-less files."""
    if not PYDICOM_AVAILABLE:
        raise DicomValidationError(
            "pydicom is not installed on the backend server. Install pydicom to enable real DICOM parsing."
        )

    try:
        buffer = io.BytesIO(file_bytes)
        # First attempt standard parse
        try:
            ds = pydicom.dcmread(buffer, force=False)
        except Exception:
            # If standard fails, try force=True for headerless/legacy PACS DICOM files
            buffer.seek(0)
            ds = pydicom.dcmread(buffer, force=True)

        # Validate that essential attributes or pixel data exist
        if not hasattr(ds, "SOPClassUID") and not hasattr(ds, "Modality") and not hasattr(ds, "PixelData"):
            raise DicomValidationError(f"File '{filename}' does not contain recognized DICOM elements or pixel data.")

        return ds
    except Exception as exc:
        raise DicomValidationError(f"Failed to read DICOM '{filename}': {str(exc)}") from exc


def extract_safe_metadata(ds: Any, filename: str, file_size_bytes: int) -> Dict[str, Any]:
    """
    Extract clinically relevant CT acquisition and geometry parameters.
    PRIVACY GUARANTEE: Excludes PatientName, PatientID, PatientBirthDate,
    ReferringPhysicianName, and InstitutionName.
    """
    def _get_val(tag_name: str, default=None):
        val = ds.get(tag_name, default)
        if val is None:
            return default
        # Handle pydicom MultiValue or PersonName
        if hasattr(val, "original_string"):
            return str(val)
        return val

    # Helper for window center/width which may be list or single value
    def _get_scalar_float(tag_name: str, default: float) -> float:
        val = ds.get(tag_name, default)
        if val is None:
            return default
        if hasattr(val, "__iter__") and not isinstance(val, (str, bytes)):
            try:
                return float(val[0])
            except (IndexError, ValueError):
                return default
        try:
            return float(val)
        except (ValueError, TypeError):
            return default

    modality = str(_get_val("Modality", "CT")).upper()
    rows = int(_get_val("Rows", 512))
    cols = int(_get_val("Columns", 512))

    # Pixel spacing [row_spacing, col_spacing] in mm
    raw_spacing = ds.get("PixelSpacing", None)
    if raw_spacing and len(raw_spacing) >= 2:
        pixel_spacing = [float(raw_spacing[0]), float(raw_spacing[1])]
    else:
        pixel_spacing = [1.0, 1.0]

    slice_thickness = float(_get_val("SliceThickness", 1.0) or 1.0)

    # Orientation & Position vectors
    raw_pos = ds.get("ImagePositionPatient", None)
    image_pos = [float(x) for x in raw_pos] if raw_pos and len(raw_pos) >= 3 else None

    raw_orient = ds.get("ImageOrientationPatient", None)
    image_orient = [float(x) for x in raw_orient] if raw_orient and len(raw_orient) >= 6 else None

    # Slice Location
    slice_location = None
    if "SliceLocation" in ds:
        try:
            slice_location = float(ds.SliceLocation)
        except (ValueError, TypeError):
            pass
    if slice_location is None and image_pos is not None:
        slice_location = image_pos[2]

    # Rescale Slope & Intercept for Hounsfield Units
    rescale_intercept = float(_get_val("RescaleIntercept", 0.0) or 0.0)
    rescale_slope = float(_get_val("RescaleSlope", 1.0) or 1.0)

    window_center = _get_scalar_float("WindowCenter", 450.0)
    window_width = _get_scalar_float("WindowWidth", 1500.0)

    series_uid = str(_get_val("SeriesInstanceUID", ""))
    study_uid = str(_get_val("StudyInstanceUID", ""))
    sop_uid = str(_get_val("SOPInstanceUID", ""))
    instance_number = int(_get_val("InstanceNumber", 1) or 1)

    kvp = float(_get_val("KVP", 120.0) or 120.0)
    tube_current = float(_get_val("XRayTubeCurrent", 200.0) or 200.0)
    kernel = str(_get_val("ConvolutionKernel", "BONE_SHARP"))
    acquisition_date = str(_get_val("AcquisitionDate", ""))

    return {
        "filename": filename,
        "fileSizeBytes": file_size_bytes,
        "modality": modality,
        "seriesInstanceUid": series_uid,
        "studyInstanceUid": study_uid,
        "sopInstanceUid": sop_uid,
        "instanceNumber": instance_number,
        "rows": rows,
        "columns": cols,
        "pixelSpacingMm": pixel_spacing,
        "sliceThicknessMm": slice_thickness,
        "sliceLocation": slice_location,
        "imagePositionPatient": image_pos,
        "imageOrientationPatient": image_orient,
        "rescaleIntercept": rescale_intercept,
        "rescaleSlope": rescale_slope,
        "windowCenter": window_center,
        "windowWidth": window_width,
        "kvp": kvp,
        "tubeCurrentMa": tube_current,
        "reconstructionKernel": kernel,
        "acquisitionDate": acquisition_date,
        "hasPixelData": hasattr(ds, "PixelData") and len(ds.PixelData) > 0,
    }


def render_slice_preview_base64(ds: Any, target_size: int = 512) -> Optional[str]:
    """
    Render genuine DICOM pixel array to an 8-bit PNG encoded as base64 data URL.
    Applies rescale slope/intercept and calibrated windowing (Bone / Soft Tissue).
    """
    if not IMAGING_AVAILABLE:
        return None

    if not hasattr(ds, "pixel_array"):
        return None

    try:
        pixel_array = ds.pixel_array.astype(np.float32)

        # Apply Rescale Slope / Intercept -> Hounsfield Units (HU)
        slope = float(getattr(ds, "RescaleSlope", 1.0) or 1.0)
        intercept = float(getattr(ds, "RescaleIntercept", 0.0) or 0.0)
        hu = pixel_array * slope + intercept

        # Determine window center and width (default to bone window if missing)
        try:
            wc = getattr(ds, "WindowCenter", 450)
            if hasattr(wc, "__iter__"):
                wc = wc[0]
            wc = float(wc)
        except Exception:
            wc = 450.0

        try:
            ww = getattr(ds, "WindowWidth", 1500)
            if hasattr(ww, "__iter__"):
                ww = ww[0]
            ww = float(ww)
        except Exception:
            ww = 1500.0

        if ww <= 0:
            ww = 1500.0

        # Windowing calculation
        min_val = wc - (ww / 2.0)
        max_val = wc + (ww / 2.0)

        windowed = np.clip((hu - min_val) / (max_val - min_val), 0.0, 1.0) * 255.0
        uint8_slice = windowed.astype(np.uint8)

        # Invert for MONOCHROME1 where minimum pixel value represents white
        photometric = getattr(ds, "PhotometricInterpretation", "MONOCHROME2")
        if photometric == "MONOCHROME1":
            uint8_slice = 255 - uint8_slice

        img = Image.fromarray(uint8_slice)
        if img.width != target_size or img.height != target_size:
            img = img.resize((target_size, target_size), Image.Resampling.BILINEAR)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except Exception as err:
        # If rendering fails (e.g. uncompressed codec missing), return None safely
        return None


def calculate_slice_position(meta: Dict[str, Any]) -> Tuple[int, float]:
    """
    Compute physical distance along the scan normal vector according to DICOM geometry.
    Returns (priority, position_in_mm).
    Priority 0 = full vector projection, 1 = sliceLocation, 2 = instanceNumber.
    """
    orient = meta.get("imageOrientationPatient")
    pos = meta.get("imagePositionPatient")
    if orient and len(orient) == 6 and pos and len(pos) == 3:
        rx, ry, rz = orient[0], orient[1], orient[2]
        cx, cy, cz = orient[3], orient[4], orient[5]
        # Cross product: normal = row_dir x col_dir
        nx = ry * cz - rz * cy
        ny = rz * cx - rx * cz
        nz = rx * cy - ry * cx
        norm = math.sqrt(nx * nx + ny * ny + nz * nz)
        if norm > 1e-6:
            proj = (pos[0] * nx + pos[1] * ny + pos[2] * nz) / norm
            return (0, proj)

    if meta.get("sliceLocation") is not None:
        return (1, float(meta["sliceLocation"]))

    return (2, float(meta.get("instanceNumber", 0)))


def analyze_dicom_series(
    parsed_slices: List[Tuple[Dict[str, Any], Optional[str]]],
) -> Dict[str, Any]:
    """
    Validate, deduplicate, physically sort, and evaluate 3D volume continuity
    of a collection of parsed DICOM slices.

    Raises DicomValidationError if series integrity is violated (e.g. mismatched series UIDs).
    """
    if not parsed_slices:
        raise DicomValidationError("Cannot analyze empty DICOM series.")

    # 1. Series uniformity validation
    series_map: Dict[str, List[Tuple[Dict[str, Any], Optional[str]]]] = {}
    for meta, preview in parsed_slices:
        uid = meta.get("seriesInstanceUid")
        if not uid:
            raise DicomValidationError(
                f"Slice '{meta.get('filename', 'unknown')}' is missing SeriesInstanceUID; "
                "series identity is required for patient-specific reconstruction."
            )
        series_map.setdefault(uid, []).append((meta, preview))

    if len(series_map) > 1:
        keys_summary = ", ".join(list(series_map.keys())[:3])
        raise DicomValidationError(
            f"Uploaded files belong to {len(series_map)} distinct SeriesInstanceUIDs ({keys_summary}). "
            f"All slices must belong to a single contiguous CT acquisition series."
        )

    # 2. Modality consistency validation
    modalities = {meta.get("modality", "").upper() for meta, _ in parsed_slices}
    if modalities != {"CT"}:
        invalid_mods = ", ".join(sorted(modalities - {"CT"})) or "missing modality"
        raise DicomValidationError(
            f"Incompatible modality detected: {invalid_mods}. Only axial CT acquisition series are supported "
            f"for glenohumeral 3D digital twin reconstruction."
        )

    study_uids = {meta.get("studyInstanceUid") for meta, _ in parsed_slices}
    if not study_uids or None in study_uids or "" in study_uids:
        raise DicomValidationError(
            "The series is missing StudyInstanceUID on one or more slices."
        )
    if len(study_uids) > 1:
        raise DicomValidationError(
            "Uploaded files belong to multiple StudyInstanceUIDs; all slices must come from one CT study."
        )

    # 3. Deduplication by SOPInstanceUID
    seen_sops: Dict[str, Tuple[Dict[str, Any], Optional[str]]] = {}
    deduped_slices: List[Tuple[Dict[str, Any], Optional[str]]] = []
    duplicate_count = 0

    for meta, preview in parsed_slices:
        if not meta.get("hasPixelData"):
            raise DicomValidationError(
                f"Slice '{meta.get('filename', 'unknown')}' has no readable PixelData."
            )
        sop_uid = meta.get("sopInstanceUid")
        if sop_uid and sop_uid in seen_sops:
            duplicate_count += 1
            continue
        if sop_uid:
            seen_sops[sop_uid] = (meta, preview)
        deduped_slices.append((meta, preview))

    # 4. Physical sorting along scan axis
    def _sort_key(item: Tuple[Dict[str, Any], Optional[str]]) -> Tuple[int, float]:
        return calculate_slice_position(item[0])

    deduped_slices.sort(key=_sort_key)

    # Attach computed normal projection to each slice metadata
    for meta, _ in deduped_slices:
        prio, val = calculate_slice_position(meta)
        meta["physicalPositionMm"] = round(val, 3)

    primary_meta = deduped_slices[0][0]
    slice_count = len(deduped_slices)

    # A CT volume must have a consistent acquisition geometry. Missing geometry
    # is not safe to silently replace with defaults for reconstruction.
    orientations = [
        tuple(round(float(value), 5) for value in meta.get("imageOrientationPatient", []))
        for meta, _ in deduped_slices
    ]
    if any(len(orientation) != 6 for orientation in orientations):
        raise DicomValidationError(
            "The series is missing ImageOrientationPatient on one or more slices; "
            "physical orientation cannot be established."
        )
    first_orientation = np.asarray(orientations[0], dtype=np.float64) if IMAGING_AVAILABLE else orientations[0]
    if IMAGING_AVAILABLE:
        row = first_orientation[:3]
        column = first_orientation[3:]
        if not math.isclose(float(np.linalg.norm(row)), 1.0, abs_tol=1e-3) or not math.isclose(
            float(np.linalg.norm(column)), 1.0, abs_tol=1e-3
        ) or not math.isclose(float(np.dot(row, column)), 0.0, abs_tol=1e-3):
            raise DicomValidationError("The uploaded series has non-orthonormal image orientation vectors.")
    if any(
        not np.allclose(np.asarray(orientation, dtype=np.float64), first_orientation, atol=1e-4)
        if IMAGING_AVAILABLE
        else orientation != tuple(first_orientation)
        for orientation in orientations[1:]
    ):
        raise DicomValidationError("The uploaded series has inconsistent image orientation vectors.")

    spacings = [
        tuple(round(float(value), 5) for value in meta.get("pixelSpacingMm", []))
        for meta, _ in deduped_slices
    ]
    if any(len(spacing) != 2 or any(value <= 0 for value in spacing) for spacing in spacings):
        raise DicomValidationError("The series contains missing or invalid pixel spacing.")
    if any(spacing != spacings[0] for spacing in spacings[1:]):
        raise DicomValidationError("The uploaded series has inconsistent pixel spacing.")
    dimensions = {(meta.get("rows"), meta.get("columns")) for meta, _ in deduped_slices}
    if len(dimensions) != 1:
        raise DicomValidationError("The uploaded series has inconsistent image dimensions.")

    # 5. Spacing, Gaps, and Bounding Volume calculations
    spacings: List[float] = []
    gap_warnings: List[str] = []
    has_gaps = False

    if slice_count >= 2:
        for i in range(len(deduped_slices) - 1):
            curr_pos = deduped_slices[i][0]["physicalPositionMm"]
            next_pos = deduped_slices[i + 1][0]["physicalPositionMm"]
            step = abs(next_pos - curr_pos)
            spacings.append(step)

        nonzero_spacings = [s for s in spacings if s > 0.01]
        if nonzero_spacings:
            nominal_spacing = float(np.median(nonzero_spacings)) if IMAGING_AVAILABLE else (sum(nonzero_spacings) / len(nonzero_spacings))
        else:
            nominal_spacing = float(primary_meta.get("sliceThicknessMm", 1.0))

        # Check for gaps > 1.8x nominal spacing
        for i, step in enumerate(spacings):
            if nominal_spacing > 0 and step > (1.8 * nominal_spacing):
                has_gaps = True
                gap_warnings.append(
                    f"Gap of {step:.2f} mm detected between slice {i+1} and {i+2} (expected ~{nominal_spacing:.2f} mm)."
                )

        first_pos = deduped_slices[0][0]["physicalPositionMm"]
        last_pos = deduped_slices[-1][0]["physicalPositionMm"]
        z_coverage_mm = abs(last_pos - first_pos) + float(primary_meta.get("sliceThicknessMm", 1.0))
    else:
        nominal_spacing = float(primary_meta.get("sliceThicknessMm", 1.0))
        z_coverage_mm = nominal_spacing

    col_spacing = float(primary_meta.get("pixelSpacingMm", [1.0, 1.0])[1])
    row_spacing = float(primary_meta.get("pixelSpacingMm", [1.0, 1.0])[0])
    x_span_mm = round(primary_meta.get("columns", 512) * col_spacing, 2)
    y_span_mm = round(primary_meta.get("rows", 512) * row_spacing, 2)
    z_span_mm = round(z_coverage_mm, 2)

    # 6. Reconstruction feasibility
    is_volumetric = slice_count >= 30 and not has_gaps
    if slice_count == 1:
        readiness = "single_slice_preview_only"
        recon_msg = (
            f"Single 2D axial slice loaded ({primary_meta['rows']}×{primary_meta['columns']} px, "
            f"{primary_meta['sliceThicknessMm']:.1f} mm). Volumetric 3D cortical reconstruction requires "
            f"a complete contiguous CT series (typically 120–250 contiguous slices). "
            f"Current slice is rendered in the CT multi-planar view."
        )
    elif slice_count < 30:
        readiness = "partial_series_insufficient"
        recon_msg = (
            f"Incomplete series ({slice_count} slices, {z_span_mm:.1f} mm scan length). "
            f"High-fidelity glenohumeral 3D reconstruction requires a full anatomical series spanning "
            f"the acromion to the mid-humeral diaphysis (>=30 slices)."
        )
    elif has_gaps:
        readiness = "volumetric_with_gaps"
        recon_msg = (
            f"Volumetric series loaded with {slice_count} slices, but {len(gap_warnings)} spacing irregularity/gap(s) "
            f"were identified. Mesh interpolation may exhibit stair-step artifacts."
        )
    else:
        readiness = "volumetric_reconstruction_ready"
        recon_msg = (
            f"Valid volumetric CT series ({slice_count} contiguous slices, spacing {nominal_spacing:.2f} mm, "
            f"scan span {z_span_mm:.1f} mm). Ready for 3D surface mesh generation."
        )

    return {
        "sorted_slices": deduped_slices,
        "sliceCount": slice_count,
        "duplicateCount": duplicate_count,
        "sliceSpacingMm": round(nominal_spacing, 3),
        "zCoverageMm": z_span_mm,
        "volumeDimensionsMm": [x_span_mm, y_span_mm, z_span_mm],
        "hasGaps": has_gaps,
        "gapWarnings": gap_warnings,
        "orientationValidation": {
            "valid": True,
            "imageOrientationPatient": [float(value) for value in first_orientation],
            "patientCoordinateSystem": "LPS",
        },
        "spacingValidation": {
            "valid": True,
            "pixelSpacingMm": [float(value) for value in primary_meta["pixelSpacingMm"]],
            "sliceSpacingMm": round(nominal_spacing, 3),
            "sliceThicknessMm": float(primary_meta["sliceThicknessMm"]),
        },
        "isVolumetricSeries": is_volumetric,
        "reconstructionReadiness": readiness,
        "reconstructionMessage": recon_msg,
    }


def load_volume_from_files(
    file_paths: List[str],
) -> Tuple[Any, Dict[str, Any]]:
    """Load an ordered CT volume and its physical geometry from unchanged DICOM files."""
    if not PYDICOM_AVAILABLE or not IMAGING_AVAILABLE:
        raise DicomValidationError("pydicom and numpy are required for CT volume reconstruction.")
    cache_key = tuple(os.path.abspath(path) for path in file_paths)
    cache_signature = tuple(os.stat(path).st_mtime_ns for path in cache_key)
    cached = _VOLUME_CACHE.get(cache_key)
    if cached and cached[0] == cache_signature:
        _VOLUME_CACHE.move_to_end(cache_key)
        return cached[1], dict(cached[2])
    parsed: List[Tuple[Dict[str, Any], Optional[str]]] = []
    datasets: Dict[str, Any] = {}
    for path in file_paths:
        with open(path, "rb") as source:
            ds = parse_dicom_dataset(source.read(), filename=os.path.basename(path))
        meta = extract_safe_metadata(ds, os.path.basename(path), os.path.getsize(path))
        parsed.append((meta, None))
        datasets[meta["sopInstanceUid"]] = ds
    analysis = analyze_dicom_series(parsed)
    ordered = analysis["sorted_slices"]
    arrays = []
    for meta, _ in ordered:
        ds = datasets.get(meta["sopInstanceUid"])
        if ds is None or not hasattr(ds, "pixel_array"):
            raise DicomValidationError(f"Slice '{meta['filename']}' has no readable pixel data.")
        values = ds.pixel_array.astype(np.float32)
        values = values * float(meta["rescaleSlope"]) + float(meta["rescaleIntercept"])
        arrays.append(values)
    volume = np.stack(arrays, axis=0)
    analysis["originMm"] = ordered[0][0].get("imagePositionPatient")
    analysis["orientation"] = ordered[0][0].get("imageOrientationPatient")
    analysis["spacingMm"] = [
        float(analysis["sliceSpacingMm"]),
        float(ordered[0][0]["pixelSpacingMm"][0]),
        float(ordered[0][0]["pixelSpacingMm"][1]),
    ]
    analysis["volumeDimensionsVoxels"] = [int(value) for value in volume.shape]
    analysis["geometry"] = volume_plane_geometry(analysis)
    _VOLUME_CACHE[cache_key] = (cache_signature, volume, dict(analysis))
    _VOLUME_CACHE.move_to_end(cache_key)
    while len(_VOLUME_CACHE) > _VOLUME_CACHE_LIMIT:
        _VOLUME_CACHE.popitem(last=False)
    return volume, analysis


def extract_patient_space_mesh(
    volume: Any,
    analysis: Dict[str, Any],
    threshold_hu: float = 300.0,
) -> Tuple[bytes, Dict[str, Any]]:
    """Extract a binary STL from actual CT voxels in patient coordinates."""
    if not IMAGING_AVAILABLE:
        raise DicomValidationError("numpy is required for CT reconstruction.")
    try:
        from skimage.measure import marching_cubes
    except ImportError as exc:
        raise DicomValidationError(
            "scikit-image is not installed; marching-cubes reconstruction is unavailable."
        ) from exc

    mask = volume >= threshold_hu
    return extract_patient_space_mesh_from_mask(mask, analysis, threshold_hu)


def extract_patient_space_mesh_from_mask(
    mask: Any,
    analysis: Dict[str, Any],
    threshold_hu: Optional[float] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """Extract a patient-space mesh from a persisted binary segmentation mask."""
    if not IMAGING_AVAILABLE:
        raise DicomValidationError("numpy is required for CT reconstruction.")
    try:
        from skimage.measure import marching_cubes
    except ImportError as exc:
        raise DicomValidationError(
            "scikit-image is not installed; marching-cubes reconstruction is unavailable."
        ) from exc
    voxel_count = int(mask.sum())
    if voxel_count == 0:
        raise DicomValidationError(
            "Segmentation is empty"
            + (f" at threshold {threshold_hu:.1f} HU" if threshold_hu is not None else "")
            + "; adjust the segmentation or upload a bone CT series."
        )
    if voxel_count == int(mask.size):
        raise DicomValidationError("Segmentation fills the entire volume; the threshold is not suitable for reconstruction.")
    if min(mask.shape) < 2:
        raise DicomValidationError("The CT volume is too small for surface extraction.")

    spacing = analysis["spacingMm"]
    vertices, faces, normals, _ = marching_cubes(mask.astype(np.uint8), level=0.5, spacing=spacing)
    orientation = np.asarray(analysis["orientation"], dtype=np.float64)
    row_direction = orientation[:3]
    column_direction = orientation[3:]
    normal_direction = np.cross(row_direction, column_direction)
    origin = np.asarray(analysis["originMm"], dtype=np.float64)
    # marching_cubes axes are [slice, row, column].
    transform = np.column_stack((normal_direction, row_direction, column_direction))
    vertices = origin + vertices @ transform.T

    header = b"ShoulderTwin patient CT reconstruction".ljust(80, b"\0")
    output = io.BytesIO()
    output.write(header)
    output.write(struct.pack("<I", len(faces)))
    for face in faces:
        normal = normals[face].mean(axis=0)
        normal_length = float(np.linalg.norm(normal))
        if normal_length:
            normal = normal / normal_length
        output.write(struct.pack("<3f", *normal))
        for vertex_index in face:
            output.write(struct.pack("<3f", *vertices[vertex_index]))
        output.write(struct.pack("<H", 0))
    mesh_bytes = output.getvalue()
    mins = vertices.min(axis=0)
    maxs = vertices.max(axis=0)
    triangle_vectors = vertices[faces[:, 1]] - vertices[faces[:, 0]]
    triangle_vectors_b = vertices[faces[:, 2]] - vertices[faces[:, 0]]
    surface_area = float(
        0.5 * np.linalg.norm(np.cross(triangle_vectors, triangle_vectors_b), axis=1).sum()
    )
    stats = {
        "vertexCount": int(len(vertices)),
        "triangleCount": int(len(faces)),
        "faceCount": int(len(faces)),
        "voxelCount": voxel_count,
        "thresholdHu": threshold_hu,
        "surfaceAreaMm2": round(surface_area, 3),
        "boundingBox": {
            "x": round(float(maxs[0] - mins[0]), 3),
            "y": round(float(maxs[1] - mins[1]), 3),
            "z": round(float(maxs[2] - mins[2]), 3),
        },
        "physicalCoordinateSystem": "DICOM patient LPS",
    }
    return mesh_bytes, stats


def render_plane_preview_base64(
    volume: Any,
    mask: Optional[Any],
    orientation: str,
    slice_index: int,
    window_center: float,
    window_width: float,
    spacing_mm: Optional[List[float]] = None,
    target_size: int = 512,
) -> Dict[str, Optional[str]]:
    """Render a real CT plane and an aligned mask overlay from the same volume."""
    if not IMAGING_AVAILABLE:
        raise DicomValidationError("numpy and Pillow are required for CT previews.")
    if orientation == "axial":
        image = volume[slice_index, :, :]
        mask_slice = mask[slice_index, :, :] if mask is not None else None
    elif orientation == "coronal":
        image = volume[:, slice_index, :]
        mask_slice = mask[:, slice_index, :] if mask is not None else None
    elif orientation == "sagittal":
        image = volume[:, :, slice_index]
        mask_slice = mask[:, :, slice_index] if mask is not None else None
    else:
        raise DicomValidationError(f"Unsupported preview orientation '{orientation}'.")

    image = np.asarray(image, dtype=np.float32)
    if window_width <= 0:
        raise DicomValidationError("Window width must be greater than zero.")
    minimum = window_center - window_width / 2.0
    maximum = window_center + window_width / 2.0
    grayscale = (np.clip(image, minimum, maximum) - minimum) / (maximum - minimum)
    base = Image.fromarray((grayscale * 255).astype(np.uint8))
    if spacing_mm:
        if orientation == "axial":
            physical_width = image.shape[1] * spacing_mm[2]
            physical_height = image.shape[0] * spacing_mm[1]
        elif orientation == "coronal":
            physical_width = image.shape[1] * spacing_mm[2]
            physical_height = image.shape[0] * spacing_mm[0]
        else:
            physical_width = image.shape[1] * spacing_mm[1]
            physical_height = image.shape[0] * spacing_mm[0]
        scale = target_size / max(physical_width, physical_height)
        base = base.resize(
            (max(1, round(physical_width * scale)), max(1, round(physical_height * scale))),
            Image.Resampling.BILINEAR,
        )
    else:
        base.thumbnail((target_size, target_size), Image.Resampling.BILINEAR)
    resized_size = base.size
    offset = ((target_size - base.width) // 2, (target_size - base.height) // 2)
    canvas = Image.new("L", (target_size, target_size), 0)
    canvas.paste(base, offset)
    base = canvas

    base_buffer = io.BytesIO()
    base.save(base_buffer, format="PNG")
    result: Dict[str, Optional[str]] = {
        "ctPreviewUrl": "data:image/png;base64," + base64.b64encode(base_buffer.getvalue()).decode("ascii"),
        "maskPreviewUrl": None,
    }
    if mask_slice is not None:
        mask_image = Image.fromarray((np.asarray(mask_slice, dtype=np.uint8) * 255))
        mask_image = mask_image.resize(resized_size, Image.Resampling.NEAREST)
        mask_canvas = Image.new("L", (target_size, target_size), 0)
        mask_canvas.paste(mask_image, offset)
        mask_buffer = io.BytesIO()
        mask_canvas.save(mask_buffer, format="PNG")
        result["maskPreviewUrl"] = "data:image/png;base64," + base64.b64encode(mask_buffer.getvalue()).decode("ascii")
    return result


def separate_shoulder_bones(
    mask: Any,
    analysis: Dict[str, Any],
    structures: List[str],
) -> Tuple[Dict[str, Any], str, Dict[str, Any]]:
    """
    Separate a binary bone mask into independent Scapula and Humerus masks
    using 3D connected-component analysis and marker-controlled watershed
    in DICOM patient LPS coordinates, with geometric & orientation validation.

    Returns (structure_masks_dict, separation_method, separation_meta).
    """
    if not IMAGING_AVAILABLE:
        raise DicomValidationError("numpy is required for anatomical bone separation.")

    want_scapula = "scapula" in structures
    want_humerus = "humerus" in structures

    if want_scapula and not want_humerus:
        return (
            {"scapula": mask.astype(bool)},
            "single_structure_scapula",
            {"separationStatus": "verified", "separationConfidence": None, "overlapVoxelCount": 0},
        )
    if want_humerus and not want_scapula:
        return (
            {"humerus": mask.astype(bool)},
            "single_structure_humerus",
            {"separationStatus": "verified", "separationConfidence": None, "overlapVoxelCount": 0},
        )
    if not want_scapula and not want_humerus:
        return (
            {},
            "none",
            {"separationStatus": "manual_review_required", "separationConfidence": 0.0, "overlapVoxelCount": 0},
        )

    try:
        from scipy import ndimage as ndi
        from skimage.segmentation import watershed
    except ImportError as exc:
        raise DicomValidationError(
            "scipy and scikit-image are required for scapula/humerus separation."
        ) from exc

    spacing = [float(s) for s in analysis.get("spacingMm", [1.0, 1.0, 1.0])]
    orientation_values = analysis.get("orientation")
    if orientation_values is None:
        orientation_values = [
            *analysis.get("rowDirection", [1, 0, 0]),
            *analysis.get("columnDirection", [0, 1, 0]),
        ]
    orientation = np.asarray(orientation_values, dtype=np.float64)
    if orientation.size != 6:
        raise DicomValidationError("Patient orientation must contain exactly 6 direction cosines.")
    row_dir = orientation[:3]
    col_dir = orientation[3:]
    norm_dir = np.cross(row_dir, col_dir)
    origin = np.asarray(analysis.get("originMm", [0.0, 0.0, 0.0]), dtype=np.float64)
    transform = np.column_stack((norm_dir, row_dir, col_dir))

    def _voxel_to_lps(zyx: np.ndarray) -> np.ndarray:
        scaled = zyx * np.asarray(spacing, dtype=np.float64)
        return origin + scaled @ transform.T

    labeled, num_features = ndi.label(mask)
    if num_features == 0:
        raise DicomValidationError("Cannot separate empty bone mask.")

    counts = ndi.sum(mask, labeled, range(1, num_features + 1))
    max_count = max(counts) if len(counts) > 0 else 0
    min_valid = max(10, int(0.01 * max_count))
    major_labels = [idx + 1 for idx, c in enumerate(counts) if c >= min_valid]
    major_labels.sort(key=lambda lbl: counts[lbl - 1], reverse=True)

    if len(major_labels) >= 2:
        lbl_a, lbl_b = major_labels[0], major_labels[1]
        coords_a = np.argwhere(labeled == lbl_a)
        coords_b = np.argwhere(labeled == lbl_b)
        lps_a = _voxel_to_lps(coords_a.mean(axis=0))
        lps_b = _voxel_to_lps(coords_b.mean(axis=0))

        # In DICOM LPS, +Y is Posterior (Scapula) and -Y is Anterior (Humerus)
        ap_diff_mm = abs(float(lps_a[1] - lps_b[1]))
        if lps_a[1] >= lps_b[1]:
            scap_lbl, hum_lbl = lbl_a, lbl_b
        else:
            scap_lbl, hum_lbl = lbl_b, lbl_a

        scapula_mask = labeled == scap_lbl
        humerus_mask = labeled == hum_lbl

        if ap_diff_mm < 5.0:
            return (
                {"scapula": scapula_mask, "humerus": humerus_mask},
                "connected_components",
                {
                    "separationStatus": "manual_review_required",
                    "separationConfidence": round(min(0.49, ap_diff_mm / 10.0), 3),
                    "separationNotes": "Ambiguous anterior-posterior separation (< 5 mm) in patient LPS coordinates; manual review required.",
                    "overlapVoxelCount": 0,
                },
            )

        confidence = round(min(0.99, 0.65 + min(ap_diff_mm, 40.0) / 120.0), 3)
        return (
            {"scapula": scapula_mask, "humerus": humerus_mask},
            "connected_components",
            {
                "separationStatus": "verified",
                "separationConfidence": confidence,
                "overlapVoxelCount": 0,
            },
        )

    # Single connected component (touching/overlapping at glenohumeral joint):
    distance = ndi.distance_transform_edt(mask, sampling=spacing)
    fg_coords = np.argwhere(mask)
    fg_lps = _voxel_to_lps(fg_coords)
    y_vals = fg_lps[:, 1]
    y_spread_mm = float(np.ptp(y_vals))
    y_mid = float(np.median(y_vals))

    post_mask_idx = y_vals >= y_mid
    ant_mask_idx = y_vals < y_mid

    if y_spread_mm < 5.0 or not np.any(post_mask_idx) or not np.any(ant_mask_idx):
        scapula_mask = mask.astype(bool)
        humerus_mask = np.zeros_like(mask, dtype=bool)
        return (
            {"scapula": scapula_mask, "humerus": humerus_mask},
            "single_component_uncertain",
            {
                "separationStatus": "manual_review_required",
                "separationConfidence": 0.1,
                "separationNotes": "Single connected component with insufficient anterior-posterior spread (< 5 mm); manual review required.",
                "overlapVoxelCount": 0,
            },
        )

    post_coords = fg_coords[post_mask_idx]
    ant_coords = fg_coords[ant_mask_idx]

    post_dists = distance[post_coords[:, 0], post_coords[:, 1], post_coords[:, 2]]
    ant_dists = distance[ant_coords[:, 0], ant_coords[:, 1], ant_coords[:, 2]]

    scap_idx = int(np.argmax(post_dists))
    hum_idx = int(np.argmax(ant_dists))
    scap_seed = post_coords[scap_idx]
    hum_seed = ant_coords[hum_idx]
    scap_peak = float(post_dists[scap_idx])
    hum_peak = float(ant_dists[hum_idx])

    markers = np.zeros(mask.shape, dtype=np.int32)
    markers[scap_seed[0], scap_seed[1], scap_seed[2]] = 1
    markers[hum_seed[0], hum_seed[1], hum_seed[2]] = 2

    ws_labels = watershed(-distance, markers, mask=mask)
    scapula_mask = ws_labels == 1
    humerus_mask = ws_labels == 2

    scap_count = int(scapula_mask.sum())
    hum_count = int(humerus_mask.sum())
    if scap_count < 10 or hum_count < 10:
        return (
            {"scapula": scapula_mask, "humerus": humerus_mask},
            "watershed_distance_transform",
            {
                "separationStatus": "manual_review_required",
                "separationConfidence": 0.25,
                "separationNotes": "Watershed produced a very small structure (< 10 voxels); manual review required.",
                "overlapVoxelCount": 0,
            },
        )

    # Check if there is a genuine anatomical waist/neck between the two seeds
    min_peak = min(scap_peak, hum_peak)
    neck_region = ndi.binary_dilation(scapula_mask, iterations=1) & humerus_mask
    neck_dist = float(distance[neck_region].max()) if np.any(neck_region) else min_peak
    neck_ratio = neck_dist / max(min_peak, 1e-6)

    if neck_ratio >= 0.85:
        return (
            {"scapula": scapula_mask, "humerus": humerus_mask},
            "watershed_distance_transform",
            {
                "separationStatus": "manual_review_required",
                "separationConfidence": round(max(0.2, 1.0 - neck_ratio), 3),
                "separationNotes": "No clear anatomical waist/neck between touching structures; manual review required.",
                "overlapVoxelCount": 0,
            },
        )

    confidence = round(min(0.95, max(0.55, 1.0 - 0.5 * neck_ratio)), 3)
    return (
        {"scapula": scapula_mask, "humerus": humerus_mask},
        "watershed_distance_transform",
        {
            "separationStatus": "verified",
            "separationConfidence": confidence,
            "overlapVoxelCount": 0,
        },
    )


def derive_glenoid_region(
    scapula_mask: Any,
    humerus_mask: Optional[Any],
    analysis: Dict[str, Any],
) -> Tuple[Optional[Any], Dict[str, Any]]:
    """Derive a review-required glenoid-facing scapular region from CT masks."""
    if not IMAGING_AVAILABLE or scapula_mask is None or not bool(scapula_mask.any()):
        return None, {
            "status": "manual_review_required",
            "confidence": 0.0,
            "notes": "A non-empty scapula mask is required.",
        }

    spacing = np.asarray(analysis.get("spacingMm", [1.0, 1.0, 1.0]), dtype=np.float64)
    orientation_values = analysis.get("orientation")
    if orientation_values is None:
        orientation_values = [
            *analysis.get("rowDirection", [1, 0, 0]),
            *analysis.get("columnDirection", [0, 1, 0]),
        ]
    orientation = np.asarray(orientation_values, dtype=np.float64)
    if orientation.size != 6:
        return None, {
            "status": "manual_review_required",
            "confidence": 0.0,
            "notes": "Patient orientation is unavailable for glenoid region derivation.",
        }
    row_dir = orientation[:3]
    col_dir = orientation[3:]
    normal_dir = np.cross(row_dir, col_dir)
    origin = np.asarray(analysis.get("originMm", [0.0, 0.0, 0.0]), dtype=np.float64)
    transform = np.column_stack((normal_dir, row_dir, col_dir))

    scapula_voxels = np.argwhere(scapula_mask.astype(bool))
    scapula_lps = origin + (scapula_voxels * spacing) @ transform.T
    scapula_center = scapula_lps.mean(axis=0)
    if humerus_mask is not None and bool(humerus_mask.any()):
        humerus_voxels = np.argwhere(humerus_mask.astype(bool))
        humerus_center = (origin + (humerus_voxels * spacing) @ transform.T).mean(axis=0)
        facing_direction = humerus_center - scapula_center
        direction_norm = np.linalg.norm(facing_direction)
        if direction_norm <= 1e-6:
            return None, {
                "status": "manual_review_required",
                "confidence": 0.0,
                "notes": "Scapula and humerus centers do not define a glenoid-facing direction.",
            }
        facing_direction /= direction_norm
    else:
        return None, {
            "status": "manual_review_required",
            "confidence": 0.0,
            "notes": "A humerus mask is required to orient the glenoid-facing region.",
        }

    projections = (scapula_lps - scapula_center) @ facing_direction
    cutoff = float(np.percentile(projections, 85))
    selected = projections >= cutoff
    if int(selected.sum()) < 10:
        return None, {
            "status": "manual_review_required",
            "confidence": 0.0,
            "notes": "The glenoid-facing region contains too few voxels for a reviewable mask.",
        }
    region = np.zeros_like(scapula_mask, dtype=bool)
    region[tuple(scapula_voxels[selected].T)] = True
    return region, {
        "status": "manual_review_required",
        "confidence": 0.5,
        "notes": (
            "Glenoid region is a CT-derived glenoid-facing scapular subregion selected by "
            "patient-space geometry; manual review is required and no trained model is claimed."
        ),
    }


def compute_bone_quality_metrics(
    volume: Any,
    analysis: Dict[str, Any],
    scapula_mask: Optional[Any] = None,
    humerus_mask: Optional[Any] = None,
    low_hu: float = 150.0,
    mid_hu: float = 300.0,
    high_hu: float = 700.0,
) -> Dict[str, Any]:
    """
    Compute regional CT attenuation (HU) statistics for scapula and humerus masks.
    Distinguishes calibrated HU from uncalibrated pixel values and never fabricates BMD.
    """
    if not IMAGING_AVAILABLE:
        raise DicomValidationError("numpy is required for bone quality analysis.")

    spacing = [float(s) for s in analysis.get("spacingMm", [1.0, 1.0, 1.0])]
    voxel_vol_mm3 = spacing[0] * spacing[1] * spacing[2]
    calibrated = bool(
        analysis.get("rescaleSlope") is not None
        or analysis.get("rescaleIntercept") is not None
        or analysis.get("huCalibrated", True)
    )

    def _stats_for_mask(m: Optional[Any]) -> Optional[Dict[str, Any]]:
        if m is None or not bool(m.any()):
            return None
        vals = volume[m.astype(bool)].astype(np.float64)
        count = int(vals.size)
        b1 = int(np.sum(vals < low_hu))
        b2 = int(np.sum((vals >= low_hu) & (vals < mid_hu)))
        b3 = int(np.sum((vals >= mid_hu) & (vals < high_hu)))
        b4 = int(np.sum(vals >= high_hu))
        return {
            "voxelCount": count,
            "volumeMm3": round(count * voxel_vol_mm3, 3),
            "meanHu": round(float(np.mean(vals)), 2),
            "minHu": round(float(np.min(vals)), 2),
            "maxHu": round(float(np.max(vals)), 2),
            "stdHu": round(float(np.std(vals)), 2),
            "bins": [
                {"label": f"< {int(low_hu)} HU", "minHu": None, "maxHu": low_hu, "voxelCount": b1, "color": "#ef4444"},
                {"label": f"{int(low_hu)}–{int(mid_hu)} HU", "minHu": low_hu, "maxHu": mid_hu, "voxelCount": b2, "color": "#f59e0b"},
                {"label": f"{int(mid_hu)}–{int(high_hu)} HU", "minHu": mid_hu, "maxHu": high_hu, "voxelCount": b3, "color": "#10b981"},
                {"label": f">= {int(high_hu)} HU", "minHu": high_hu, "maxHu": None, "voxelCount": b4, "color": "#06b6d4"},
            ],
        }

    scap_stats = _stats_for_mask(scapula_mask)
    hum_stats = _stats_for_mask(humerus_mask)
    combined_mask = None
    if scapula_mask is not None and humerus_mask is not None:
        combined_mask = scapula_mask.astype(bool) | humerus_mask.astype(bool)
    elif scapula_mask is not None:
        combined_mask = scapula_mask.astype(bool)
    elif humerus_mask is not None:
        combined_mask = humerus_mask.astype(bool)

    return {
        "calibrated": calibrated,
        "unit": "HU" if calibrated else "uncalibrated_intensity",
        "thresholds": {"lowHu": low_hu, "midHu": mid_hu, "highHu": high_hu},
        "scapula": scap_stats,
        "humerus": hum_stats,
        "combined": _stats_for_mask(combined_mask),
        "disclaimer": (
            "CT attenuation (HU) is not equivalent to a clinically validated bone mineral density (BMD) "
            "measurement and must not be used for osteoporosis diagnosis."
        ),
    }


def detect_shoulder_landmarks(
    scapula_mask: Optional[Any],
    humerus_mask: Optional[Any],
    analysis: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Detect shoulder anatomical landmarks using 3D geometric/morphological analysis
    in DICOM patient LPS coordinates. Marks landmarks as 'ai_assisted' with
    'manual_review_required' status (no trained deep learning model is claimed).
    """
    if not IMAGING_AVAILABLE:
        raise DicomValidationError("numpy is required for landmark detection.")

    has_scap = scapula_mask is not None and bool(scapula_mask.any())
    has_hum = humerus_mask is not None and bool(humerus_mask.any())
    if not has_scap and not has_hum:
        raise DicomValidationError("Cannot detect landmarks from empty segmentation masks.")

    spacing = [float(s) for s in analysis.get("spacingMm", [1.0, 1.0, 1.0])]
    orientation = np.asarray(analysis.get("orientation", [1, 0, 0, 0, 1, 0]), dtype=np.float64)
    row_dir = orientation[:3]
    col_dir = orientation[3:]
    norm_dir = np.cross(row_dir, col_dir)
    origin = np.asarray(analysis.get("originMm", [0.0, 0.0, 0.0]), dtype=np.float64)
    transform = np.column_stack((norm_dir, row_dir, col_dir))

    def _to_lps(zyx: np.ndarray) -> np.ndarray:
        scaled = zyx * np.asarray(spacing, dtype=np.float64)
        return origin + scaled @ transform.T

    landmarks: List[Dict[str, Any]] = []

    if has_scap:
        scap_lps = _to_lps(np.argwhere(scapula_mask.astype(bool)))
        scap_conf = round(min(0.85, max(0.35, len(scap_lps) / 5000.0)), 2)

        # Determine humeral-facing direction (lateral)
        if has_hum:
            hum_center = _to_lps(np.argwhere(humerus_mask.astype(bool))).mean(axis=0)
            lat_vec = hum_center - scap_lps.mean(axis=0)
            lat_norm = np.linalg.norm(lat_vec)
            lat_dir = lat_vec / lat_norm if lat_norm > 1e-6 else np.array([1.0, 0.0, 0.0])
        else:
            lat_dir = np.array([1.0, 0.0, 0.0])

        lat_proj = scap_lps @ lat_dir
        glenoid_region = scap_lps[lat_proj >= np.percentile(lat_proj, 85)]
        glenoid_center = glenoid_region.mean(axis=0)
        glenoid_sup = glenoid_region[int(np.argmax(glenoid_region[:, 2]))]
        glenoid_inf = glenoid_region[int(np.argmin(glenoid_region[:, 2]))]

        sup_region = scap_lps[scap_lps[:, 2] >= np.percentile(scap_lps[:, 2], 85)]
        acromion = sup_region[int(np.argmax(sup_region @ lat_dir))]
        coracoid = sup_region[int(np.argmin(sup_region[:, 1]))]  # Most anterior (-Y) superior point
        scap_spine = scap_lps[int(np.argmax(scap_lps[:, 1]))]   # Most posterior (+Y) point

        for name, pt in [
            ("Glenoid center", glenoid_center),
            ("Glenoid superior point", glenoid_sup),
            ("Glenoid inferior point", glenoid_inf),
            ("Acromion", acromion),
            ("Coracoid process", coracoid),
            ("Scapular spine", scap_spine),
        ]:
            landmarks.append({
                "name": name,
                "coordinatesMm": [round(float(v), 2) for v in pt],
                "structure": "scapula",
                "source": "ai_assisted",
                "status": "manual_review_required",
                "confidence": scap_conf,
            })

    if has_hum:
        hum_lps = _to_lps(np.argwhere(humerus_mask.astype(bool)))
        hum_conf = round(min(0.85, max(0.35, len(hum_lps) / 5000.0)), 2)
        prox_region = hum_lps[hum_lps[:, 2] >= np.percentile(hum_lps[:, 2], 70)]
        dist_region = hum_lps[hum_lps[:, 2] <= np.percentile(hum_lps[:, 2], 30)]
        hum_head = prox_region.mean(axis=0)
        hum_shaft = dist_region.mean(axis=0)

        for name, pt in [
            ("Humeral head center", hum_head),
            ("Humeral shaft axis", hum_shaft),
        ]:
            landmarks.append({
                "name": name,
                "coordinatesMm": [round(float(v), 2) for v in pt],
                "structure": "humerus",
                "source": "ai_assisted",
                "status": "manual_review_required",
                "confidence": hum_conf,
            })

    return {
        "landmarks": landmarks,
        "detectionMethod": "geometric_morphological_lps",
        "status": "manual_review_required",
        "limitations": (
            "Geometric/morphological landmark estimation without a trained deep learning model; "
            "all detected landmarks require clinician review and manual adjustment."
        ),
    }
