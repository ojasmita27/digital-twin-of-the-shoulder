"""Tests for classical baseline, optional TotalSegmentator/MONAI adapters, and 3D postprocessing."""

from __future__ import annotations

import hashlib
import os
import tempfile
import unittest

from research.ct_segmentation import (
    AnatomicalStructure,
    CTSegmentationError,
    ClassicalBaselineConfig,
    ClassicalThresholdSegmentationAdapter,
    CompactMask3D,
    MonaiAdapterConfig,
    MonaiSegmentationAdapter,
    OptionalDependencyError,
    PostprocessConfig,
    PreprocessConfig,
    RepresentationKind,
    StructureStatus,
    TotalSegmentatorAdapter,
    TotalSegmentatorConfig,
    build_synthetic_shoulder_ct_phantom,
    connected_components_3d,
    fill_interior_holes_3d,
    filter_small_components,
    postprocess_prediction,
    preprocess_ct_volume,
    separate_scapula_and_humerus,
)


class ModelsAndPostprocessingTests(unittest.TestCase):
    def test_classical_baseline_separates_rotated_scapula_and_humerus_disjointly(self) -> None:
        phantom = build_synthetic_shoulder_ct_phantom(
            shape=(24, 28, 28),
            spacing_mm=(2.0, 2.0, 2.0),
            rotate_deg=20.0,
        )
        pre = preprocess_ct_volume(phantom.volume, PreprocessConfig())
        adapter = ClassicalThresholdSegmentationAdapter(ClassicalBaselineConfig(bone_hu_threshold=300))
        avail, reason = adapter.is_available()
        self.assertTrue(avail)
        self.assertIsNone(reason)

        pred = adapter.segment(pre)
        self.assertIn("hyaline cartilage", pred.cartilage_policy_note.lower())

        scap = pred.structures[AnatomicalStructure.SCAPULA]
        hum = pred.structures[AnatomicalStructure.HUMERUS]
        glenoid = pred.structures[AnatomicalStructure.GLENOID_REGION]
        hhead = pred.structures[AnatomicalStructure.HUMERAL_HEAD]
        clav = pred.structures[AnatomicalStructure.CLAVICLE]

        self.assertEqual(scap.status, StructureStatus.COMPUTED)
        self.assertEqual(scap.representation_kind, RepresentationKind.BINARY_BONE_MASK)
        self.assertEqual(hum.status, StructureStatus.COMPUTED)
        self.assertEqual(hum.representation_kind, RepresentationKind.BINARY_BONE_MASK)
        self.assertIsNotNone(scap.mask)
        self.assertIsNotNone(hum.mask)

        # Verify strict disjointness
        overlap = sum(1 for a, b in zip(scap.mask.raw_bytes, hum.mask.raw_bytes) if a and b)
        self.assertEqual(overlap, 0)

        # Verify subregions clearly distinguished from binary bone masks & never claim cartilage
        self.assertEqual(glenoid.status, StructureStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertEqual(glenoid.representation_kind, RepresentationKind.GEOMETRIC_SUBREGION_MASK)
        self.assertEqual(hhead.status, StructureStatus.ESTIMATED_WITH_ASSUMPTIONS)
        self.assertEqual(hhead.representation_kind, RepresentationKind.GEOMETRIC_SUBREGION_MASK)

        # Clavicle must explicitly report NOT_AVAILABLE in classical threshold baseline
        self.assertEqual(clav.status, StructureStatus.NOT_AVAILABLE)
        self.assertIsNone(clav.mask)

    def test_touching_joint_watershed_separation_marks_manual_review(self) -> None:
        phantom = build_synthetic_shoulder_ct_phantom(
            shape=(24, 28, 28),
            spacing_mm=(2.0, 2.0, 2.0),
            rotate_deg=0.0,
            touching_joint=True,
        )
        # Merge both ground truth bones to guarantee a single touching component
        merged = bytearray(
            1 if (a or b) else 0
            for a, b in zip(
                phantom.reference_masks[AnatomicalStructure.SCAPULA].raw_bytes,
                phantom.reference_masks[AnatomicalStructure.HUMERUS].raw_bytes,
            )
        )
        combined = CompactMask3D(phantom.volume.shape, merged)
        _, comps_before = connected_components_3d(combined)
        self.assertEqual(len(comps_before), 1)

        scap, hum, meta = separate_scapula_and_humerus(combined, phantom.volume)
        self.assertEqual(meta["method"], "distance_layer_watershed")
        self.assertTrue(meta["manual_review_required"])
        self.assertIsNotNone(scap)
        self.assertIsNotNone(hum)
        self.assertGreater(scap.count_foreground(), 50)
        self.assertGreater(hum.count_foreground(), 50)
        overlap = sum(1 for a, b in zip(scap.raw_bytes, hum.raw_bytes) if a and b)
        self.assertEqual(overlap, 0)

    def test_connected_components_filtering_and_hole_filling(self) -> None:
        shape = (9, 9, 9)
        mask = CompactMask3D(shape)
        # Create a 5x5x5 solid cube at [2..6, 2..6, 2..6] with an enclosed cavity at (4,4,4)
        for z in range(2, 7):
            for y in range(2, 7):
                for x in range(2, 7):
                    if (z, y, x) != (4, 4, 4):
                        mask.set(z, y, x, 1)
        # Add an isolated 2-voxel noise speck at (0,0,0)-(0,0,1)
        mask.set(0, 0, 0, 1)
        mask.set(0, 0, 1, 1)

        _, comps = connected_components_3d(mask, min_voxels=1)
        self.assertEqual(len(comps), 2)
        self.assertEqual(comps[0].voxel_count, 124)
        self.assertEqual(comps[1].voxel_count, 2)

        cleaned, removed = filter_small_components(mask, min_voxels=10)
        self.assertEqual(removed, 2)
        self.assertEqual(cleaned.count_foreground(), 124)
        self.assertEqual(cleaned.get(0, 0, 0), 0)

        filled, n_filled = fill_interior_holes_3d(cleaned)
        self.assertEqual(n_filled, 1)
        self.assertEqual(filled.get(4, 4, 4), 1)
        self.assertEqual(filled.count_foreground(), 125)
        self.assertEqual(filled.get(0, 0, 0), 0)

    def test_empty_volume_fails_softly_with_not_computable(self) -> None:
        phantom = build_synthetic_shoulder_ct_phantom(shape=(8, 8, 8), spacing_mm=(2.0, 2.0, 2.0))
        # Set threshold higher than any bone HU -> empty foreground
        adapter = ClassicalThresholdSegmentationAdapter(ClassicalBaselineConfig(bone_hu_threshold=2000))
        pre = preprocess_ct_volume(phantom.volume, PreprocessConfig())
        pred = postprocess_prediction(adapter.segment(pre), pre.volume, PostprocessConfig())

        self.assertEqual(pred.structures[AnatomicalStructure.SCAPULA].status, StructureStatus.NOT_COMPUTABLE)
        self.assertIsNone(pred.structures[AnatomicalStructure.SCAPULA].mask)
        self.assertEqual(pred.structures[AnatomicalStructure.HUMERUS].status, StructureStatus.NOT_COMPUTABLE)

    def test_optional_totalsegmentator_and_monai_adapters_license_and_sha256_gates(self) -> None:
        # 1. TotalSegmentator non-commercial subtask rejected when commercial_use=True
        with self.assertRaises(CTSegmentationError):
            TotalSegmentatorAdapter(
                TotalSegmentatorConfig(task="appendicular_bones", commercial_use=True)
            )

        # 2. TotalSegmentator 'total' task (CC BY 4.0) permitted for commercial use
        ts_adapter = TotalSegmentatorAdapter(TotalSegmentatorConfig(task="total", commercial_use=True))
        avail, msg = ts_adapter.is_available()
        self.assertFalse(avail)
        self.assertIn("totalsegmentator", (msg or "").lower())

        phantom = build_synthetic_shoulder_ct_phantom(shape=(8, 8, 8))
        pre = preprocess_ct_volume(phantom.volume)
        with self.assertRaises(OptionalDependencyError):
            ts_adapter.segment(pre)

        # 3. MONAI adapter availability & SHA-256 checkpoint verification
        with tempfile.TemporaryDirectory() as tmp_dir:
            ckpt = os.path.join(tmp_dir, "dummy_segresnet.pt")
            payload = b"shoulder-twin-monai-dummy-weights-v1"
            with open(ckpt, "wb") as f:
                f.write(payload)
            expected_sha = hashlib.sha256(payload).hexdigest()

            monai_ok = MonaiSegmentationAdapter(
                MonaiAdapterConfig(checkpoint_path=ckpt, expected_checkpoint_sha256=expected_sha)
            )
            meta = monai_ok.build_metadata()
            self.assertEqual(meta.checkpoint_sha256, expected_sha)

            m_avail, m_reason = monai_ok.is_available()
            self.assertFalse(m_avail)
            self.assertIn("monai", (m_reason or "").lower())

            with self.assertRaises(OptionalDependencyError):
                monai_ok.segment(pre)

            monai_bad = MonaiSegmentationAdapter(
                MonaiAdapterConfig(checkpoint_path=ckpt, expected_checkpoint_sha256="0" * 64)
            )
            with self.assertRaises(CTSegmentationError):
                monai_bad.build_metadata()


if __name__ == "__main__":
    unittest.main()
