"""Tests for LPS mesh extraction/export, physical-spacing evaluation metrics, pipeline reproducibility, and morphometry/validation adapters."""

from __future__ import annotations

import os
import tempfile
import unittest

from backend.app.services.mesh_quality import analyze_mesh
from research.clinical_validation import QCStatus, run_annotation_qc
from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    AnatomicalStructure,
    CTSegmentationError,
    CompactMask3D,
    EvaluationCohortKind,
    InvalidMeshError,
    PreprocessConfig,
    ROIBoundsVoxel,
    SegmentationPipelineConfig,
    build_synthetic_shoulder_ct_phantom,
    check_cross_bone_leakage,
    compute_surface_distance_metrics,
    decimate_mesh_vertex_clustering,
    evaluate_binary_segmentation,
    export_mesh_ply_bytes,
    export_mesh_stl_bytes,
    export_segmentation_to_morphometry_and_validation,
    extract_surface_mesh_lps,
    run_segmentation_pipeline,
    write_mesh_file,
)
from research.round9_ate_ablation.geometry import AnatomicalSide


def _box_mask(shape: tuple[int, int, int], bounds: tuple[int, int, int, int, int, int]) -> CompactMask3D:
    z0, z1, y0, y1, x0, x1 = bounds
    m = CompactMask3D(shape)
    for z in range(z0, z1):
        for y in range(y0, y1):
            for x in range(x0, x1):
                m.set(z, y, x, 1)
    return m


class MeshEvaluationAndAdaptersTests(unittest.TestCase):
    def test_watertight_manifold_mesh_extraction_decimation_and_safe_export(self) -> None:
        phantom = build_synthetic_shoulder_ct_phantom(
            shape=(16, 18, 18),
            spacing_mm=(2.0, 2.0, 2.0),
            origin_lps_mm=(100.0, -30.0, 200.0),
            rotate_deg=15.0,
        )
        scap_mask = phantom.reference_masks[AnatomicalStructure.SCAPULA]
        mesh = extract_surface_mesh_lps(
            scap_mask,
            phantom.volume,
            structure_name="scapula",
            taubin_smoothing_iters=1,
            validate_quality=True,
        )
        self.assertEqual(mesh.coordinate_system, COORDINATE_SYSTEM)
        self.assertEqual(mesh.length_unit, LENGTH_UNIT)
        self.assertIsNotNone(mesh.quality_report)
        assert mesh.quality_report is not None
        self.assertTrue(mesh.quality_report["watertight"])
        self.assertEqual(mesh.quality_report["boundaryEdgeCount"], 0)
        self.assertEqual(mesh.quality_report["nonManifoldEdgeCount"], 0)
        self.assertEqual(mesh.quality_report["degenerateTriangleCount"], 0)
        self.assertGreater(mesh.surface_area_mm2, 100.0)
        self.assertGreater(mesh.signed_volume_mm3, 100.0)

        # Mesh vertex centroid must stay close to true scapular centroid in LPS mm
        n_v = len(mesh.vertices_lps_mm)
        mx = sum(v[0] for v in mesh.vertices_lps_mm) / n_v
        my = sum(v[1] for v in mesh.vertices_lps_mm) / n_v
        mz = sum(v[2] for v in mesh.vertices_lps_mm) / n_v
        for a, b in zip((mx, my, mz), phantom.scapula_centroid_lps_mm):
            self.assertLess(abs(a - b), 3.0)

        # STL and PLY roundtrip validation through backend mesh_quality analyzer
        stl_bytes = export_mesh_stl_bytes(mesh.vertices_lps_mm, mesh.faces)
        stl_q = analyze_mesh(stl_bytes, "stl")
        self.assertEqual(stl_q["triangleCount"], len(mesh.faces))
        ply_bytes = export_mesh_ply_bytes(mesh.vertices_lps_mm, mesh.faces)
        ply_q = analyze_mesh(ply_bytes, "ply")
        self.assertEqual(ply_q["faceCount"], len(mesh.faces))

        # Vertex clustering decimation preserves non-degenerate triangles and shrinks vertex count
        dec = decimate_mesh_vertex_clustering(mesh, grid_step_mm=3.5, validate_quality=True)
        self.assertLess(len(dec.vertices_lps_mm), len(mesh.vertices_lps_mm))
        self.assertGreaterEqual(len(dec.faces), 4)

        # Empty mask refuses mesh extraction cleanly
        empty_mask = CompactMask3D(phantom.volume.shape)
        with self.assertRaises(InvalidMeshError):
            extract_surface_mesh_lps(empty_mask, phantom.volume)

        # File export refuses overwrite by default
        with tempfile.TemporaryDirectory() as tmp_dir:
            stl_path = os.path.join(tmp_dir, "scapula.stl")
            ply_path = os.path.join(tmp_dir, "scapula.ply")
            write_mesh_file(mesh, stl_path, file_format="stl")
            write_mesh_file(mesh, ply_path, file_format="ply")
            self.assertTrue(os.path.isfile(stl_path))
            self.assertTrue(os.path.isfile(ply_path))
            with self.assertRaises(FileExistsError):
                write_mesh_file(mesh, stl_path, file_format="stl", overwrite=False)

    def test_physical_spacing_evaluation_exact_analytical_shift_and_empty_guard(self) -> None:
        shape = (8, 8, 8)
        spacing = (3.0, 1.0, 1.0)  # Anisotropic dz = 3.0 mm
        # Reference box: z=[2,5), y=[2,6), x=[2,6) -> 3*4*4 = 48 voxels
        ref = _box_mask(shape, (2, 5, 2, 6, 2, 6))
        # Shifted +1 voxel along Z: z=[3,6), y=[2,6), x=[2,6) -> overlap z=[3,5) = 2*4*4 = 32 voxels
        pred = _box_mask(shape, (3, 6, 2, 6, 2, 6))

        m = evaluate_binary_segmentation("scapula", pred, ref, spacing)
        self.assertEqual(m.tp, 32)
        self.assertEqual(m.fp, 16)
        self.assertEqual(m.fn, 16)
        self.assertAlmostEqual(m.dice or 0.0, 64.0 / 96.0, places=6)
        self.assertAlmostEqual(m.jaccard_iou or 0.0, 32.0 / 64.0, places=6)
        self.assertAlmostEqual(m.sensitivity or 0.0, 32.0 / 48.0, places=6)
        self.assertAlmostEqual(m.volume_diff_mm3, 0.0, places=6)
        self.assertTrue(m.surface_distances.computable)
        # Shifted by 1 voxel along z (dz=3.0 mm) with overlapping interior slices -> max surface distance is exact 3.0 mm
        self.assertAlmostEqual(m.surface_distances.hausdorff_mm or -1.0, 3.0, places=6)
        self.assertLessEqual(m.surface_distances.assd_mm or 999.0, 3.0)

        # Empty predicted mask must NOT report 0.0 mm surface distance!
        empty = CompactMask3D(shape)
        surf_empty = compute_surface_distance_metrics(empty, ref, spacing)
        self.assertFalse(surf_empty.computable)
        self.assertIsNone(surf_empty.hausdorff_mm)
        self.assertIsNone(surf_empty.hd95_mm)
        self.assertIsNone(surf_empty.assd_mm)

        # Cross-bone leakage detection catches overlap deliberately
        overlap_pred = _box_mask(shape, (2, 4, 2, 4, 2, 4))
        leak = check_cross_bone_leakage(
            {"scapula": overlap_pred, "humerus": overlap_pred},
            reference_masks={"scapula": ref, "humerus": pred},
        )
        self.assertTrue(leak.has_cross_bone_overlap)
        self.assertEqual(leak.pairwise_overlap_voxels["humerus__vs__scapula"], 8)
        self.assertGreater(leak.off_target_reference_leakage["scapula"]["humerus"], 0)

    def test_end_to_end_pipeline_reproducible_and_adapter_handoff(self) -> None:
        phantom = build_synthetic_shoulder_ct_phantom(
            research_case_id="P2_SYNTH_END2END",
            shape=(24, 28, 28),
            spacing_mm=(2.0, 2.0, 2.0),
            rotate_deg=20.0,
            side=AnatomicalSide.right,
        )
        cfg = SegmentationPipelineConfig(
            preprocess=PreprocessConfig(clip_hu_min=-1024, clip_hu_max=3071),
            taubin_smoothing_iters=1,
            extract_meshes=True,
        )

        res1 = run_segmentation_pipeline(
            phantom.volume,
            config=cfg,
            research_case_id="P2_SYNTH_END2END",
            side=AnatomicalSide.right,
            reference_masks=phantom.reference_masks,
            cohort_kind=EvaluationCohortKind.SYNTHETIC_PHANTOM,
            verified_landmarks=phantom.landmarks,
            is_synthetic=True,
        )
        res2 = run_segmentation_pipeline(
            phantom.volume,
            config=cfg,
            research_case_id="P2_SYNTH_END2END",
            side=AnatomicalSide.right,
            reference_masks=phantom.reference_masks,
            cohort_kind=EvaluationCohortKind.SYNTHETIC_PHANTOM,
            verified_landmarks=phantom.landmarks,
            is_synthetic=True,
        )

        # Deterministic structural, mesh, evaluation, and handoff summary (ignoring wall-clock runtime_seconds)
        d1 = res1.to_summary_dict()
        d2 = res2.to_summary_dict()
        d1["prediction"]["runtime_seconds"] = 0.0
        d2["prediction"]["runtime_seconds"] = 0.0
        self.assertEqual(d1, d2)

        self.assertIsNotNone(res1.evaluation)
        assert res1.evaluation is not None
        self.assertFalse(res1.evaluation.clinical_validation_claim_permitted)
        self.assertEqual(res1.evaluation.cohort_kind, EvaluationCohortKind.SYNTHETIC_PHANTOM)
        self.assertFalse(res1.evaluation.cross_bone_leakage.has_cross_bone_overlap)

        scap_eval = res1.evaluation.per_structure["scapula"]
        hum_eval = res1.evaluation.per_structure["humerus"]
        self.assertGreater(scap_eval.dice or 0.0, 0.90)
        self.assertGreater(hum_eval.dice or 0.0, 0.90)
        self.assertTrue(scap_eval.surface_distances.computable)
        self.assertTrue(hum_eval.surface_distances.computable)

        # Handoff compatibility with clinical_morphometry & clinical_validation QC
        handoff = res1.handoff
        self.assertFalse(handoff.clinically_validated)
        self.assertIsNotNone(handoff.scapula_mesh)
        self.assertIsNotNone(handoff.humerus_mesh)
        self.assertIsNotNone(handoff.clinical_morphometry_report)
        self.assertIsNotNone(handoff.compatibility_check)
        assert handoff.compatibility_check is not None
        self.assertTrue(handoff.compatibility_check.compatible)

        qc = run_annotation_qc(handoff.validation_bundle)
        self.assertNotEqual(qc.overall_status, QCStatus.FAIL)

        # Without explicit verified_landmarks, landmarks must NOT be fabricated
        handoff_no_lm = export_segmentation_to_morphometry_and_validation(
            res1.postprocessed_prediction,
            res1.preprocessed.volume,
            research_case_id="P2_NO_LM",
            meshes_by_structure=res1.meshes,
            verified_landmarks=None,
            is_synthetic=True,
        )
        self.assertIsNone(handoff_no_lm.clinical_morphometry_report)
        self.assertIsNone(handoff_no_lm.compatibility_check)

        # Invalid ROI crop exceeding bounds raises cleanly
        with self.assertRaises(CTSegmentationError):
            run_segmentation_pipeline(
                phantom.volume,
                config=SegmentationPipelineConfig(
                    preprocess=PreprocessConfig(roi_bounds_voxel=ROIBoundsVoxel(0, 99, 0, 10, 0, 10))
                ),
            )


if __name__ == "__main__":
    unittest.main()
