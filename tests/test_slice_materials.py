"""Deterministic tests for the pinned engine contract, transforms and 3MF import."""
import json
import zipfile

import numpy as np
import pytest
import trimesh

import app
import slice_geometry as geometry
import slice_materials as materials
import slicer_options as options


def test_studio_registry():
    assert len(options.REGISTRY) == 314
    settings, choices = {}, {}
    options.web_settings(settings, choices)
    assert set(settings) == set(options.registry_fields())
    assert {v["native"] for v in options.registry_fields().values()} == options.EDITABLE
    assert options.INTERNAL.isdisjoint(settings)
    options.validate_overrides(settings)
    assert all(choices.get(k) for k, v in options.registry_fields().items() if v["kind"] == "Enum")


def test_transform():
    mesh = trimesh.creation.box(extents=[10, 20, 30])
    geometry.arrange(mesh, geometry.transform(dict(sx=-150, x=-12, y=8)), (0, 0, 90), (200, 220))
    assert np.allclose(mesh.extents, [20, 15, 30])
    assert np.allclose(mesh.bounds.mean(axis=0), [88, 118, 15])
    assert mesh.volume > 0
    with pytest.raises(ValueError):
        geometry.arrange(mesh, geometry.transform(dict(x=99)), (0, 0, 0), (200, 220))
    assert geometry.transform({"sx": 1100})["sx"] == 1100
    for value in (0, True, geometry.MAX_SCALE + 1, float("nan")):
        with pytest.raises(ValueError):
            geometry.transform({"sx": value})


def test_project_paint_and_settings(tmp_path, monkeypatch):
    path = tmp_path / "input.3mf"
    paint = {"0": 2, "2": 3, "5": 3}
    geometry.painted_project(trimesh.creation.box(), paint, 3, path)
    machine = dict(model="Test", diameter="0.4", processes=["P"], filaments=["PLA"], capacity=3)
    monkeypatch.setattr(app, "_read_bambustudio_profiles", lambda: {})
    monkeypatch.setattr(app, "_slice_machine_catalog", lambda _: {"Printer": machine})
    with zipfile.ZipFile(path, "a") as z:
        z.writestr("Metadata/project_settings.config", json.dumps(dict(
            printer_settings_id="Printer", print_settings_id="P", filament_settings_id=["PLA"] * 3,
            filament_colour=["#ff0000", "#00ff00", "#0000ff"], layer_height="0.16",
            filament_volume_map=["0", "1", "0"],
            machine_start_gcode="unsafe", post_process="unsafe", wall_loops=-1)))
    project = app._import_studio_project(path)
    assert project["settings"] == {"layer_height": "0.16"}
    assert project["paint"] == paint
    assert [r["flow"] for r in project["rows"]] == ["standard", "high_flow", "standard"]


def test_component_placements_and_cycle_guard(tmp_path):
    path = tmp_path / "test.3mf"
    geometry.painted_project(trimesh.creation.box(), {}, 1, path)
    with zipfile.ZipFile(path) as z:
        part = z.read("3D/3dmodel.model")
    def write(ref):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("3D/Objects/part.model", part)
            z.writestr("3D/3dmodel.model", f"""<model xmlns:p="project" unit="centimeter">
                <resources><object id="1"><components><component {ref} objectid="1"/>
                </components></object></resources><build><item objectid="1"/>
                <item objectid="1" transform="1 0 0 0 1 0 0 0 1 4 0 0"/></build></model>""")
    write('p:path="/3D/Objects/part.model"')
    mesh = geometry.project_mesh(path)
    assert np.allclose(mesh.extents, [50, 10, 10]) and len(mesh.faces) == 24
    write("")
    with pytest.raises(ValueError):
        geometry.project_mesh(path)


def test_routing_limits():
    rows = [dict(diameter="0.4", profile="PLA", color="#ffaa00"),
            dict(diameter="0.6", profile="PLA6", color="#0033ff")]
    machines = {r["diameter"]: dict(diameter=r["diameter"], model="test", mixed=True,
                                  processes=["P"], filaments=[r["profile"]]) for r in rows}
    def prepare():
        return materials.prepare(dict(rows=rows), "0.4", machines, "PLA", "P", {})
    plan = prepare()
    args, groups, extruders = materials.routing(plan, {"extruder_max_nozzle_count": ["1","1"]})
    assert groups == [0,1] and extruders == [1,2]
    assert "--multi-nozzle-diameter-mode" in args
    with pytest.raises(ValueError):
        materials.routing(plan, {"extruder_max_nozzle_count": ["1"]})
    for key, value in [("profile", "PLA"), ("color", "blue"), ("diameter", "0.3")]:
        original = rows[1][key]
        rows[1][key] = value
        with pytest.raises(ValueError):
            prepare()
        rows[1][key] = original
    machines["0.4"]["mixed"] = False
    with pytest.raises(ValueError):
        prepare()

def test_high_flow_uses_physical_nozzles():
    variants = ["Direct Drive Standard,Direct Drive High Flow"]
    h3c = {"extruder_max_nozzle_count": ["9"], "extruder_variant_list": variants}
    args = materials.single_flow_args(h3c, ["high_flow", ""], 1)
    assert "--filament-map-mode=Nozzle Manual" in args
    assert "--filament-volume-map=1" in args
    assert "--extruder-nozzle-count=1" in args
    plan = dict(roles=None, rows=[
        dict(color="#ff0000", diameter="0.4", flow="standard"),
        dict(color="#00ff00", diameter="0.6", flow="high_flow"),
    ])
    args, groups, extruders = materials.routing(plan, h3c)
    assert groups == [0, 1] and extruders == [1, 1]
    assert "--extruder-nozzle-volume-type=Standard,High Flow" in args
    assert "--filament-volume-map=0,1" in args
    with pytest.raises(ValueError, match="High Flow"):
        materials.single_flow_args({}, ["high_flow"], 1)
    args, groups, extruders = materials.routing(plan, {"extruder_max_nozzle_count": ["1","1"],
                                                       "extruder_variant_list": variants * 2})
    assert extruders == [1, 2] and groups == [0, 1]
    assert "--nozzle-volume-type=Standard,High Flow" in args
    with pytest.raises(ValueError, match="samme flow"):
        materials.routing(plan, {"extruder_variant_list": variants})

@pytest.mark.parametrize("model,width,start,end", [
    ("H2D", 350, 25, 325), ("H2D Pro", 350, 25, 325), ("H2C", 330, 25, 325), ("X2D", 256, 20.5, 256)
])
def test_nozzle_margins(model, width, start, end):
    machine = dict(printer_model="Bambu Lab " + model, extruder_printable_area=[
        f"0x0,{end}x0,{end}x320,0x320", f"{start}x0,{width}x0,{width}x320,{start}x320"])
    assert materials.nozzle_margins(machine, width) == {"left_only_mm": start, "right_only_mm": width-end}
    for excluded in ("P3C", "H3C"):
        assert not materials.nozzle_margins(dict(machine, printer_model=excluded), width)
    assert not materials.nozzle_margins(dict(machine, extruder_printable_area=["bad", ""]), width)


def test_inherited_bed_size_and_limits(tmp_path, monkeypatch):
    folder = tmp_path / "machine"
    folder.mkdir()
    parent = dict(name="Base", type="machine", instantiation="false", extruder_max_nozzle_count=["9"],
                  printable_area=["0x0","330x0","330x320","0x320"])
    (folder / "Base.json").write_text(json.dumps(parent))
    (folder / "Default.json").write_text(json.dumps({"inherits": "Base"}))
    name = "Bambu Lab H3C 0.6 nozzle"
    path = folder / (name + ".json")
    path.write_text(json.dumps(dict(name=name, type="machine", instantiation="true", inherits="Default")))
    monkeypatch.setattr(app, "BAMBUSTUDIO_PROFILE_ROOT", "")
    assert app._collect_printer_profile_bed_sizes(str(tmp_path))[name] == {"width_mm":330, "depth_mm":320}
    assert materials.machine_settings(path, app._read_profile_json_payload)["extruder_max_nozzle_count"] == ["9"]
    (folder / "Default.json").write_text(json.dumps({"inherits": name}))
    assert "printable_area" not in materials.machine_settings(path, app._read_profile_json_payload)


@pytest.mark.parametrize("model,limits,ext,heads,groups,counts", [
    ("H2D", [1,1], [2,1], None, [1,0], "1,1"),
    ("H2D", [1,1], [2,2,1], None, [1,1,0], "1,1"),
    ("H2D", [1,1], [1,1], None, [0,0], "1,1"),
    ("H2C", [1,6], [2,2,1,2], [19,17,1,19], [1,2,0,1], "1,2"),
])
def test_ams_order_is_independent_of_model_colors(model, limits, ext, heads, groups, counts):
    name = "Bambu Lab " + model
    machines = {"M": dict(model=name, limits=limits, diameter="0.4", processes=["P"], filaments=["PLA"])}
    rows = [dict(diameter="0.4", profile="PLA", color="#ffaa00") for _ in ext]
    request = dict(rows=rows, extruders=ext, hotends=heads, paint={"0": 2})
    def route():
        plan = materials.prepare(request, "M", machines, "PLA", "P", {})
        return materials.routing(plan, {"extruder_max_nozzle_count":limits})
    args, actual, used = route()
    assert actual == groups and used == ext
    assert "--extruder-nozzle-count="+counts in args
    if heads:
        request["hotends"][0] = 1
        with pytest.raises(ValueError):
            route()
    request["extruders"] = [True]*len(ext)
    with pytest.raises(ValueError):
        route()
