import math
import unittest

from research.clinical_morphometry import (
    AnatomicalLandmarkSet,
    MorphometryValidationError,
    lps_point_to_ras,
    points_to_canonical_lps_mm,
    ras_point_to_lps,
    se3_from_implant_transform_dict,
    to_canonical_lps_mm,
    unit_scale_to_mm,
)


class TestCoordinateFramesAndUnits(unittest.TestCase):
    def test_unit_conversion_consistency_and_fail_closed(self) -> None:
        self.assertEqual(unit_scale_to_mm("mm", unit_verified=True), 1.0)
        self.assertEqual(unit_scale_to_mm("cm", unit_verified=True), 10.0)
        self.assertEqual(unit_scale_to_mm("m", unit_verified=True), 1000.0)
        self.assertAlmostEqual(unit_scale_to_mm("in", unit_verified=True), 25.4, places=12)

        pt_mm = to_canonical_lps_mm([12.0, -5.0, 30.0], coordinate_system="DICOM_LPS", coordinate_unit="mm")
        pt_cm = to_canonical_lps_mm([1.2, -0.5, 3.0], coordinate_system="DICOM_LPS", coordinate_unit="cm")
        for a, b in zip(pt_mm, pt_cm):
            self.assertAlmostEqual(a, b, places=12)

        with self.assertRaises(MorphometryValidationError):
            unit_scale_to_mm("mm", unit_verified=False)
        with self.assertRaises(MorphometryValidationError):
            unit_scale_to_mm("unknown", unit_verified=True)
        with self.assertRaises(MorphometryValidationError):
            to_canonical_lps_mm([1.0, 2.0, 3.0], coordinate_unit="cm", unit_verified=False)

    def test_ras_lps_conversion_roundtrip_and_determinant_convention(self) -> None:
        pt_lps = (42.5, -18.25, 110.0)
        pt_ras = lps_point_to_ras(pt_lps)
        self.assertEqual(pt_ras, (-42.5, 18.25, 110.0))
        self.assertEqual(ras_point_to_lps(pt_ras), pt_lps)

        converted = points_to_canonical_lps_mm([pt_ras], coordinate_system="RAS", coordinate_unit="cm")
        self.assertAlmostEqual(converted[0][0], pt_lps[0] * 10.0, places=12)
        self.assertAlmostEqual(converted[0][1], pt_lps[1] * 10.0, places=12)
        self.assertAlmostEqual(converted[0][2], pt_lps[2] * 10.0, places=12)

    def test_case_landmarks_never_substitute_scapular_spine_for_trigonum(self) -> None:
        case_landmarks = [
            {
                "name": "Glenoid center",
                "coordinatesMm": [0.0, 0.0, 0.0],
                "coordinateSystem": "DICOM patient LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "verified",
            },
            {
                "name": "Glenoid superior point",
                "coordinatesMm": [0.0, 0.0, 15.0],
                "coordinateSystem": "DICOM patient LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "verified",
            },
            {
                "name": "Glenoid inferior point",
                "coordinatesMm": [0.0, 0.0, -15.0],
                "coordinateSystem": "DICOM patient LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "verified",
            },
            {
                "name": "Scapular spine",
                "coordinatesMm": [-85.0, 30.0, 20.0],
                "coordinateSystem": "DICOM patient LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "verified",
            },
        ]
        lm_set = AnatomicalLandmarkSet.from_case_landmarks(case_landmarks, side="right")
        self.assertIsNotNone(lm_set.scapular_spine_mm)
        self.assertIsNone(lm_set.trigonum_scapulae_mm)
        frame, missing, _ = lm_set.build_scapular_frame()
        self.assertIsNone(frame)
        self.assertIn("trigonum_scapulae_mm", missing)

    def test_case_landmarks_strict_bool_unit_verified_and_duplicate_handling(self) -> None:
        # String "false" for unitVerified MUST NOT silently evaluate to bool("false") == True!
        bad_bool_payload = [
            {
                "name": "Glenoid center",
                "coordinatesMm": [0.0, 0.0, 0.0],
                "coordinateSystem": "DICOM_LPS",
                "coordinateUnit": "mm",
                "unitVerified": "false",
                "status": "verified",
            }
        ]
        with self.assertRaises(MorphometryValidationError):
            AnatomicalLandmarkSet.from_case_landmarks(
                bad_bool_payload,
                side="right",
                require_explicit_unit_metadata=False,
            )

        # Duplicate verified vs unverified keeps verified
        mixed_dups = [
            {
                "name": "Glenoid center",
                "coordinatesMm": [1.0, 2.0, 3.0],
                "coordinateSystem": "DICOM_LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "verified",
            },
            {
                "name": "Glenoid center",
                "coordinatesMm": [99.0, 99.0, 99.0],
                "coordinateSystem": "DICOM_LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "manual_review_required",
            },
        ]
        parsed_dup = AnatomicalLandmarkSet.from_case_landmarks(
            mixed_dups,
            side="right",
            allow_unverified_landmarks=True,
        )
        self.assertEqual(parsed_dup.glenoid_center_mm, (1.0, 2.0, 3.0))

        # Conflicting duplicate verified entries raise validation error
        conflicting_verified = [
            {
                "name": "Glenoid center",
                "coordinatesMm": [1.0, 2.0, 3.0],
                "coordinateSystem": "DICOM_LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "verified",
            },
            {
                "name": "Glenoid center",
                "coordinatesMm": [5.0, 6.0, 7.0],
                "coordinateSystem": "DICOM_LPS",
                "coordinateUnit": "mm",
                "unitVerified": True,
                "status": "verified",
            },
        ]
        with self.assertRaises(MorphometryValidationError):
            AnatomicalLandmarkSet.from_case_landmarks(conflicting_verified, side="right")

    def test_unverified_unit_metadata_and_reflection_rejected(self) -> None:
        raw = [
            {"name": "Glenoid center", "coordinatesMm": [1.0, 2.0, 3.0], "status": "verified"},
        ]
        with self.assertRaises(MorphometryValidationError):
            AnatomicalLandmarkSet.from_case_landmarks(raw, side="right", require_explicit_unit_metadata=True)

        skipped = AnatomicalLandmarkSet.from_case_landmarks(
            [
                {
                    "name": "Glenoid center",
                    "coordinatesMm": [1.0, 2.0, 3.0],
                    "coordinateSystem": "DICOM_LPS",
                    "coordinateUnit": "mm",
                    "unitVerified": True,
                    "status": "manual_review_required",
                }
            ],
            side="right",
        )
        self.assertIsNone(skipped.glenoid_center_mm)

        # Invalid numeric / bool / nan / inf / unsupported eulerOrder / reflection matrix (det=-1)
        with self.assertRaises(MorphometryValidationError):
            to_canonical_lps_mm([True, 0.0, 0.0])
        with self.assertRaises(MorphometryValidationError):
            to_canonical_lps_mm([math.nan, 0.0, 0.0])
        with self.assertRaises(MorphometryValidationError):
            to_canonical_lps_mm([math.inf, 0.0, 0.0])
        with self.assertRaises(MorphometryValidationError):
            se3_from_implant_transform_dict(
                {"translation": [1, 2, 3], "rotationDeg": [0, 0, 0], "coordinateUnit": "mm", "unitVerified": False}
            )
        with self.assertRaises(MorphometryValidationError):
            se3_from_implant_transform_dict(
                {
                    "translation": [1, 2, 3],
                    "rotationDeg": [0, 0, 0],
                    "eulerOrder": "ZYX",
                    "coordinateUnit": "mm",
                    "unitVerified": True,
                }
            )
        with self.assertRaises(MorphometryValidationError):
            se3_from_implant_transform_dict(
                {
                    "translation": [0.0, 0.0, 0.0],
                    "rotationMatrix": [
                        [-1.0, 0.0, 0.0],
                        [0.0, 1.0, 0.0],
                        [0.0, 0.0, 1.0],
                    ],  # det = -1 reflection
                    "coordinateUnit": "mm",
                    "unitVerified": True,
                }
            )

    def test_implant_transform_ras_vs_lps_equivalence(self) -> None:
        t_from_ras = se3_from_implant_transform_dict(
            {"translation": [1.0, 2.0, 3.0], "rotationDeg": [15.0, -10.0, 25.0], "coordinateUnit": "cm", "unitVerified": True},
            coordinate_system="RAS",
        )
        self.assertAlmostEqual(t_from_ras.translation[0], -10.0, places=12)
        self.assertAlmostEqual(t_from_ras.translation[1], -20.0, places=12)
        self.assertAlmostEqual(t_from_ras.translation[2], 30.0, places=12)

        t_ras = se3_from_implant_transform_dict(
            {"translation": [10.0, 20.0, 30.0], "rotationDeg": [15.0, -10.0, 25.0], "coordinateUnit": "mm", "unitVerified": True},
            coordinate_system="DICOM_LPS",
        )
        p_local_ras = (5.0, -3.0, 8.0)
        expected_lps = ras_point_to_lps(t_ras.transform_point(p_local_ras))
        actual_lps = t_from_ras.transform_point(ras_point_to_lps(p_local_ras))
        for a, b in zip(actual_lps, expected_lps):
            self.assertAlmostEqual(a, b, places=10)

    def test_from_landmarks_dict_ras_and_units(self) -> None:
        lm_set = AnatomicalLandmarkSet.from_landmarks_dict(
            {
                "glenoid_center": [0.0, 0.0, 0.0],
                "trigonum_scapulae": [-9.0, 0.0, 0.0],  # Right=-9 cm in RAS -> +90 mm LPS
                "glenoid_superior": [0.0, 0.0, 1.5],
                "glenoid_inferior": [0.0, 0.0, -1.5],
            },
            side="right",
            coordinate_system="RAS",
            coordinate_unit="cm",
            unit_verified=True,
        )
        self.assertAlmostEqual(lm_set.trigonum_scapulae_mm[0], 90.0, places=12)
        frame, missing, err = lm_set.build_scapular_frame()
        self.assertIsNotNone(frame)
        self.assertEqual(missing, ())
        self.assertIsNone(err)

        with self.assertRaises(MorphometryValidationError):
            AnatomicalLandmarkSet(coordinate_system="RAS")


if __name__ == "__main__":
    unittest.main()
