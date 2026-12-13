"""Regression cases for the web to Bambu Studio process profile boundary."""
import hashlib
import json
import zipfile
from pathlib import Path

import pytest

import app
import slicer_options


@pytest.mark.parametrize("old,new,expected", [
    ("0", True, "1"), ("1", False, "0"), ("true", False, "false"),
    (["0", "0"], True, ["1", "1"]), (0, True, 1), (1, False, 0),
    ("80%", 35, "35%"), ("15%", "20%", "20%"), ("0.2", 0.12, "0.12"),
])
def test_process_types(old, new, expected):
    assert app._coerce_process_override_value_like(old, new) == expected


def build_profile(tmp_path, monkeypatch, changes, mode="auto"):
    machine = tmp_path / "machine.json"
    machine.write_text('{"name":"Test","type":"machine","nozzle_diameter":["0.4"]}')
    process = tmp_path / "process.json"
    process.write_text(json.dumps({"name": "Test", "setting_id": "GP252", "type": "process", "enable_support": "0",
                                   "support_on_build_plate_only": "0", "layer_height": "0.20"}))
    monkeypatch.setattr(app, "_resolve_selected_profile_jsons",
                        lambda *args, **kw: (str(machine), str(process), ""))
    paths, _, error = app._build_support_override_load_settings(
        "bambu-studio", tmp_path / "test.gcode.3mf", "Test", "Test", "",
        mode, "", "", changes)
    assert not error, error
    return json.loads(Path(paths.split(";")[-1]).read_text())


def test_process_override_keeps_preset_name_distinct_from_id(tmp_path, monkeypatch):
    cfg = build_profile(tmp_path, monkeypatch, {"layer_height": 0.12})
    assert cfg["name"] == "Test"
    assert cfg["setting_id"] == "GP252"


def test_support_and_omitted_defaults(tmp_path, monkeypatch):
    cfg = build_profile(tmp_path, monkeypatch, {
        "enable_support": True, "support_on_build_plate_only": True, "brim_type": "outer_only",
        "support_wall_loops": 3, "top_interface_spacing": 0.25, "seam_gap": 12,
        "initial_layer_density": 85, "print_infill_first": True, "notes": "Test",
    })
    assert cfg["enable_support"] == cfg["support_on_build_plate_only"] == "1"
    assert cfg["tree_support_wall_count"] == "3"
    assert cfg["support_interface_spacing"] == "0.25"
    assert cfg["brim_type"] == "outer_only"
    assert cfg["seam_gap"] == "12%"
    assert cfg["raft_first_layer_density"] == "85%"
    assert cfg["is_infill_first"] == "1"
    assert cfg["process_notes"] == "Test"


def test_explicit_support_off_wins(tmp_path, monkeypatch):
    assert build_profile(tmp_path, monkeypatch, {"enable_support": True}, "off")["enable_support"] == "0"


@pytest.mark.parametrize("model,dual", [
    ("H2D", True), ("H2D Pro", True), ("H2C", True), ("X2D", True),
    ("H3C", False), ("H2S", False), ("A1", False),
])
def test_saved_nozzle_selection(model, dual):
    state = app._normalize_user_slice_selection({
        "printer_profile": f"Bambu Lab {model} 0.4 nozzle", "print_nozzle": "right",
        "process_overrides": {"enable_support": True},
    })
    assert state["print_nozzle"] == ("right" if dual else "")
    assert state["process_overrides"].get("filament_map") == ("2" if dual else None)
    assert state["process_overrides"]["enable_support"] is True


def test_native_settings_are_round_tripped_and_scripts_excluded():
    settings = {"tree_support_wall_count": "3", "support_interface_spacing": "0.3",
                "is_infill_first": "1", "post_process": "ignored", "seam_gap": "18%",
                "reduce_infill_retraction_mode": "Disabled", "brim_type": "no_brim"}
    original = settings.copy()
    choices = {"post_process": ["ignored"], "timelapse_type": ["0", "1"]}
    slicer_options.web_settings(settings, choices)
    assert not slicer_options.BLOCKED.intersection(settings)
    assert not slicer_options.BLOCKED.intersection(choices)
    assert choices["timelapse_type"] == ["traditional", "smooth"]
    for key in ("support_wall_loops", "top_interface_spacing", "print_infill_first",
                "seam_gap", "reduce_infill_retraction", "brim_type"):
        native, value = slicer_options.studio_value(key, settings[key])
        assert original[native] == value


def test_sliced_archive_requires_real_plate_and_matching_checksum(tmp_path):
    path = tmp_path / "test.gcode.3mf"
    plate = "Metadata/plate_1.gcode"
    content = b"; example plate\n"
    checksum = hashlib.md5(content, usedforsecurity=False).hexdigest().upper()
    for data, digest, valid in [(None, checksum, False), (b"", checksum, False),
                                (content, "0" * 32, False), (content, checksum, True)]:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(plate + ".md5", digest)
            if data is not None:
                archive.writestr(plate, data)
        assert app._sliced_3mf_contains_gcode(path) is valid
    again = app._unique_sliced_target(tmp_path, path.name)
    assert again != path and again.name.endswith(".gcode.3mf")
    assert app._slice_output_name_matches_source("test.stl", again.name)
    assert app._slice_output_name_matches_source("test.stl", "test.gcode_1.3mf")
    assert not app._slice_output_name_matches_source("other.stl", again.name)

def test_nested_filament_preset_and_no_fuzzy_fallback(tmp_path):
    directory = tmp_path / "filament"
    name = "Bambu PLA Basic @BBL P1P"
    folder = directory / "P1P"
    folder.mkdir(parents=True)
    path = folder / (name + ".json")
    path.write_text(json.dumps({"name": name, "type": "filament", "from": "system",
                                "instantiation": "true", "compatible_printers": ["P1P"]}))
    assert name in app._list_profile_names_from_dir(directory)
    assert app._pick_profile_json(directory, name, fallback_first=False) == str(path)
    assert not app._pick_profile_json(directory, "Bambu PLA Basic @BBL P1", fallback_first=False)
    assert not app._pick_profile_json(directory, "Bambu PLA Basic @BBL X2D", fallback_first=False)
