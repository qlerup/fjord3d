import io
import zipfile
from unittest.mock import patch

import pytest
import trimesh

import bambu_lan as lan
import slice_geometry
import slice_objects


def test_multiplate_instances(tmp_path):
    path = tmp_path / "model.3mf"
    slice_geometry.painted_project(trimesh.creation.box(), {}, 1, path)
    with zipfile.ZipFile(path) as z:
        model = z.read("3D/3dmodel.model").decode()
    from xml.etree import ElementTree as ET
    root = ET.fromstring(model)
    build = root.find("{*}build")
    item = build.find("{*}item")
    ET.SubElement(build, item.tag, objectid=item.get("objectid"), transform="1 0 0 0 1 0 0 0 1 100 0 0")
    groups = "".join(f'<plate><metadata key="plater_name" value="P{i}"/><model_instance>'
                     f'<metadata key="object_id" value="{item.get("objectid")}"/>'
                     f'<metadata key="instance_id" value="{i}"/></model_instance></plate>' for i in [1, 0])
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", ET.tostring(root))
        z.writestr("Metadata/model_settings.config", "<config>"+groups+"</config>")
    assert [g["name"] for g in slice_geometry.plates(path)] == ["P1","P0"]
    first = slice_geometry.project_mesh(path)
    second = slice_geometry.project_mesh(path, plate=2)
    assert first.centroid[0] - second.centroid[0] == pytest.approx(100)
    assert len(first.faces) == len(second.faces) == 12
    with pytest.raises(ValueError):
        slice_geometry.project_mesh(path, plate=3)


def test_manual_bounds(tmp_path):
    path = tmp_path / "model.stl"
    trimesh.creation.box(extents=[10, 10, 10]).export(path)
    item = dict(file_id=1, filament=1, path="untrusted")
    plan = slice_objects.prepare(dict(manual=True, objects=[item,item]), 1)
    assert "path" not in plan["objects"][0]
    plan["objects"][1]["path"] = str(path)
    with pytest.raises(ValueError, match="overlap"):
        slice_objects.assembly(plan, path, tmp_path, (100,100))
    plan["objects"][1]["x"] = 48
    with pytest.raises(ValueError, match="uden for"):
        slice_objects.assembly(plan, path, tmp_path, (100,100))


def snapshot():
    tray = dict(tray_type="PLA", tray_color="AA00BBFF", tray_info_idx="GFA00")
    return lan.status(dict(gcode_state="IDLE", ams=dict(tray_exist_bits="2", ams=[
        dict(id="0", tray=[dict(id="0", **tray), dict(id="1", **tray)])])))


printer = dict(model="Bambu Lab H3C")
plate = dict(model=printer["model"], md5="abc", materials=[dict(material="PLA", color="#AA00BB", code="GFA00")])


def test_ams_mapping():
    slots = snapshot()["slots"]
    assert len(slots) == 1
    assert lan.mapping(plate, slots) == [[0,1]]
    assert lan.mapping(plate, slots + [dict(slots[0],slot=2)]) == [None]
    with pytest.raises(ValueError):
        lan.mapping(plate, slots, [[0,0]])
    with pytest.raises(ValueError):
        lan.mapping(plate, [dict(slots[0],material="ABS")], [[0,1]])


@pytest.mark.parametrize("ip", ["127.0.0.1","169.254.169.254","example.com","8.8.8.8"])
def test_private_printer(ip):
    with pytest.raises(ValueError):
        lan.address(ip)


@pytest.mark.parametrize("state", ["RUNNING","PAUSE","FAILED",None])
def test_busy(state):
    with patch.object(lan,"exchange",return_value=dict(snapshot(),state=state)), patch.object(lan,"upload") as upload:
        with pytest.raises(ValueError):
            lan.send(printer, io.BytesIO(), plate, [[0,1]])
        upload.assert_not_called()


def test_job_rechecked():
    with patch.object(lan,"exchange",side_effect=[snapshot(),dict(snapshot(),state="RUNNING")]) as mqtt, patch.object(lan,"upload"):
        with pytest.raises(ValueError):
            lan.send(printer, io.BytesIO(), plate, [[0,1]])
        assert mqtt.call_count == 2


def test_job_accepted_once():
    with patch.object(lan,"exchange",side_effect=[snapshot(),snapshot(),{"accepted":True}]) as mqtt, patch.object(lan,"upload") as upload:
        assert lan.send(printer, io.BytesIO(), plate, [[0,1]])["accepted"]
        upload.assert_called_once()
        job = mqtt.call_args.args[1]
        assert job["ams_mapping"] == [1] and job["ams_mapping2"] == [dict(ams_id=0,slot_id=1)]
        assert job["command"] == "project_file" and job["url"].endswith(".gcode.3mf")

def test_replaced_spool():
    with patch.object(lan,"exchange",return_value=snapshot()), patch.object(lan,"upload") as upload:
        with pytest.raises(ValueError, match="AMS-indholdet"):
            lan.send(printer, io.BytesIO(), plate, [[0,1]], [dict(snapshot()["slots"][0], color="#123456")])
        upload.assert_not_called()
