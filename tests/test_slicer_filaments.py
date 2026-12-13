"""Synthetic fixtures only. Private Studio data never belongs in the source tree."""
from contextlib import closing
import json
from types import SimpleNamespace

import pytest

import app
import filament_profiles as fp
import slice_materials as materials


PRINTER = "Bambu Lab H3C 0.4 nozzle"
STOCK = "QA Resin @BBL H3C"
CUSTOM = "My filament"


def write(folder, name, **values):
    path = folder / (name.replace("/", "-")+".json")
    path.write_text(json.dumps(dict(name=name, type="filament", **values)), encoding="utf-8")
    return path


@pytest.fixture
def library(tmp_path, monkeypatch):
    folder = tmp_path / "filament"
    folder.mkdir()
    monkeypatch.setattr(app, "DB_PATH", tmp_path/"qa.db")
    monkeypatch.setattr(app, "_resolve_bambustudio_executable", lambda: "studio")
    monkeypatch.setattr(app, "_find_bambu_profile_root", lambda exe: tmp_path)
    monkeypatch.setattr(app, "_read_bambustudio_profiles", lambda: dict(
        profile_root=str(tmp_path), printers=[PRINTER], filament_profiles=[STOCK]))
    monkeypatch.setattr(app, "_slice_machine_catalog", lambda data: {PRINTER:dict(filaments=[STOCK])})
    write(folder, "Support PLA/PETG", instantiation="false", filament_type=["PLA"],
          filament_vendor=["Test"], filament_diameter=["1.75"], filament_flow_ratio=["1"],
          filament_id="QA001", filament_extruder_variant=["Direct Drive Standard"],
          filament_start_gcode=["; Studio template"], filament_end_gcode=["; end"],
          nozzle_temperature_range_low=["190"], nozzle_temperature_range_high=["240"])
    write(folder, "fdm_filament_template_test", instantiation="false",
          filament_extruder_variant=["Direct Drive Standard", "Direct Drive High Flow"],
          nozzle_temperature=["205","220"], filament_max_volumetric_speed=["15","29"])
    write(folder, STOCK, instantiation="true", inherits="Support PLA/PETG",
          include=["fdm_filament_template_test"], compatible_printers=[PRINTER],
          nozzle_temperature=["215","230"], nozzle_temperature_initial_layer=["210","230"])
    with closing(app.get_conn()) as db:
        db.executescript("""
            CREATE TABLE user_filaments(user_id INTEGER, name TEXT, payload TEXT, revision TEXT,
                                         PRIMARY KEY(user_id,name));
        """)
        yield fp.Library(app, db, 1)


def test_stock_inheritance_and_user_isolation(library):
    initial = library.handle(dict(action="get", source=STOCK))
    assert initial["profile"]["variants"] == ["Direct Drive Standard","Direct Drive High Flow"]
    assert initial["values"]["nozzle_temperature"] == ["215","230"]
    assert initial["values"]["filament_max_volumetric_speed"] == ["15","29"]
    assert not initial["values"].keys() & fp.SCRIPTS
    with pytest.raises(ValueError):
        library.handle(dict(action="save", source=STOCK, name=STOCK, values={}))
    with pytest.raises(ValueError):
        library.handle(dict(action="delete", source=STOCK))
    library.handle(dict(action="save", source=STOCK, name=CUSTOM,
                        values=dict(filament_flow_ratio=["0.99","0.97"], default_filament_colour=["#abc123"])))
    db = library.db
    mine = fp.list_profiles(db, 1)
    assert len(mine)==1 and mine[0]["color"]=="#abc123"
    assert fp.list_profiles(db, 2)==[]
    other = fp.Library(app, db, 2)
    with pytest.raises(ValueError):
        other.handle(dict(action="get", source=CUSTOM))
    assert fp.snapshot(db, 2, CUSTOM, None)=={}
    other.handle(dict(action="save", source=STOCK, name=CUSTOM, values={}))
    assert fp.snapshot(db, 2, CUSTOM, None)[CUSTOM]["filament_flow_ratio"] == ["1"]
    job = fp.snapshot(db, 1, STOCK, dict(rows=[dict(profile=CUSTOM)]))
    assert set(job) == {CUSTOM}
    revision = mine[0]["revision"]
    library.handle(dict(action="save", source=CUSTOM, name=CUSTOM, revision=revision,
                        values=dict(filament_flow_ratio=["1.01","1.02"])))
    with pytest.raises(ValueError, match="ændret"):
        library.handle(dict(action="delete", source=CUSTOM, revision=revision))
    library.handle(dict(action="delete", source=CUSTOM, revision=fp.list_profiles(db, 1)[0]["revision"]))
    assert fp.list_profiles(db, 1) == []
    assert len(fp.list_profiles(db, 2)) == 1
    assert job[CUSTOM]["filament_flow_ratio"] == ["0.99","0.97"]
    assert library.stock_preset(STOCK)["filament_flow_ratio"] == ["1"]


def test_import_chains_conflicts_and_preview(library):
    child = dict(name=CUSTOM, inherits="Parent", filament_cost=["170"], nozzle_temperature=["185","220"])
    parent = dict(name="Parent", inherits=STOCK, filament_cost=["130"], filament_vendor=["QA"])
    batch = dict(action="import",profiles=[child,parent])
    preview = library.handle(dict(batch, preview=True))
    assert preview["created"] == 2 and preview["warnings"] == 1
    assert not fp.list_profiles(library.db, 1)
    assert library.handle(batch) == preview
    assert library.handle(batch)["unchanged"] == 2
    assert library.lookup(CUSTOM)[0]["filament_vendor"] == ["QA"]
    parent["filament_vendor"] = ["Changed"]
    assert library.handle(batch)["conflicts"] == 2
    assert library.lookup(CUSTOM)[0]["filament_vendor"] == ["QA"]
    assert library.handle(dict(batch,replace=True))["updated"] == 2
    assert library.lookup(CUSTOM)[0]["filament_vendor"] == ["Changed"]
    assert library.lookup(CUSTOM)[0]["filament_cost"] == ["170"]
    with pytest.raises(ValueError, match="Cirkulær"):
        library.handle(dict(action="import",profiles=[dict(name=CUSTOM, inherits=CUSTOM)]))


@pytest.mark.parametrize("bad", [
    {"name":"../file"}, {"name":"x\nM42"}, {"inherits":"missing"},
    {"filament_type":["PLA\n;M42"]}, {"machine_start_gcode":["G28"]}, {"post_process":"file"},
    {"filament_start_gcode":["not in Studio"]}, {"filament_end_gcode":[42]},
    {"include":["../machine"]}, {"compatible_printers":["unknown"]},
    {"compatible_printers_condition":"1"}, {"filament_flow_ratio":["NaN"]},
    {"filament_cost":["-1"]}, {"nozzle_temperature":["222","999"]},
    {"fan_max_speed":["9999"]}, {"filament_z_hop_types":["wrong"]},
    {"filament_extruder_variant":["fake"]}, {"filament_printable":["0"]},
    {"filament_density":[True]}, {"filament_notes":"x\nG28"},
])
def test_bad_import_rejected(library, bad):
    preset = dict(name=CUSTOM, inherits=STOCK)
    preset.update(bad)
    with pytest.raises(ValueError):
        library.handle(dict(action="import", profiles=[preset]))
    assert not fp.list_profiles(library.db, 1)


def test_atomic_api_permissions_and_rollback(library, monkeypatch):
    endpoint = app.app.view_functions["user_filaments"].__wrapped__
    body = dict(action="import",profiles=[dict(name=CUSTOM, inherits=STOCK),
                dict(name="Bad", inherits=STOCK, nozzle_temperature=["-80"])])
    with app.app.test_request_context(method="POST", json=body):
        monkeypatch.setattr(fp,"current_user",SimpleNamespace(is_admin=False,id=1))
        assert app.app.make_response(endpoint()).status_code==403
        monkeypatch.setattr(fp,"current_user",SimpleNamespace(is_admin=True,id=1))
        assert app.app.make_response(endpoint()).status_code==400
    assert fp.list_profiles(library.db, 1)==[]


def test_nozzle_masks_and_volumes():
    assert materials.printable_mask({"filament_printable":["2"]}) == 2
    assert materials.printable_mask({"filament_extruder_compatibility":["8"]}) == 1
    assert materials.printable_mask({"filament_extruder_compatibility":["16"]}) == 3
    machine = dict(extruder_max_nozzle_count=["1","1"],
                   extruder_variant_list=["Direct Drive Standard,Direct Drive E3D High Flow",
                                          "Direct Drive Standard,Direct Drive TPU High Flow"])
    for side, flow, number in ((1,"e3d_high_flow",5), (2,"tpu_high_flow",3)):
        flags = materials.single_flow_args(machine,["e3d_high_flow","tpu_high_flow"],side)
        assert f"--filament-volume-map={number}" in flags
        assert materials.FLOW_IDS[str(number)] == flow
    with pytest.raises(ValueError):
        materials.require_variant(dict(filament_extruder_variant=["Direct Drive TPU285"]), "standard")
    with pytest.raises(ValueError):
        materials.single_flow_args(machine,["tpu_high_flow","standard"],1)
