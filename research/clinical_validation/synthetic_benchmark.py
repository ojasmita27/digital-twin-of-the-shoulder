"""
Deterministic synthetic analytical benchmark for ShoulderTwin P1.5 validation engine.

Generates patient-like shoulder geometry cohorts from closed-form analytical 3D SE(3)
constructions (without calling clinical_morphometry to define expected ground-truth values),
exercises LPS/RAS and mm/cm transforms, adds controlled seeded perturbations, runs multi-rater
and repeat-session reliability assessments, verifies QC stress failures, and produces JSON/Markdown
reports clearly stamped SYNTHETIC BENCHMARK ONLY.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from research.clinical_morphometry import (
    ClinicalMorphometryReport,
    lps_point_to_ras,
    unit_scale_to_mm,
)
from research.round9_ate_ablation.geometry import AnatomicalSide
from research.round9_ate_ablation.se3 import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    SE3Transform,
    exp_so3,
    normalize_vec3,
    vec_add,
    vec_dot,
    vec_norm,
    vec_scale,
)

from .annotation_schema import (
    AnnotationCompletenessStatus,
    AnnotationMethod,
    CaseAnnotationBundle,
    ImageMetadata,
    LandmarkAnnotation,
    LandmarkType,
    ROIAnnotation,
    ROIType,
    WalchExpertRecord,
)
from .dataset_manifest import DatasetManifest, build_dataset_manifest
from .morphometry_adapter import (
    ExpertReferenceGeometry,
    evaluate_bundle_with_clinical_morphometry,
    extract_expert_reference_geometry,
)
from .quality_control import CaseQCReport, run_annotation_qc
from .report_generator import ValidationKind, ValidationStudyReport, generate_validation_report
from .validation_engine import (
    MorphometryStudyValidation,
    ReliabilityAssessment,
    evaluate_rater_reliability,
    validate_morphometry_study,
)

Vec3 = Tuple[float, float, float]


@dataclass(frozen=True)
class SyntheticBenchmarkResult:
    """Complete output artifact from `run_synthetic_validation_benchmark`."""

    seed: int
    num_cases: int
    zero_noise_validation: MorphometryStudyValidation
    study_validation: MorphometryStudyValidation
    dataset_manifest: DatasetManifest
    qc_reports: Tuple[CaseQCReport, ...]
    qc_stress_reports: Tuple[CaseQCReport, ...]
    reliability_assessments: Tuple[ReliabilityAssessment, ...]
    report: ValidationStudyReport

    def summary_dict(self) -> Dict[str, object]:
        sv = self.study_validation
        zv = self.zero_noise_validation
        return {
            "seed": self.seed,
            "num_cases": self.num_cases,
            "zero_noise_glenoid_center_max_err_mm": zv.geometry_validation.glenoid_center_error_mm.max_abs,
            "zero_noise_plane_version_max_err_deg": zv.plane_version_validation.error_summary.max_abs,
            "zero_noise_humeral_radius_max_err_mm": zv.geometry_validation.humeral_sphere_radius_error_mm.max_abs,
            "perturbed_landmark_pooled_mae_mm": sv.landmark_validation.pooled.mean_abs,
            "perturbed_plane_version_mae_deg": sv.plane_version_validation.error_summary.mean_abs,
            "perturbed_plane_inclination_mae_deg": sv.plane_inclination_validation.error_summary.mean_abs,
            "perturbed_friedman_version_mae_deg": sv.friedman_version_validation.error_summary.mean_abs,
            "perturbed_humeral_center_mae_mm": sv.geometry_validation.humeral_sphere_center_error_mm.mean_abs,
            "perturbed_humeral_radius_mae_mm": sv.geometry_validation.humeral_sphere_radius_error_mm.mean_abs,
            "perturbed_subluxation_mae_pct": sv.subluxation_validation.index_difference_pct.mean_abs,
            "subluxation_direction_agreement_rate": sv.subluxation_validation.direction_agreement_rate,
            "qc_overall_counts": self.report.quality_control_outcomes["overall_status_counts"],
            "qc_stress_statuses": [q.overall_status.value for q in self.qc_stress_reports],
        }


def _scap_basis_in_local(side: AnatomicalSide) -> Tuple[Vec3, Vec3, Vec3]:
    """
    Reference right-handed LPS anatomical basis centered at glenoid origin before global SE(3) pose:
    - right lateral is (-1, 0, 0), left lateral is (+1, 0, 0)
    - anterior is (0, -1, 0)
    - superior is (0, 0, +1)
    """
    e_lat = (-1.0, 0.0, 0.0) if side == AnatomicalSide.right else (1.0, 0.0, 0.0)
    e_ant = (0.0, -1.0, 0.0)
    e_sup = (0.0, 0.0, 1.0)
    return e_lat, e_ant, e_sup


def _combine_las(origin: Vec3, e_lat: Vec3, e_ant: Vec3, e_sup: Vec3, lat: float, ant: float, sup: float) -> Vec3:
    return vec_add(
        origin,
        vec_add(
            vec_add(vec_scale(e_lat, lat), vec_scale(e_ant, ant)),
            vec_scale(e_sup, sup),
        ),
    )


def _sample_glenoid_disk_points(
    center: Vec3,
    normal: Vec3,
    inplane_u: Vec3,
    inplane_v: Vec3,
    *,
    radius_u: float = 11.0,
    radius_v: float = 15.0,
) -> Tuple[Vec3, ...]:
    """Generate symmetric planar grid of points strictly on the plane orthogonal to `normal`."""
    _ = normal
    pts: List[Vec3] = [center]
    for ring_r in (0.45, 0.85):
        for k in range(8):
            theta = (2.0 * math.pi * k) / 8.0
            du = ring_r * radius_u * math.cos(theta)
            dv = ring_r * radius_v * math.sin(theta)
            pts.append(vec_add(center, vec_add(vec_scale(inplane_u, du), vec_scale(inplane_v, dv))))
    return tuple(pts)


def _sample_humeral_cap_points(
    center: Vec3,
    radius: float,
    e_lat: Vec3,
    e_ant: Vec3,
    e_sup: Vec3,
) -> Tuple[Vec3, ...]:
    """Generate points on a well-conditioned hemisphere/spherical cap facing medial-ish/glenoid."""
    pts: List[Vec3] = []
    # Sample multiple polar & azimuthal directions around sphere (> 1 hemisphere for strong 4x4 conditioning)
    for phi_deg in (-55.0, -25.0, 0.0, 25.0, 55.0):
        phi = math.radians(phi_deg)
        c_phi = math.cos(phi)
        s_phi = math.sin(phi)
        for theta_deg in (0.0, 60.0, 120.0, 180.0, 240.0, 300.0):
            theta = math.radians(theta_deg)
            u_lat = -c_phi * math.cos(theta)
            u_ant = c_phi * math.sin(theta)
            u_sup = s_phi
            # Keep balanced spherical cap
            p = _combine_las(center, e_lat, e_ant, e_sup, radius * u_lat, radius * u_ant, radius * u_sup)
            pts.append(p)
    return tuple(pts)


def _perturb_vec3(pt: Vec3, rng: random.Random, sigma_mm: float) -> Vec3:
    return (
        pt[0] + rng.gauss(0.0, sigma_mm),
        pt[1] + rng.gauss(0.0, sigma_mm),
        pt[2] + rng.gauss(0.0, sigma_mm),
    )


def _build_bundle_from_lps(
    *,
    case_id: str,
    annotator_code: str,
    session_id: str,
    side: AnatomicalSide,
    landmarks_lps_mm: Mapping[LandmarkType, Vec3],
    glenoid_points_lps_mm: Sequence[Vec3],
    humeral_points_lps_mm: Sequence[Vec3],
    joint_line_point_lps: Vec3,
    joint_line_normal_lps: Vec3,
    coord_system: str,
    coord_unit: str,
    reference_scalars: Optional[Mapping[str, float]] = None,
    walch_label: str = "A1",
) -> CaseAnnotationBundle:
    """Serialize canonical LPS mm points into target coordinate system & length unit bundle."""

    def _conv_pt(p_lps: Vec3) -> Vec3:
        p_cs = lps_point_to_ras(p_lps) if coord_system == "RAS" else p_lps
        scale = unit_scale_to_mm(coord_unit, unit_verified=True)
        return (p_cs[0] / scale, p_cs[1] / scale, p_cs[2] / scale)

    def _conv_dir(d_lps: Vec3) -> Vec3:
        if coord_system == "RAS":
            return (-d_lps[0], -d_lps[1], d_lps[2])
        return d_lps

    img_meta = ImageMetadata(
        voxel_spacing_mm=(0.625, 0.625, 1.0),
        orientation_direction_cosines=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
        slice_thickness_mm=1.0,
        coordinate_system=coord_system,
        coordinate_unit=coord_unit,
        unit_verified=True,
        deidentified_series_code=f"{case_id}_CT01",
        relative_series_ref=f"imaging/{case_id}/ct_series_01",
    )

    lm_list = [
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_{session_id}_{lt.value}",
            annotator_code=annotator_code,
            landmark_type=lt,
            coordinates=_conv_pt(pt),
            coordinate_system=coord_system,
            coordinate_unit=coord_unit,
            unit_verified=True,
            image_metadata=img_meta,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            status=AnnotationCompletenessStatus.PRESENT,
        )
        for lt, pt in landmarks_lps_mm.items()
    ]

    rois = (
        ROIAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_{session_id}_glenoid_roi",
            annotator_code=annotator_code,
            roi_type=ROIType.GLENOID_ARTICULAR_FACE_ROI,
            coordinate_system=coord_system,
            coordinate_unit=coord_unit,
            unit_verified=True,
            points=tuple(_conv_pt(p) for p in glenoid_points_lps_mm),
            image_metadata=img_meta,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        ROIAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_{session_id}_humeral_roi",
            annotator_code=annotator_code,
            roi_type=ROIType.HUMERAL_ARTICULAR_SURFACE_ROI,
            coordinate_system=coord_system,
            coordinate_unit=coord_unit,
            unit_verified=True,
            points=tuple(_conv_pt(p) for p in humeral_points_lps_mm),
            image_metadata=img_meta,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        ROIAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_{session_id}_neck_boundary",
            annotator_code=annotator_code,
            roi_type=ROIType.HUMERAL_ANATOMICAL_NECK_BOUNDARY,
            coordinate_system=coord_system,
            coordinate_unit=coord_unit,
            unit_verified=True,
            excluded_region_verified=True,
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
        ROIAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_{session_id}_joint_line_ref",
            annotator_code=annotator_code,
            roi_type=ROIType.GLENOID_NATIVE_JOINT_LINE_REF,
            coordinate_system=coord_system,
            coordinate_unit=coord_unit,
            unit_verified=True,
            plane_point=_conv_pt(joint_line_point_lps),
            plane_normal=_conv_dir(joint_line_normal_lps),
            annotation_method=AnnotationMethod.SYNTHETIC_GROUND_TRUTH,
            status=AnnotationCompletenessStatus.PRESENT,
        ),
    )

    walch = WalchExpertRecord(
        walch_label=walch_label,
        annotator_code=annotator_code,
        annotation_id=f"{case_id}_{session_id}_walch",
        reviewed_at_iso="2026-01-15T10:00:00Z",
        biconcave_neoglenoid_present=(walch_label.startswith("B2") or walch_label.startswith("B3")),
        central_erosion_depth_mm=1.2 if walch_label == "A2" else 0.0,
        dysplastic_glenoid_morphology=(walch_label == "C"),
    )

    return CaseAnnotationBundle(
        research_case_id=case_id,
        annotator_code=annotator_code,
        annotation_session_id=session_id,
        side=side,
        landmarks=tuple(lm_list),
        rois=rois,
        image_metadata=img_meta,
        walch_expert=walch,
        reference_scalars=dict(reference_scalars) if reference_scalars is not None else None,
        is_synthetic=True,
    )


def run_synthetic_validation_benchmark(
    *,
    seed: int = 20261203,
    num_cases: int = 8,
) -> SyntheticBenchmarkResult:
    """
    Execute an end-to-end deterministic synthetic validation & reliability study.
    All ground-truth angles, positions, and subluxation indices are computed from closed-form
    3D geometry equations without circular dependency on `research.clinical_morphometry`.
    """
    if isinstance(num_cases, bool) or not isinstance(num_cases, int) or num_cases < 5:
        raise ValueError("num_cases must be an integer >= 5 so Bland-Altman and ICC assumptions are satisfied.")

    rng = random.Random(seed)
    expert_bundles: List[CaseAnnotationBundle] = []
    ref_geometries: List[ExpertReferenceGeometry] = []
    zero_noise_reports: List[ClinicalMorphometryReport] = []
    algo_reports: List[ClinicalMorphometryReport] = []
    algo_lm_maps: List[Dict[str, Optional[Vec3]]] = []
    qc_reports: List[CaseQCReport] = []

    rater_a_s1_bundles: List[CaseAnnotationBundle] = []
    rater_a_s2_bundles: List[CaseAnnotationBundle] = []
    rater_b_s1_bundles: List[CaseAnnotationBundle] = []

    for idx in range(num_cases):
        case_id = f"SYNTH_{idx + 1:03d}"
        side = AnatomicalSide.right if idx % 2 == 0 else AnatomicalSide.left
        coord_sys = "RAS" if idx % 3 == 1 else COORDINATE_SYSTEM
        coord_unit = "cm" if idx % 4 == 2 else LENGTH_UNIT

        # Analytical ground-truth parameters
        true_version_deg = -14.0 + 3.8 * idx  # spans retroversion (-14) to anteversion (+12.6)
        true_incl_deg = -8.0 + 2.4 * idx      # spans inferior (-8) to superior (+8.8)
        true_radius_mm = 22.0 + 0.6 * idx
        # Varied posterior/centered/anterior subluxation across cases
        sublux_offsets_ant_mm = [-4.5, 0.0, 4.0, -3.2, 0.2, 5.1, -6.0, 1.8]
        true_ant_off_mm = sublux_offsets_ant_mm[idx % len(sublux_offsets_ant_mm)]
        true_sublux_pct = 50.0 * (1.0 - true_ant_off_mm / true_radius_mm)

        # Global SE(3) rigid pose so patient anatomy is rotated and translated in CT space
        rot_axis = normalize_vec3((0.3 + 0.1 * idx, -0.4, 0.85), name="rot_axis")
        rot_mat = exp_so3(vec_scale(rot_axis, math.radians(7.0 * (idx + 1))))
        global_origin = (120.0 + 5.0 * idx, -40.0 + 4.0 * idx, 310.0 - 6.0 * idx)
        pose = SE3Transform(rotation=rot_mat, translation=global_origin, unit_verified=True)

        e_lat_0, e_ant_0, e_sup_0 = _scap_basis_in_local(side)
        e_lat = pose.transform_direction(e_lat_0)
        e_ant = pose.transform_direction(e_ant_0)
        e_sup = pose.transform_direction(e_sup_0)
        gc_lps = pose.translation

        # Scapular landmarks (strict right-handed geometry)
        trigonum_lps = _combine_las(gc_lps, e_lat, e_ant, e_sup, -95.0, 0.0, 0.0)
        inf_angle_lps = _combine_las(gc_lps, e_lat, e_ant, e_sup, -85.0, 0.0, -105.0)
        gl_sup_lps = _combine_las(gc_lps, e_lat, e_ant, e_sup, 0.0, 0.0, 17.0)
        gl_inf_lps = _combine_las(gc_lps, e_lat, e_ant, e_sup, 0.0, 0.0, -17.0)

        # Analytical glenoid normal: proportional to (1, tan(v), tan(i)) in (lat, ant, sup)
        tan_v = math.tan(math.radians(true_version_deg))
        tan_i = math.tan(math.radians(true_incl_deg))
        n_norm = math.sqrt(1.0 + tan_v * tan_v + tan_i * tan_i)
        n_lat_c, n_ant_c, n_sup_c = 1.0 / n_norm, tan_v / n_norm, tan_i / n_norm
        true_normal_lps = normalize_vec3(
            vec_add(vec_add(vec_scale(e_lat, n_lat_c), vec_scale(e_ant, n_ant_c)), vec_scale(e_sup, n_sup_c)),
            name="true_normal_lps",
        )

        # Two orthogonal tangent directions in the glenoid plane for planar ROI sampling
        inplane_u = normalize_vec3(
            vec_add(vec_scale(e_lat, -tan_v), vec_scale(e_ant, 1.0)),
            name="inplane_u",
        )
        # v = normal x u gives second orthogonal direction in plane
        inplane_v = normalize_vec3(
            (
                true_normal_lps[1] * inplane_u[2] - true_normal_lps[2] * inplane_u[1],
                true_normal_lps[2] * inplane_u[0] - true_normal_lps[0] * inplane_u[2],
                true_normal_lps[0] * inplane_u[1] - true_normal_lps[1] * inplane_u[0],
            ),
            name="inplane_v",
        )

        # Rim landmarks orthogonal to axial glenoid normal so Friedman version == true_version_deg analytically
        rim_half = 12.0
        gl_ant_lps = vec_add(gc_lps, vec_scale(inplane_u, rim_half))
        gl_post_lps = vec_add(gc_lps, vec_scale(inplane_u, -rim_half))

        # Supraspinatus fossa floor: slope alpha_deg relative to lateral axis -> analytical beta = 90 + alpha
        fossa_slope_deg = 12.0 + 1.5 * idx
        fossa_lat_lps = _combine_las(gc_lps, e_lat, e_ant, e_sup, -10.0, 0.0, 20.0)
        fossa_med_lps = _combine_las(
            gc_lps,
            e_lat,
            e_ant,
            e_sup,
            -10.0 - 60.0 * math.cos(math.radians(fossa_slope_deg)),
            0.0,
            20.0 + 60.0 * math.sin(math.radians(fossa_slope_deg)),
        )
        # Angle between fossa_vec (lateral->medial = (-cos a, +sin a)) and glenoid S-I (0, +1):
        # cos(beta) = sin(alpha) -> beta_deg = 90 - alpha_deg!
        true_beta_deg = 90.0 - fossa_slope_deg

        # Humeral center placed along lateral axis + anterior offset so subluxation = 50*(1 - ant/R)
        hum_center_lps = _combine_las(
            gc_lps,
            e_lat,
            e_ant,
            e_sup,
            true_radius_mm + 2.5,
            true_ant_off_mm,
            1.5,
        )

        landmarks_gt: Dict[LandmarkType, Vec3] = {
            LandmarkType.GLENOID_CENTER: gc_lps,
            LandmarkType.GLENOID_SUPERIOR: gl_sup_lps,
            LandmarkType.GLENOID_INFERIOR: gl_inf_lps,
            LandmarkType.GLENOID_ANTERIOR: gl_ant_lps,
            LandmarkType.GLENOID_POSTERIOR: gl_post_lps,
            LandmarkType.TRIGONUM_SCAPULAE: trigonum_lps,
            LandmarkType.INFERIOR_ANGLE: inf_angle_lps,
            LandmarkType.SUPRASPINATUS_FOSSA_MEDIAL: fossa_med_lps,
            LandmarkType.SUPRASPINATUS_FOSSA_LATERAL: fossa_lat_lps,
            LandmarkType.HUMERAL_HEAD_CENTER: hum_center_lps,
        }
        gl_pts_gt = _sample_glenoid_disk_points(gc_lps, true_normal_lps, inplane_u, inplane_v)
        hum_pts_gt = _sample_humeral_cap_points(hum_center_lps, true_radius_mm, e_lat, e_ant, e_sup)

        gt_scalars = {
            "plane_version_deg": true_version_deg,
            "plane_inclination_deg": true_incl_deg,
            "friedman_version_deg": true_version_deg,
            "maurer_beta_deg": true_beta_deg,
            "humeral_head_radius_mm": true_radius_mm,
            "friedman_posterior_subluxation_pct": true_sublux_pct,
        }
        walch_lbl = "B1" if true_sublux_pct > 55.0 else ("A1" if abs(true_sublux_pct - 50.0) <= 5.0 else "A2")

        gt_bundle = _build_bundle_from_lps(
            case_id=case_id,
            annotator_code="EXP_REF",
            session_id="GT_S1",
            side=side,
            landmarks_lps_mm=landmarks_gt,
            glenoid_points_lps_mm=gl_pts_gt,
            humeral_points_lps_mm=hum_pts_gt,
            joint_line_point_lps=gc_lps,
            joint_line_normal_lps=true_normal_lps,
            coord_system=coord_sys,
            coord_unit=coord_unit,
            reference_scalars=gt_scalars,
            walch_label=walch_lbl,
        )
        expert_bundles.append(gt_bundle)
        qc_reports.append(run_annotation_qc(gt_bundle))
        ref_geometries.append(extract_expert_reference_geometry(gt_bundle))
        zero_noise_reports.append(evaluate_bundle_with_clinical_morphometry(gt_bundle))

        # Perturbed algorithmic run (simulated localization & segmentation noise)
        algo_lms = {lt: _perturb_vec3(pt, rng, 0.45) for lt, pt in landmarks_gt.items()}
        algo_gl = [_perturb_vec3(p, rng, 0.35) for p in gl_pts_gt]
        algo_hum = [_perturb_vec3(p, rng, 0.40) for p in hum_pts_gt]
        algo_bundle = _build_bundle_from_lps(
            case_id=case_id,
            annotator_code="ALGO_V1",
            session_id="ALGO_S1",
            side=side,
            landmarks_lps_mm=algo_lms,
            glenoid_points_lps_mm=algo_gl,
            humeral_points_lps_mm=algo_hum,
            joint_line_point_lps=algo_lms[LandmarkType.GLENOID_CENTER],
            joint_line_normal_lps=true_normal_lps,
            coord_system=COORDINATE_SYSTEM,
            coord_unit=LENGTH_UNIT,
            walch_label=walch_lbl,
        )
        algo_reports.append(evaluate_bundle_with_clinical_morphometry(algo_bundle))
        algo_lm_maps.append({lt.value: pt for lt, pt in algo_lms.items()})

        # Multi-rater / repeat-session bundles for intra-rater and inter-rater reliability
        def _make_rater_bundle(rater: str, sess: str, lm_sigma: float, pt_sigma: float, ant_bias: float = 0.0) -> CaseAnnotationBundle:
            r_lms = {
                lt: vec_add(_perturb_vec3(pt, rng, lm_sigma), vec_scale(e_ant, ant_bias if lt == LandmarkType.GLENOID_ANTERIOR else 0.0))
                for lt, pt in landmarks_gt.items()
            }
            r_gl = [_perturb_vec3(p, rng, pt_sigma) for p in gl_pts_gt]
            r_hum = [_perturb_vec3(p, rng, pt_sigma) for p in hum_pts_gt]
            return _build_bundle_from_lps(
                case_id=case_id,
                annotator_code=rater,
                session_id=sess,
                side=side,
                landmarks_lps_mm=r_lms,
                glenoid_points_lps_mm=r_gl,
                humeral_points_lps_mm=r_hum,
                joint_line_point_lps=r_lms[LandmarkType.GLENOID_CENTER],
                joint_line_normal_lps=true_normal_lps,
                coord_system=COORDINATE_SYSTEM,
                coord_unit=LENGTH_UNIT,
                walch_label=walch_lbl,
            )

        rater_a_s1_bundles.append(_make_rater_bundle("RATER_A", "S1", 0.30, 0.25))
        rater_a_s2_bundles.append(_make_rater_bundle("RATER_A", "S2", 0.30, 0.25))
        rater_b_s1_bundles.append(_make_rater_bundle("RATER_B", "S1", 0.45, 0.35, ant_bias=0.35))

    zero_val = validate_morphometry_study(
        zero_noise_reports,
        ref_geometries,
        expert_bundles=expert_bundles,
        algo_landmarks_by_case=[ref.landmarks_lps_mm for ref in ref_geometries],
    )
    study_val = validate_morphometry_study(
        algo_reports,
        ref_geometries,
        expert_bundles=expert_bundles,
        algo_landmarks_by_case=algo_lm_maps,
    )

    manifest = build_dataset_manifest(
        expert_bundles,
        qc_reports=qc_reports,
        dataset_name="shouldertwin_synthetic_analytical_benchmark",
        dataset_version="1.0.0-synth",
        created_at_iso="2026-12-03T00:00:00Z",
        description="Synthetic closed-form analytical shoulder benchmark (non-clinical).",
    )

    # Evaluate multi-rater and intra-rater reports
    rep_a1 = [evaluate_bundle_with_clinical_morphometry(b) for b in rater_a_s1_bundles]
    rep_a2 = [evaluate_bundle_with_clinical_morphometry(b) for b in rater_a_s2_bundles]
    rep_b1 = [evaluate_bundle_with_clinical_morphometry(b) for b in rater_b_s1_bundles]

    rel_assessments: Tuple[ReliabilityAssessment, ...] = (
        evaluate_rater_reliability(
            comparison_kind="intra_rater",
            metric_name="plane_version_deg",
            rater_or_session_labels=("RATER_A_S1", "RATER_A_S2"),
            observations_matrix=[
                (a.glenoid.plane_version_deg.value, b.glenoid.plane_version_deg.value)
                for a, b in zip(rep_a1, rep_a2)
            ],
        ),
        evaluate_rater_reliability(
            comparison_kind="inter_rater",
            metric_name="plane_version_deg",
            rater_or_session_labels=("RATER_A_S1", "RATER_B_S1"),
            observations_matrix=[
                (a.glenoid.plane_version_deg.value, b.glenoid.plane_version_deg.value)
                for a, b in zip(rep_a1, rep_b1)
            ],
        ),
        evaluate_rater_reliability(
            comparison_kind="inter_rater",
            metric_name="humeral_head_radius_mm",
            rater_or_session_labels=("RATER_A_S1", "RATER_B_S1"),
            observations_matrix=[
                (a.humeral_head.radius_mm, b.humeral_head.radius_mm)
                for a, b in zip(rep_a1, rep_b1)
            ],
        ),
    )

    # Stress-test QC failure detection cleanly
    missing_trig_bundle = CaseAnnotationBundle(
        research_case_id="SYNTH_QC_FAIL_MISSING",
        annotator_code="EXP_REF",
        annotation_session_id="QC1",
        side=AnatomicalSide.right,
        landmarks=(
            LandmarkAnnotation(
                research_case_id="SYNTH_QC_FAIL_MISSING",
                annotation_id="qc1_gc",
                annotator_code="EXP_REF",
                landmark_type=LandmarkType.GLENOID_CENTER,
                coordinates=(0.0, 0.0, 0.0),
            ),
        ),
        is_synthetic=True,
    )
    unverified_unit_bundle = CaseAnnotationBundle(
        research_case_id="SYNTH_QC_FAIL_UNIT",
        annotator_code="EXP_REF",
        annotation_session_id="QC2",
        side=AnatomicalSide.left,
        landmarks=(
            LandmarkAnnotation(
                research_case_id="SYNTH_QC_FAIL_UNIT",
                annotation_id="qc2_gc",
                annotator_code="EXP_REF",
                landmark_type=LandmarkType.GLENOID_CENTER,
                coordinates=(0.0, 0.0, 0.0),
                unit_verified=False,
                allow_unverified_unit=True,
            ),
        ),
        is_synthetic=True,
    )
    qc_stress_reports = (
        run_annotation_qc(missing_trig_bundle),
        run_annotation_qc(unverified_unit_bundle),
    )

    report = generate_validation_report(
        study_val,
        manifest,
        qc_reports,
        validation_kind=ValidationKind.SYNTHETIC_BENCHMARK,
        reliability_assessments=rel_assessments,
        random_seed=seed,
        reproducibility_extras={
            "perturbation_landmark_sigma_mm": 0.45,
            "perturbation_glenoid_sigma_mm": 0.35,
            "perturbation_humeral_sigma_mm": 0.40,
            "qc_stress_fail_count": sum(1 for q in qc_stress_reports if q.overall_status.value == "FAIL"),
        },
    )

    return SyntheticBenchmarkResult(
        seed=seed,
        num_cases=num_cases,
        zero_noise_validation=zero_val,
        study_validation=study_val,
        dataset_manifest=manifest,
        qc_reports=tuple(qc_reports),
        qc_stress_reports=qc_stress_reports,
        reliability_assessments=rel_assessments,
        report=report,
    )
