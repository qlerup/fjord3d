"""Process options that Studio 2.9 can omit from its sparse JSON presets.

Each entry gives the web key, Studio key and default. Keep bools distinct
from numeric 0/1. Only add keys verified against the process configuration.
"""

import math
import re

# UI key -> (Studio key, typed default)
OPTIONS = {
    "seam_gap": ("seam_gap", 15),
    "smart_scarf_seam_application": ("seam_slope_conditional", True),
    "scarf_around_entire_wall": ("seam_slope_entire_loop", False),
    "scarf_steps": ("seam_slope_steps", 10),
    "scarf_joint_for_inner_walls": ("seam_slope_inner_walls", True),
    "wipe_speed": ("wipe_speed", 80),
    "role_based_wipe_speed": ("role_base_wipe_speed", True),
    "slice_gap_closing_radius": ("slice_closing_radius", 0.049),
    "precise_z_height": ("precise_z_height", False),
    "precise_wall": ("precise_outer_wall", False),
    "print_infill_first": ("is_infill_first", False),
    "thick_bridges": ("thick_bridges", False),
    "initial_layer_flow_ratio": ("initial_layer_flow_ratio", 1),
    "top_area_threshold": ("top_area_threshold", 200),
    "only_one_wall_on_first_layer": ("only_one_wall_first_layer", False),
    "smooth_speed_discontinuity_area": ("smooth_speed_discontinuity_area", True),
    "smoothing_wall_speed_along_z_experimental": ("z_direction_outwall_speed_continuous", False),
    "embedding_wall_into_infill": ("embedding_wall_into_infill", False),
    "top_paint_penetration_layers": ("top_color_penetration_layers", 5),
    "bottom_paint_penetration_layers": ("bottom_color_penetration_layers", 3),
    "internal_solid_infill_pattern": ("internal_solid_infill_pattern", "zig-zag"),
    "length_of_sparse_infill_anchor": ("sparse_infill_anchor", "400%"),
    "maximum_length_of_sparse_infill_anchor": ("sparse_infill_anchor_max", "20"),
    "bridge_direction": ("bridge_angle", 0),
    "detect_narrow_internal_solid_infill": ("detect_narrow_internal_solid_infill", True),
    "ensure_vertical_shell_thickness": ("ensure_vertical_shell_thickness", "enabled"),
    "enable_support": ("enable_support", False),
    "support_on_build_plate_only": ("support_on_build_plate_only", False),
    "remove_small_overhangs": ("support_remove_small_overhang", True),
    "initial_layer_density": ("raft_first_layer_density", 90),
    "initial_layer_expansion": ("raft_first_layer_expansion", -1),
    "support_wall_loops": ("tree_support_wall_count", -1),
    "pattern_angle": ("support_angle", 0),
    "top_interface_spacing": ("support_interface_spacing", 0.5),
    "z_overrides_xy": ("top_z_overrides_xy_distance", False),
    "support_object_first_layer_gap": ("support_object_first_layer_gap", 0.2),
    "independent_support_layer_height": ("independent_support_layer_height", True),
    "brim_type": ("brim_type", "auto"),
    "prime_tower_skip_points": ("prime_tower_skip_points", True),
    "prime_tower_internal_ribs": ("prime_tower_enable_framework", False),
    "prime_tower_infill_gap": ("prime_tower_infill_gap", 150),
    "prime_tower_rib_wall": ("prime_tower_rib_wall", True),
    "prime_tower_extra_rib_length": ("prime_tower_extra_rib_length", 0),
    "prime_tower_rib_width": ("prime_tower_rib_width", 8),
    "prime_tower_fillet_wall": ("prime_tower_fillet_wall", True),
    "purge_into_objects_infill": ("flush_into_infill", False),
    "purge_into_objects_support": ("flush_into_support", True),
    "slicing_mode": ("slicing_mode", "regular"),
    "timelapse_type": ("timelapse_type", "traditional"),
    "enable_clumping_detection_by_probing": ("enable_wrapping_detection", False),
    "use_beam_interlocking": ("interlocking_beam", False),
    "reduce_infill_retraction": ("reduce_infill_retraction_mode", "Auto"),
    "wall_infill_order": ("wall_sequence", "inner_outer"),
    "only_one_wall_top": ("top_one_wall_type", "top_surfaces"),
    "notes": ("process_notes", ""),
    "ironing_pattern": ("ironing_pattern", "zig-zag"),
    "ironing_line_spacing": ("ironing_spacing", 0.15),
    "wall_transitioning_threshold_angle": ("wall_transition_angle", 10),
    "wall_transitioning_filter_margin": ("wall_transition_filter_deviation", 25),
    "wall_transition_length": ("wall_transition_length", 100),
    "wall_distribution_count": ("wall_distribution_count", 1),
    "minimum_wall_width": ("min_bead_width", 85),
    "minimum_feature_size": ("min_feature_size", 25),
    "support_critical_regions_only": ("support_critical_regions_only", False),
    "smooth_spiral": ("spiral_mode_smooth", False),
    "interlocking_beam_width": ("interlocking_beam_width", 0.8),
    "interlocking_direction": ("interlocking_orientation", 22.5),
    "interlocking_beam_layers": ("interlocking_beam_layer_count", 2),
    "interlocking_depth_of_a_segmented_region": ("interlocking_depth", 2),
    "interlocking_boundary_avoidance": ("interlocking_boundary_avoidance", 2),
}

PERCENT = {
    "seam_gap", "wipe_speed", "top_area_threshold", "initial_layer_density",
    "prime_tower_infill_gap", "wall_transitioning_filter_margin", "wall_transition_length",
    "minimum_wall_width", "minimum_feature_size",
}
CHOICES = {
    "wall_infill_order": {
        "inner_outer": "inner wall/outer wall",
        "outer_inner": "outer wall/inner wall",
        "inner_outer_inner": "inner-outer-inner wall",
    },
    "only_one_wall_top": {"none": "not apply", "top_surfaces": "all top", "all_top_surfaces": "topmost"},
    "internal_solid_infill_pattern": {"rectilinear": "zig-zag", "aligned_rectilinear": "alignedrectilinear"},
    "ironing_pattern": {"rectilinear": "zig-zag", "zig_zag": "zig-zag"},
    "ensure_vertical_shell_thickness": {"critical_only": "partial"},
    "brim_type": {"auto": "auto_brim", "none": "no_brim"},
    "timelapse_type": {"traditional": "0", "smooth": "1"},
}
# Existing profile keys also have a few UI tokens that differ from Studio.
SURFACE_TOKENS = {"rectilinear": "zig-zag", "monotonic_line": "monotonicline",
                  "aligned_rectilinear": "alignedrectilinear"}
PROFILE_TOKENS = {
    "top_surface_pattern": SURFACE_TOKENS,
    "bottom_surface_pattern": SURFACE_TOKENS,
    "sparse_infill_pattern": {"rectilinear": "zig-zag", "aligned_rectilinear": "alignedrectilinear"},
    "support_ironing_pattern": {"rectilinear": "zig-zag"},
    "fuzzy_skin_noise_type": {"ridged_multifractal": "ridgedmulti"},
    "seam_position": {"rear": "back"},
    "ironing_type": {"none": "no ironing", "topmost_surface": "topmost", "all_top_surfaces": "solid"},
    "print_sequence": {"by_layer": "by layer", "by_object": "by object"},
    "fuzzy_skin": {"contour": "external", "contour_and_hole": "all", "all": "allwalls", "disabled": "disabled_fuzzy"},
    "support_filament": {"default": "0"},
    "support_interface_filament": {"default": "0"},
    "support_interface_pattern": {"default": "auto"},
    "support_base_pattern": {"grid": "rectilinear-grid"},
    "prime_tower_brim_width": {"auto": "-1"},
}
BLOCKED = {"post_process", "post_process_script", "post_process_scripts", "post_processing_scripts"}


def web_value(key, value):
    default = OPTIONS[key][1]
    if isinstance(value, list):
        value = value[0] if value else default
    if isinstance(default, bool):
        return str(value).strip().lower() in {"1", "true", "on", "yes"}
    if key in PERCENT:
        amount = float(str(value).rstrip("%"))
        return int(amount) if amount.is_integer() else amount
    # Older machine presets still use the combined wall/infill sequence
    # and a numeric one-wall switch. Expose the current dropdown values.
    if key == "wall_infill_order":
        value = str(value).removeprefix("infill/").removesuffix("/infill")
    if key == "only_one_wall_top":
        value = {"0": "none", "1": "top_surfaces", "2": "all_top_surfaces"}.get(str(value), value)
    for label, token in CHOICES.get(key, {}).items():
        if str(value) == token:
            return label
    return value


def web_settings(settings, choices):
    """Expose the same keys that the writer accepts, including omitted defaults."""
    for key in BLOCKED:
        settings.pop(key, None)
        choices.pop(key, None)
    for key, tokens in PROFILE_TOKENS.items():
        labels = {value: label for label, value in tokens.items()}
        if key in settings:
            settings[key] = labels.get(str(settings[key]), settings[key])
        if key in choices:
            choices[key] = [labels.get(str(v), v) for v in choices[key]]
    for key, (native, default) in OPTIONS.items():
        value = settings.pop(native, settings.get(key, default))
        settings[key] = web_value(key, value)
        if native in choices:
            choices[key] = [web_value(key, v) for v in choices.pop(native)]

    for key, values in ENUMS.items():
        if key in settings:
            choices[key] = values.split()


def studio_value(key, value):
    native, default = OPTIONS[key]
    if key == "reduce_infill_retraction" and isinstance(value, bool):
        value = "Enabled" if value else "Disabled"
    if isinstance(default, bool):
        text = str(value).strip().lower()
        if text not in {"0", "1", "true", "false", "on", "off", "yes", "no"}:
            raise ValueError(f"Ugyldig til/fra-værdi for {key}")
        value = "1" if web_value(key, value) else "0"
    elif key in PERCENT:
        value = str(value).rstrip("%") + "%"
    else:
        value = CHOICES.get(key, {}).get(str(value), value)
    return native, str(value)


# Bambu Studio 2.9.2.65 PrintConfig.cpp, grouped by type and inclusive bounds.
RULES = {}
for kind, low, high, names in (
    ("Bool", None, None,
        "adaptive_layer_height avoid_crossing_wall_includes_support bridge_no_support "
        "detect_floating_vertical_shell detect_narrow_internal_solid_infill detect_overhang_wall "
        "detect_thin_wall embedding_wall_into_infill enable_arc_fitting enable_circle_compensation "
        "enable_height_slowdown enable_mixed_color_sublayer enable_overhang_speed "
        "enable_prime_tower enable_support enable_support_ironing enable_tower_interface_features "
        "enable_wrapping_detection flush_into_infill flush_into_support fuzzy_skin_first_layer "
        "independent_support_layer_height infill_combination infill_instead_top_bottom_surfaces "
        "interface_shells interlocking_beam is_infill_first only_one_wall_first_layer "
        "override_filament_scarf_seam_setting precise_outer_wall precise_z_height "
        "prime_tower_enable_framework prime_tower_fillet_wall prime_tower_flat_ironing "
        "prime_tower_line_ironing prime_tower_rib_wall prime_tower_side_scrape "
        "prime_tower_skip_points reduce_crossing_wall role_base_wipe_speed "
        "seam_placement_away_from_overhangs seam_slope_conditional seam_slope_entire_loop "
        "seam_slope_inner_walls skirt_per_object smooth_speed_discontinuity_area spiral_mode "
        "spiral_mode_smooth support_critical_regions_only support_interface_loop_pattern "
        "support_on_build_plate_only support_remove_small_overhang symmetric_infill_y_axis "
        "thick_bridges top_z_overrides_xy_distance wipe_tower_no_sparse_layers "
        "z_direction_outwall_speed_continuous"),
    ("Float", -1, None, "prime_tower_brim_width raft_first_layer_expansion"),
    ("Float", -2, 10, "prime_tower_side_scrape_wall_gap"),
    ("Float", -75, 75, "sparse_infill_lattice_angle_1 sparse_infill_lattice_angle_2"),
    ("Float", 0, 1, "fuzzy_skin_thickness ironing_spacing support_ironing_spacing"),
    ("Float", 0, 10, "infill_shift_step support_object_first_layer_gap support_object_xy_distance"),
    ("Float", 0, 100,
        "brim_width infill_lock_depth ironing_inset seam_embedded_headroom skin_infill_depth "
        "support_ironing_inset"),
    ("Float", 0, 2,
        "brim_object_gap initial_layer_flow_ratio internal_bridge_support_thickness "
        "top_solid_infill_flow_ratio"),
    ("Float", 0, 2.0, "bridge_flow"),
    ("Float", 0, 300, "prime_tower_rib_width"),
    ("Float", 0, 359, "support_angle"),
    ("Float", 0, 360, "infill_direction infill_rotate_step interlocking_orientation support_ironing_direction"),
    ("Float", 0, 5, "fuzzy_skin_point_distance prime_tower_line_width prime_tower_ramming_line_width"),
    ("Float", 0, 50, "prime_tower_side_scrape_along_length"),
    ("Float", 0, 55, "skirt_distance"),
    ("Float", 0, 60, "tree_support_branch_angle"),
    ("Float", 0, None,
        "bottom_shell_thickness bridge_angle bridge_speed default_acceleration "
        "elefant_foot_compensation gap_infill_speed initial_layer_acceleration "
        "initial_layer_infill_line_width initial_layer_line_width initial_layer_print_height "
        "initial_layer_speed initial_layer_travel_acceleration inner_wall_acceleration "
        "inner_wall_line_width inner_wall_speed internal_solid_infill_line_width "
        "internal_solid_infill_speed ironing_speed layer_height line_width max_bridge_length "
        "minimum_sparse_infill_area outer_wall_acceleration outer_wall_line_width outer_wall_speed "
        "overhang_1_4_speed overhang_2_4_speed overhang_3_4_speed overhang_4_4_speed "
        "overhang_totally_speed prime_tower_acceleration prime_tower_tail_slowdown_volume "
        "prime_tower_wipe_distance prime_tower_wipe_speed resolution seam_slope_min_length "
        "skeleton_infill_line_width skin_infill_line_width slice_closing_radius slowdown_end_acc "
        "slowdown_end_height slowdown_end_speed slowdown_start_acc slowdown_start_height "
        "slowdown_start_speed small_perimeter_threshold smooth_coefficient sparse_infill_line_width "
        "sparse_infill_speed support_base_pattern_spacing support_interface_spacing "
        "support_ironing_speed support_line_width support_speed support_top_z_distance "
        "top_shell_thickness top_surface_acceleration top_surface_line_width top_surface_speed "
        "travel_acceleration travel_short_distance_acceleration travel_speed_z"),
    ("Float", 0., 5., "pre_start_fan_time"),
    ("Float", 0.01, 1, "fuzzy_skin_persistence"),
    ("Float", 0.01, None, "interlocking_beam_width prime_tower_feedrate_factor"),
    ("Float", 0.1, 10, "prime_tower_side_scrape_height"),
    ("Float", 0.1, 20, "prime_tower_side_scrape_length"),
    ("Float", 0.1, 500, "fuzzy_skin_scale"),
    ("Float", 0.5, 50, "prime_tower_side_scrape_point_spacing"),
    ("Float", 1, 100, "prime_tower_ironing_speed"),
    ("Float", 1, 2000, "prime_tower_side_scrape_speed"),
    ("Float", 1, None, "initial_layer_infill_speed support_interface_speed travel_speed"),
    ("Float", 1., 59., "wall_transition_angle"),
    ("Float", 1.0, 10, "tree_support_branch_diameter"),
    ("Float", 10, None, "prime_tower_max_speed"),
    ("Float", 2.0, None, "prime_tower_width"),
    ("Float", None, 300, "prime_tower_extra_rib_length"),
    ("Float", None, None,
        "circle_compensation_manual_offset prime_tower_lift_height prime_tower_lift_speed "
        "support_bottom_z_distance support_expansion xy_contour_compensation xy_hole_compensation"),
    ("FloatOrPercent", 0, None,
        "max_travel_detour_distance seam_slope_gap seam_slope_start_height small_perimeter_speed "
        "sparse_infill_acceleration vertical_shell_speed"),
    ("FloatOrPercent", None, None, "sparse_infill_anchor sparse_infill_anchor_max"),
    ("Int", -1, 2, "tree_support_wall_count"),
    ("Int", -1, None, "support_interface_bottom_layers"),
    ("Int", 0, 10, "skirt_loops"),
    ("Int", 0, 100, "raft_layers"),
    ("Int", 0, 1000, "wall_loops"),
    ("Int", 0, 180, "scarf_angle_threshold"),
    ("Int", 0, None,
        "bottom_shell_layers interlocking_boundary_avoidance solid_infill_filament "
        "sparse_infill_filament support_filament support_interface_filament "
        "support_interface_top_layers top_shell_layers wall_filament"),
    ("Int", 1, 10, "fuzzy_skin_octaves"),
    ("Int", 1, 5, "fill_multiline"),
    ("Int", 1, 90, "support_threshold_angle"),
    ("Int", 1, None,
        "bottom_color_penetration_layers interlocking_beam_layer_count interlocking_depth "
        "seam_slope_steps top_color_penetration_layers wall_distribution_count"),
    ("Int", None, 10000, "skirt_height"),
    ("Int", None, None, "print_extruder_id standby_temperature_delta"),
    ("Percent", 0, 100,
        "ironing_flow skeleton_infill_density skin_infill_density sparse_infill_density "
        "support_ironing_flow top_surface_density"),
    ("Percent", 0, 200, "monotonic_travel_into_wall"),
    ("Percent", 0, 500, "top_area_threshold"),
    ("Percent", 0, None,
        "min_bead_width min_feature_size seam_gap wall_transition_filter_deviation "
        "wall_transition_length"),
    ("Percent", 0.01, None, "wipe_speed"),
    ("Percent", 10, 100, "bottom_surface_density prime_tower_tail_speed_factor raft_first_layer_density"),
    ("Percent", 100, None, "prime_tower_infill_gap"),
    ("Percent", None, None, "infill_wall_overlap"),
):
    RULES.update(dict.fromkeys(names.split(), (kind, low, high)))


SURFACES = ("concentric rectilinear monotonic monotonic_line globalmonotonicline "
            "aligned_rectilinear hilbertcurve archimedeanchords octagramspiral")
ENUMS = {
    "top_surface_pattern": SURFACES,
    "bottom_surface_pattern": SURFACES,
    "internal_solid_infill_pattern": SURFACES.replace("monotonic_line", "monotonicline"),
    "sparse_infill_pattern": ("concentric rectilinear grid line cubic triangles tri-hexagon gyroid "
                              "honeycomb adaptivecubic aligned_rectilinear 3dhoneycomb hilbertcurve "
                              "archimedeanchords octagramspiral supportcubic lightning crosshatch "
                              "zigzag crosszag lockedzag 2dlattice"),
    "support_ironing_pattern": "rectilinear concentric",
    "ironing_pattern": "rectilinear concentric ironingarchimedeanspiral",
    "ironing_type": "none top topmost_surface all_top_surfaces",
    "fuzzy_skin_noise_type": "classic perlin billow ridged_multifractal voronoi",
    "fuzzy_skin_mode": "displacement extrusion combined",
    "fuzzy_skin": "none contour contour_and_hole all disabled",
    "slicing_mode": "regular even_odd close_holes",
    "wall_generator": "classic arachne",
    "support_type": "normal(auto) tree(auto)",
    "support_style": "default grid snug tree_slim tree_strong tree_hybrid tree_organic",
    "support_interface_pattern": "default rectilinear concentric rectilinear_interlaced grid",
    "support_base_pattern": "default rectilinear grid honeycomb lightning hollow",
    "seam_position": "nearest aligned rear random",
    "print_sequence": "by_layer by_object",
    "wall_infill_order": "inner_outer outer_inner inner_outer_inner",
    "only_one_wall_top": "none top_surfaces all_top_surfaces",
    "ensure_vertical_shell_thickness": "enabled critical_only disabled",
    "brim_type": "auto outer_only inner_only outer_and_inner none",
    "timelapse_type": "traditional smooth",
    "reduce_infill_retraction": "Auto Enabled Disabled",
}


def validate_overrides(values):
    if not isinstance(values, dict) or len(values) > 400:
        raise ValueError("Ugyldige procesindstillinger")
    for key, value in values.items():
        if key in BLOCKED or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", key):
            raise ValueError(f"Ugyldig indstilling {key}")
        if not isinstance(value, (str, int, float)) or len(str(value)) > 400:
            raise ValueError(f"Ugyldig værdi for {key}")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"Ugyldigt tal for {key}")
        native = OPTIONS[key][0] if key in OPTIONS else key
        text = str(value).strip()
        tokens = PROFILE_TOKENS.get(key, CHOICES.get(key, {}))
        if key in ENUMS:
            if text not in ENUMS[key].split() and text not in tokens.values():
                raise ValueError(f"Ugyldigt valg for {key}")
            continue
        if native not in RULES:
            continue
        kind, low, high = RULES[native]
        if kind == "Bool":
            if text.lower() not in {"0", "1", "true", "false", "on", "off", "yes", "no"}:
                raise ValueError(f"Ugyldig til/fra-værdi for {key}")
            continue
        text = tokens.get(text, text)
        if kind in {"Percent", "FloatOrPercent"}:
            text = text.removesuffix("%")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text):
            raise ValueError(f"{key} kræver et tal")
        n = float(text)
        if not math.isfinite(n) or (kind == "Int" and not n.is_integer()):
            raise ValueError(f"{key} kræver et helt tal")
        if native in {"layer_height", "initial_layer_print_height"} and round(n, 6) <= 0:
            raise ValueError(f"{key} skal være større end 0")
        if low is not None and n < low:
            raise ValueError(f"{key} skal være mindst {low}")
        if high is not None and n > high:
            raise ValueError(f"{key} må højst være {high}")
