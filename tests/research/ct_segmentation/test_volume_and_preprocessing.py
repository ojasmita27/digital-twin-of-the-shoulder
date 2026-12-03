"""Tests for DICOM_LPS volume I/O, validation, HU rescaling, fail-closed safety, and chunked preprocessing."""

from __future__ import annotations

import math
import unittest

from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    CTSegmentationError,
    CompactInt16Volume,
    OptionalDependencyError,
    PreprocessConfig,
    ROIBoundsVoxel,
    build_synthetic_shoulder_ct_phantom,
    build_volume_from_dicom_slices,
    iter_windowed_float32_chunks,
    load_dicom_series_from_files,
    load_nifti_volume,
    preprocess_ct_volume,
)


def _make_minimal_slice(
    z_idx: int,
    *,
    rows: int = 4,
    cols: int = 4,
    z_pos: float = 0.0,
    iop: list[float] | None = None,
    pixel_spacing: list[float] | None = None,
    slope: float = 1.0,
    intercept: float = 0.0,
    series_uid: str = "1.2.3.4",
    modality: str = "CT",
    raw_val: int = 0,
    extra_meta: dict | None = None,
):
    meta = {
        "filename": f"im_{z_idx:03d}.dcm",
        "modality": modality,
        "seriesInstanceUid": series_uid,
        "studyInstanceUid": "1.2.3.99",
        "sopInstanceUid": f"1.2.3.4.{z_idx}",
        "instanceNumber": z_idx + 1,
        "rows": rows,
        "columns": cols,
        "pixelSpacingMm": pixel_spacing if pixel_spacing is not None else [1.5, 1.2],
        "sliceThicknessMm": 2.0,
        "imagePositionPatient": [10.0, 20.0, z_pos],
        "imageOrientationPatient": iop if iop is not None else [1.0, 0.0, 0.0, 0.0, 1.0, 0.0],
        "rescaleSlope": slope,
        "rescaleIntercept": intercept,
        "hasPixelData": True,
    }
    if extra_meta:
        meta.update(extra_meta)
    grid = [[raw_val for _ in range(cols)] for _ in range(rows)]
    return meta, grid


class VolumeIOAndPreprocessingTests(unittest.TestCase):
    def test_synthetic_dicom_hu_rescale_slice_sort_and_lps_roundtrip(self) -> None:
        phantom = build_synthetic_shoulder_ct_phantom(
            shape=(16, 18, 18),
            spacing_mm=(2.5, 1.8, 1.5),
            origin_lps_mm=(95.0, -40.0, 180.0),
            rotate_deg=25.0,
            rescale_slope=1.5,
            rescale_intercept=-1024.0,
        )
        vol = phantom.volume
        self.assertEqual(vol.coordinate_system, COORDINATE_SYSTEM)
        self.assertEqual(vol.length_unit, LENGTH_UNIT)
        self.assertTrue(vol.unit_verified)
        self.assertEqual(vol.data.dtype_name, "int16")
        self.assertEqual(vol.shape, (16, 18, 18))
        self.assertEqual(vol.data.nbytes, 16 * 18 * 18 * 2)

        # Verify HU values recovered accurately despite slope=1.5, intercept=-1024, and reversed slice input
        hu_vals = set(vol.data.raw_array)
        self.assertIn(650, hu_vals)
        self.assertIn(750, hu_vals)
        self.assertIn(30, hu_vals)

        # Verify monotonic LPS origin aligns with sorted first slice (z=0 -> Z=180.0)
        self.assertAlmostEqual(vol.origin_lps_mm[2], 180.0, places=6)

        # Verify rotated voxel <-> LPS mm roundtrip
        for v in ((0.0, 0.0, 0.0), (5.5, 11.25, 7.75), (15.0, 17.0, 17.0)):
            p_lps = vol.voxel_to_lps_mm(v)
            v_back = vol.lps_mm_to_voxel(p_lps)
            for a, b in zip(v, v_back):
                self.assertAlmostEqual(a, b, places=6)

    def test_reject_invalid_series_and_phi_keys(self) -> None:
        # 1. Mixed SeriesInstanceUID
        s0 = _make_minimal_slice(0, z_pos=0.0, series_uid="1.1")
        s1 = _make_minimal_slice(1, z_pos=2.0, series_uid="1.2")
        with self.assertRaises(CTSegmentationError):
            build_volume_from_dicom_slices([s0, s1])

        # 2. Non-CT modality
        mr0 = _make_minimal_slice(0, z_pos=0.0, modality="MR")
        mr1 = _make_minimal_slice(1, z_pos=2.0, modality="MR")
        with self.assertRaises(CTSegmentationError):
            build_volume_from_dicom_slices([mr0, mr1])

        # 3. Non-orthonormal IOP
        bad_iop0 = _make_minimal_slice(0, z_pos=0.0, iop=[1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
        bad_iop1 = _make_minimal_slice(1, z_pos=2.0, iop=[1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
        with self.assertRaises(CTSegmentationError):
            build_volume_from_dicom_slices([bad_iop0, bad_iop1])

        # 4. Inconsistent spacing / gap rejection
        gap0 = _make_minimal_slice(0, z_pos=0.0)
        gap1 = _make_minimal_slice(1, z_pos=2.0)
        gap2 = _make_minimal_slice(2, z_pos=9.0)
        with self.assertRaises(CTSegmentationError):
            build_volume_from_dicom_slices([gap0, gap1, gap2], reject_on_gaps=True)

        # 5. Disallowed PHI keys rejected immediately
        phi0 = _make_minimal_slice(0, z_pos=0.0, extra_meta={"patient_name": "DOE^JOHN"})
        phi1 = _make_minimal_slice(1, z_pos=2.0)
        with self.assertRaises(CTSegmentationError):
            build_volume_from_dicom_slices([phi0, phi1])

        # 6. Fail-closed unverified units rejected
        ok0 = _make_minimal_slice(0, z_pos=0.0)
        ok1 = _make_minimal_slice(1, z_pos=2.0)
        with self.assertRaises(CTSegmentationError):
            build_volume_from_dicom_slices([ok0, ok1], unit_verified=False)

    def test_preprocessing_clamping_voxel_and_lps_roi_preserve_coordinates(self) -> None:
        # Build volume with extreme outlier HU (-2500 and +5000)
        slices = []
        for z in range(6):
            meta, grid = _make_minimal_slice(
                z,
                rows=8,
                cols=8,
                z_pos=100.0 + z * 2.5,
                pixel_spacing=[1.5, 1.2],
                slope=1.0,
                intercept=0.0,
                raw_val=100,
            )
            grid[0][0] = -2500
            grid[4][5] = 5000
            slices.append((meta, grid))

        vol = build_volume_from_dicom_slices(slices, research_case_id="CASE_PRE_01")
        cfg = PreprocessConfig(
            clip_hu_min=-1024,
            clip_hu_max=3071,
            roi_bounds_voxel=ROIBoundsVoxel(1, 5, 2, 7, 3, 7),
            chunk_size_z=2,
        )
        pre = preprocess_ct_volume(vol, cfg)
        self.assertEqual(pre.volume.shape, (4, 5, 4))
        self.assertEqual(pre.source_shape, (6, 8, 8))

        # Cropped voxel (z', y', x') must map to identical physical LPS point as original (z'+1, y'+2, x'+3)
        p_orig = vol.voxel_to_lps_mm((3.0, 4.0, 5.0))
        p_crop = pre.volume.voxel_to_lps_mm((2.0, 2.0, 2.0))
        for a, b in zip(p_orig, p_crop):
            self.assertAlmostEqual(a, b, places=6)

        # Clamping on full volume checks counts and bounds
        pre_full = preprocess_ct_volume(vol, PreprocessConfig(clip_hu_min=-1000, clip_hu_max=2000))
        self.assertEqual(pre_full.was_clipped_count, 12)  # 2 voxels per 6 slices
        self.assertEqual(pre_full.volume.data.get(0, 0, 0), -1000)
        self.assertEqual(pre_full.volume.data.get(0, 4, 5), 2000)

        # LPS physical bounding box ROI cropping also maps cleanly
        p_min = vol.voxel_to_lps_mm((1.0, 2.0, 2.0))
        p_max = vol.voxel_to_lps_mm((4.0, 5.0, 6.0))
        pre_lps = preprocess_ct_volume(
            vol,
            PreprocessConfig(roi_bounds_lps_mm=(p_min, p_max)),
        )
        self.assertEqual(pre_lps.volume.shape, (4, 4, 5))

        # Bounded chunked float32 normalization windowing
        chunks = list(iter_windowed_float32_chunks(pre_full.volume, window_center=500.0, window_width=2000.0, chunk_size_z=2))
        self.assertEqual(len(chunks), 3)
        for z0, z1, arr in chunks:
            self.assertEqual(z1 - z0, 2)
            self.assertEqual(arr.typecode, "f")
            self.assertTrue(all(0.0 <= v <= 1.0 and math.isfinite(v) for v in arr))

    def test_optional_file_loaders_fail_closed_cleanly(self) -> None:
        # Missing unit_verified=True must reject even before checking nibabel
        with self.assertRaises(CTSegmentationError):
            load_nifti_volume("dummy.nii.gz", unit_verified=False)

        with self.assertRaises(CTSegmentationError):
            load_nifti_volume("dummy.nii.gz", source_coordinate_system="UNKNOWN", unit_verified=True)

        # Without optional dependencies installed, fail cleanly with OptionalDependencyError
        with self.assertRaises(OptionalDependencyError):
            load_nifti_volume("dummy.nii.gz", unit_verified=True)

        with self.assertRaises(OptionalDependencyError):
            load_dicom_series_from_files(["dummy.dcm"])

        # CompactInt16Volume refuses NaN/boolean
        with self.assertRaises(CTSegmentationError):
            CompactInt16Volume.from_nested([[[float("nan")]]])
        with self.assertRaises(CTSegmentationError):
            CompactInt16Volume.from_nested([[[True]]])


if __name__ == "__main__":
    unittest.main()
