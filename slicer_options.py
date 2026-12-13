"""Process options that Studio 2.9 can omit from its sparse JSON presets.

Each entry gives the web key, Studio key and default. Keep bools distinct
from numeric 0/1. Only add keys verified against the process configuration.
"""

import json
from pathlib import Path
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
    for key in BLOCKED | INTERNAL:
        settings.pop(key, None)
        choices.pop(key, None)
    for native in sorted(EDITABLE - UI_KEYS.keys()):
        entry = REGISTRY[native]
        settings.setdefault(native, entry["default"])
        if entry["kind"] in {"Bool", "Bools"}:
            settings[native] = str(settings[native]).lower() in {"yes", "true", "1", "on"}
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


STUDIO = json.loads(Path(__file__).with_name("studio-process.json").read_text(encoding="utf-8"))
REGISTRY = STUDIO["process"]
INTERNAL = {"compatible_printers", "compatible_printers_condition", "inherits", "post_process",
            "filename_format", "print_extruder_variant", "print_extruder_id", "process_nozzle_diameter_mode"}
EDITABLE = set(REGISTRY) - INTERNAL
RULES = {"pre_start_fan_time": ("Float", 0, None)}
UI_KEYS = {native: key for key, (native, _) in OPTIONS.items()}
for native, entry in REGISTRY.items():
    kind = entry["kind"].replace("FloatsOrPercents", "FloatOrPercent").rstrip("s")
    if kind in {"Bool", "Float", "Int", "Percent", "FloatOrPercent"}:
        RULES[native] = (kind, entry.get("min"), entry.get("max"))


SURFACES = ("concentric rectilinear monotonic monotonic_line globalmonotonicline "
            "aligned_rectilinear hilbertcurve archimedeanchords octagramspiral")
ENUMS = {
    "top_surface_pattern": SURFACES,
    "counterbore_hole_bridging": "none partiallybridge sacrificiallayer",
    "prime_tower_side_scrape_face": "left_right front_back",
    "sub_top_surface_pattern": " ".join(REGISTRY["top_surface_pattern"]["choices"]),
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


for native, entry in REGISTRY.items():
    if entry["kind"] == "Enum" and native not in UI_KEYS and native not in ENUMS:
        ENUMS[native] = " ".join(entry["choices"])


def registry_fields():
    return {UI_KEYS.get(native, native): dict(spec, native=native)
            for native, spec in REGISTRY.items() if native in EDITABLE}


def validate_overrides(values):
    if not isinstance(values, dict) or len(values) > 400:
        raise ValueError("Ugyldige procesindstillinger")
    for key, value in values.items():
        if key in BLOCKED | (INTERNAL - {"print_extruder_id"}) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", key):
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
