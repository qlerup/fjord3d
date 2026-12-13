"""Regenerate the pinned Studio FFF process registry. No compiler required."""
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

TAG = "v02.09.02.65"
HASHES = {
    "Preset.cpp": "2bb8f8440b7f817bac1f79574cb3391e0640d412d67b1e783c081f29235da073",
    "PrintConfig.cpp": "fb4bece2f6bc55066054a307743142920dc8191a8ddb3b8a0cbed5ec66eed512",
}
ENUM_DEFAULTS = {
    "counterbore_hole_bridging": "none", "top_one_wall_type": "all top", "brim_type": "auto_brim",
    "print_sequence": "by layer", "ensure_vertical_shell_thickness": "enabled",
    "top_surface_pattern": "zig-zag", "bottom_surface_pattern": "zig-zag",
    "internal_solid_infill_pattern": "zig-zag", "sub_top_surface_pattern": "monotonic",
    "wall_sequence": "inner wall/outer wall", "sparse_infill_pattern": "cubic",
    "locked_skin_infill_pattern": "crosszag", "locked_skeleton_infill_pattern": "zigzag",
    "fuzzy_skin": "none", "fuzzy_skin_noise_type": "classic", "fuzzy_skin_mode": "displacement",
    "conformal_stagger": "none", "conformal_pole": "layer", "ironing_type": "no ironing",
    "ironing_pattern": "zig-zag", "reduce_infill_retraction_mode": "Auto", "seam_position": "aligned",
    "seam_slope_type": "none", "draft_shield": "disabled", "timelapse_type": "0", "slicing_mode": "regular",
    "support_type": "normal(auto)", "support_ironing_pattern": "zig-zag", "support_base_pattern": "default",
    "support_interface_pattern": "auto", "support_style": "default", "prime_tower_side_scrape_face": "front_back",
    "wall_generator": "arachne",
}


def source(filename):
    url = f"https://raw.githubusercontent.com/bambulab/BambuStudio/{TAG}/src/libslic3r/{filename}"
    data = urllib.request.urlopen(url, timeout=40).read()
    if hashlib.sha256(data).hexdigest() != HASHES[filename]:
        raise ValueError(f"Unexpected upstream content for {filename}")
    return data.decode("utf-8")


def generate():
    preset, config = map(source, HASHES)
    body = preset.split("s_Preset_print_options {")[1].split("};")[0]
    keys = set(re.findall(r'"(\w+)"', re.sub(r"//.*", "", body)))
    result = {}
    for key, kind, block in re.findall(r'add\("([a-z0-9_]+)",\s*co(\w+)\)(.*?)(?=\badd\(")', config, re.S):
        if key not in keys:
            continue
        category = re.search(r'def->category\s*=\s*L\("([^"]+)"', block)
        entry = dict(kind=kind, category=category[1] if category else "Other")
        for bound, number in re.findall(r'def->(min|max)\s*=\s*(-?[\d.]+)', block):
            entry[bound] = float(number)
        if kind == "Enum":
            entry["default"] = ENUM_DEFAULTS[key]
            entry["choices"] = re.findall(r'enum_values.push_back\("([^"]+)"', block)
        elif not kind.startswith("String"):
            default = re.search(r'new ConfigOption\w+\s*[{(]\s*(?:FloatOrPercent\()?\s*(true|false|-?[\d.]+)(,\s*true)?', block)
            value = default[1]
            if kind.startswith("Bool"):
                entry["default"] = value in ("true", "1")
            elif default[2] or kind == "Percent":
                entry["default"] = f"{float(value):g}%"
            else:
                entry["default"] = float(value)
        result[key] = entry
    assert keys == result.keys() and len(keys) == 314
    return json.dumps(dict(version=TAG, process=result), sort_keys=True, separators=(",", ":")) + "\n"


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "studio-process.json"
    content = generate()
    if "--check" in sys.argv:
        if target.read_text() != content:
            raise SystemExit("Studio registry is out of date")
    else:
        target.write_text(content, encoding="utf-8")
