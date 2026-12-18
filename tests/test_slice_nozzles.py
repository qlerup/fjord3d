"""H3C region plans, real slot ownership and the final G-code checks."""

import json
import zipfile

import pytest

import printer_api
import printer_filaments
import slice_materials
import slice_nozzles as nozzle


@pytest.fixture
def request_plate():
    rows = [
        {"profile": "PLA 0.2", "diameter": "0.2", "color": "#008833"},
        {"profile": "PLA 0.8", "diameter": "0.8", "color": "#000000"},
    ]
    roles = dict.fromkeys(nozzle.LABELS, 1)
    roles[nozzle.SPARSE] = 2
    sizes = {k: rows[n - 1]["diameter"] for k, n in roles.items()}
    return {"rows": rows, "roles": roles, "nozzle_slots": [2, 3], "nozzle_regions": sizes}


def prepare(plate, model=nozzle.H3C, **settings):
    machines = {
        d: {
            "diameter": d,
            "model": model,
            "mixed": True,
            "capacity": 9,
            "limits": [9],
            "processes": ["P"],
            "filaments": ["PLA " + d],
            "layer_limits": limits,
        }
        for d, limits in [("0.2", [0.04, 0.14]), ("0.8", [0.16, 0.56])]
    }
    return slice_materials.prepare(plate, "0.2", machines, "PLA 0.2", "P", settings)


def test_plan_uses_machine_limits_and_real_slots(request_plate):
    plan = prepare(request_plate, layer_height="0.10")
    assert plan["rows"][1]["layer_limits"] == [0.16, 0.56]
    args, groups, _ = slice_materials.routing(plan, {"extruder_max_nozzle_count": ["9"]})
    assert groups == [1, 2]
    assert "--filament-nozzle-map=1,2" in args
    assert "--sparse-infill-filament=2" in args
    assert "--multi-nozzle-diameter-mode" in args
    with pytest.raises(ValueError, match="H3C"):
        prepare(request_plate, "Bambu Lab H2D")
    with pytest.raises(ValueError, match="Infill combination"):
        prepare(request_plate, infill_combination="1")
    with pytest.raises(ValueError, match="Vægge"):
        prepare(request_plate, layer_height=0.15)
    with pytest.raises(ValueError, match="Første lag"):
        prepare(request_plate, initial_layer_print_height=0.03)
    # Legacy multi-nozzle routing is unchanged when the switch is off.
    del request_plate["nozzle_regions"]
    assert "nozzle_regions" not in prepare(request_plate, infill_combination=True)


@pytest.mark.parametrize(
    "changes",
    [
        {"nozzle_slots": [1, 1]},
        {"nozzle_slots": []},
        {"nozzle_slots": [1, 10]},
        {"nozzle_regions": {}},
        {"roles": {}},
        {"paint": {"1": 1}},
        {"part_paint": [{}]},
        {"layout": {"objects": []}},
    ],
)
def test_rejects_bad_slots_sizes_and_conflicts(request_plate, changes):
    with pytest.raises(ValueError):
        prepare({**request_plate, **changes})


def test_inherited_settings_checked_again(request_plate):
    assert nozzle.profile_limits({"min_layer_height": ["0.04"], "max_layer_height": ["0.14"]}) == [0.04, 0.14]
    assert nozzle.profile_limits({"min_layer_height": ["0.5"], "max_layer_height": ["0.14"]}) is None
    assert nozzle.profile_limits({}) is None
    request_plate["nozzle_regions"][nozzle.SPARSE] = "0.2"
    with pytest.raises(ValueError, match="Infill"):
        prepare(request_plate)


CODE = b"""G90
M83
T0
; CHANGE_LAYER
; Z_HEIGHT: 0.1
; LAYER_HEIGHT: 0.1
G1 Z0.1
; FEATURE: Outer wall
G1 X20 Y20 E1
G1 Z3.1
G1 X30 Y30
T1
; CHANGE_LAYER
; Z_HEIGHT: 0.4
; LAYER_HEIGHT: 0.1
G1 Z.4
; WIPE_TOWER_START
; FEATURE: Prime tower
G1 X31 E1
; WIPE_TOWER_END
G1 Z1.1
G1 X18 Y18
G1 Z.4
; FEATURE: Sparse infill
; LAYER_HEIGHT: 0.4
G1 X20 E1
"""


def verify(path, plan, program=CODE, **settings):
    cfg = {
        "filament_colour": ["#008833", "#000000"],
        "filament_nozzle_map": ["1", "2"],
        "filament_diameter_map": ["0.2", "0.8"],
        "extruder_nozzle_diameter": ["0.2", "0.8"],
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Metadata/project_settings.config", json.dumps({**cfg, **settings}))
        archive.writestr("Metadata/plate_1.gcode", program)
    return nozzle.verify(path, plan)


def test_measured_heights_tower_and_switch(tmp_path, request_plate):
    report = verify(tmp_path / "plate.3mf", prepare(request_plate))
    assert [r["heights"] for r in report["regions"]] == [[0.1], [], [0.4], [], []]
    assert [r["slot"] for r in report["regions"]] == [2, 2, 3, 2, 2]
    assert report["min_hop"] == 3 and report["switches"] == 1
    assert report["tower_trips"] == 2 and report["travels"] == 2


def test_unused_region_reports_missing_material_instead_of_wrong_hardware(tmp_path, request_plate):
    plan = prepare(request_plate)
    plan["profile_only"] = True
    settings = {**plan["roles"], "multi_nozzle_diameter_mode": "1", "filament_nozzle_map": ["1", "2"]}
    # Studio omits an assigned material and its nozzle if the part has no
    # geometry for that area, for example sparse infill on a very thin plate.
    path = tmp_path / "plate.3mf"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Metadata/project_settings.config", json.dumps(settings))
        archive.writestr("Metadata/slice_info.config", (
            '<config><plate><object/><filament id="1" group_id="1" used_m="0.62"/>'
            '<nozzle id="1" nozzle_diameter="0.2"/></plate></config>'
        ))
        archive.writestr("Metadata/plate_1.gcode", b"")
    with pytest.raises(ValueError, match="Filament 2 blev ikke brugt"):
        slice_materials.verify(path, plan, {"extruder_max_nozzle_count": ["9"]})


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (b"T1", b"T0", "Infill bruger"),
        (b"T1", b"T7", "Ukendt"),
        (b"T1", b"Tinvalid", "kontrollere"),
        (b"Z3.1", b"Z0.1", "Z-hop"),
        (b"Z1.1", b"Z0.4", "rensetårn"),
        (b"X30 Y30", b"", "rensetårn"),
        (b"HEIGHT: 0.4\nG1 X20", b"HEIGHT: 0.8\nG1 X20", "Profilen"),
        (b"X20 E1", b"X20 E-1", "F2"),
        (b"Sparse infill", b"Unknown", "F2"),
    ],
)
def test_refuse_wrong_tool_missing_hop_and_unused_material(tmp_path, request_plate, before, after, message):
    with pytest.raises(ValueError, match=message):
        verify(tmp_path / "plate.3mf", prepare(request_plate), CODE.replace(before, after))


@pytest.mark.parametrize(
    "extra",
    [
        b"G1 Z.2",
        b"G1 X11 Z.1",
        b"G91\nG1 X2 Z-.1",
        b"G387 Y12 Z.21",
        b"G3 I1 J2 Z.2",
        b"G92 Z.1",
        b"; FEATURE: Custom\nG1 Z.2",
        b"; CP TOOLCHANGE SIDE SCRAPE\nG1 Z.1",
    ],
)
def test_rejects_descent_after_thick_fill(tmp_path, request_plate, extra):
    with pytest.raises(ValueError):
        verify(tmp_path / "plate.3mf", prepare(request_plate), CODE + extra)


@pytest.mark.parametrize(
    "settings",
    [
        {"filament_nozzle_map": [0, 1]},
        {"filament_colour": ["#FF0000", "#000000"]},
        {"filament_diameter_map": ["0.2", "0.2"]},
        {"extruder_nozzle_diameter": ["0.2"]},
        {"infill_combination": True},
    ],
)
def test_rejects_studio_changes(tmp_path, request_plate, settings):
    with pytest.raises(ValueError):
        verify(tmp_path / "plate.3mf", prepare(request_plate), **settings)


def test_no_silent_reassignment_while_waiting(monkeypatch):
    printer = {"serial": "TESTH3C1234", "model": nozzle.H3C}
    spool = {"position": 16, "slot": 0, "unit": 32, "material": "PLA", "color": "#008833", "code": "GFA00"}
    tool = {"position": 16, "label": "Hotend 1", "diameter": "0.2", "flow": "Standard"}
    data = {"nozzles": [tool], "slots": [spool]}
    monkeypatch.setattr(printer_api.store, "connection", lambda *args: printer)
    monkeypatch.setattr(printer_api.lan, "exchange", lambda *_: data)
    original = printer_filaments.inventory(printer, data)["spools"][0]
    saved = {"owner": 1, "serial": printer["serial"], "choices": [printer_filaments.choice(original, 16)]}
    spool["remaining"] = 42
    printer_api.recheck_assignment(None, saved, nozzle.H3C)
    for row, key, value in [
        (spool, "color", "#000000"),
        (spool, "position", 17),
        (tool, "flow", ""),
        (tool, "diameter", "0.6"),
        (tool, "position", 17),
    ]:
        old, row[key] = row[key], value
        with pytest.raises(printer_filaments.Changed):
            printer_api.recheck_assignment(None, saved, nozzle.H3C)
        row[key] = old
