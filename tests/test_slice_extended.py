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


@pytest.mark.parametrize("subtype", ["modifier_part", "negative_part", "support_enforcer", "invalid"])
def test_selected_plate_does_not_turn_modifiers_into_solids(tmp_path, subtype):
    source = tmp_path / "source.3mf"
    slice_geometry.painted_project(trimesh.creation.box(), {}, 1, source)
    with zipfile.ZipFile(source) as z:
        child = z.read("3D/3dmodel.model").decode()
    child = child.replace(' paint_color="4"', "")
    with zipfile.ZipFile(source, "w") as z:
        z.writestr("3D/Objects/part.model", child)
        z.writestr("3D/3dmodel.model", """<model xmlns:p="project">
            <resources><object id="2"><components><component p:path="Objects/part.model" objectid="1"/>
            </components></object><object id="3"><components><component p:path="Objects/part.model" objectid="1"/>
            </components></object></resources><build><item objectid="2"/><item objectid="3"/></build></model>""")
        z.writestr("Metadata/model_settings.config", f"""<config>
            <object id="2"><metadata key="extruder" value="4"/><part id="1" subtype="normal_part">
                <metadata key="extruder" value="2"/></part></object>
            <object id="3"><part id="1" subtype="{subtype}"/></object>
            <plate><model_instance><metadata key="object_id" value="2"/></model_instance></plate>
            <plate><model_instance><metadata key="object_id" value="3"/></model_instance></plate></config>""")
    paint = {}
    mesh = slice_geometry.project_mesh(source, paint, 1)
    assert len(mesh.faces) == 12 and paint == {str(i): 2 for i in range(12)}
    with pytest.raises(slice_geometry.ProjectError, match="modifikatorer"):
        slice_geometry.project_mesh(source, plate=2)


def sockets_project(path, *, component=2, paint=False):
    """Two copies share the same source. Only the first has a through hole."""
    volumes = []
    for i, size in enumerate(([20, 12, 10], [6, 4, 14]), 1):
        slice_geometry.painted_project(trimesh.creation.box(extents=size), {}, 1, path)
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("3D/3dmodel.model").decode()
        if not paint:
            xml = xml.replace(' paint_color="4"', "")
        volumes.append(xml.replace('id="1"', f'id="{i}"'))
    with zipfile.ZipFile(path, "w") as archive:
        for i, xml in enumerate(volumes, 1):
            archive.writestr(f"3D/{i}.model", xml)
        archive.writestr("3D/3dmodel.model", f"""<model xmlns:p="project"><resources>
            <object id="10"><components>
            <component p:path="2.model" objectid="{component}" transform="1 0 0 0 1 0 0 0 1 4 -2 0"/>
            <component p:path="1.model" objectid="1"/></components></object>
            <object id="11"><components><component p:path="1.model" objectid="1"/></components></object>
            </resources><build><item objectid="10" transform="1 0 0 0 1 0 0 0 1 25 40 5"/>
            <item objectid="11" transform="1 0 0 0 1 0 0 0 1 70 40 5"/></build></model>""")
        archive.writestr("Metadata/model_settings.config", """<config><object id="10">
            <part id="1" subtype="normal_part"><metadata key="name" value="Socket"/>
            <metadata key="extruder" value="2"/></part><part id="2" subtype="negative_part"/></object>
            <object id="11"><part id="1"><metadata key="extruder" value="3"/></part></object></config>""")


def test_sockets_are_subtracted_before_placement_and_keep_other_instances_intact(tmp_path):
    source = tmp_path / "sockets.3mf"
    sockets_project(source)
    structure, paint = [], {}
    mesh = slice_geometry.project_mesh(source, structure=structure, paint=paint)
    preview = slice_geometry.project_mesh(source, compact=True)
    assert mesh.is_volume and mesh.volume == pytest.approx(2160 + 2400)
    assert mesh.center_mass[:2] == pytest.approx([(25*2160 - 4*240 + 70*2400)/4560, 40 + 2*240/4560])
    assert (mesh.triangles == preview.triangles).all()
    n, m = mesh.metadata["volume_counts"]
    assert structure[0]["parts"] == ["Socket"] and structure[0]["ranges"] == [[0, 0, n]]
    assert structure[1]["ranges"] == [[1, n, 12]] and m == 12
    assert paint == {str(i): 2 if i < n else 3 for i in range(n + m)}


def test_ambiguous_cutters_and_face_paint_are_never_silently_applied(tmp_path):
    source = tmp_path / "sockets.3mf"
    sockets_project(source, component=1)
    with pytest.raises(slice_geometry.ProjectError, match="modifikatorer"):
        slice_geometry.project_mesh(source, compact=True)
    sockets_project(source, paint=True)
    with pytest.raises(slice_geometry.ProjectError, match="malede modeller"):
        slice_geometry.project_mesh(source, paint={})


def test_sockets_near_an_edge_have_no_zero_area_stl_faces(tmp_path):
    import numpy as np
    import slice_stl

    solid = trimesh.creation.box(extents=[20, 10, 10]).apply_translation([150, 80, 5])
    socket = trimesh.creation.box(extents=[4, 4, 14]).apply_translation([157.999999, 80, 5])
    model = slice_geometry._subtract_negative_parts([solid, socket], 1000)
    assert model.is_volume and model.volume == pytest.approx(1840)
    path = tmp_path / "socket.stl"
    slice_stl.write_binary(model, path)
    triangles = np.concatenate(list(slice_stl.triangles(path, 1000)))
    assert len(triangles) == len(model.faces)
    a, b, c = np.moveaxis(triangles, 1, 0)
    assert np.all(np.linalg.norm(np.cross(b - a, c - a), axis=1) > 0)


def test_incomplete_3mf_palette_is_never_silently_substituted(tmp_path):
    import app

    source = tmp_path / "colors.3mf"
    slice_geometry.painted_project(trimesh.creation.box(), {"0": 3, "5": 3}, 3, source)
    machine = dict(model="Test", diameter="0.4", filaments=["PLA"], capacity=3)
    raw = dict(filament_settings_id=["PLA", "unavailable", "PLA"],
               filament_colour=["#ff0000", "#00ff00", "#0000ff"])
    _, rows, paint, roles = app._studio_plate_materials(source, 1, raw, {"M": machine}, machine)
    assert [r["color"] for r in rows] == ["#ff0000", "#0000ff"]
    assert paint == {"0": 2, "5": 2} and not roles
    raw["filament_settings_id"][2] = "unknown"
    with pytest.raises(slice_geometry.ProjectError, match="F3"):
        app._studio_plate_materials(source, 1, raw, {"M": machine}, machine)


def test_solid_and_sparse_infill_survive_3mf_import(tmp_path):
    import app

    source = tmp_path / "roles.3mf"
    slice_geometry.painted_project(trimesh.creation.box(), {}, 1, source)
    machine = dict(model="Test", diameter="0.4", filaments=["PLA"], capacity=3)
    raw = dict(filament_settings_id=["PLA", "PLA"], filament_colour=["#ff0000", "#00ff00"],
               wall_filament="1", sparse_infill_filament=2, solid_infill_filament="2")
    _, rows, paint, roles = app._studio_plate_materials(source, 1, raw, {"M": machine}, machine)
    assert len(rows) == 2 and not paint
    assert roles["wall_filament"] == roles["support_filament"] == 1
    assert roles["sparse_infill_filament"] == roles["solid_infill_filament"] == 2


@pytest.mark.parametrize("embedded", [False, True])
def test_3mf_renders_first_populated_plate_even_with_dark_preview(tmp_path, monkeypatch, embedded):
    import app
    from PIL import Image

    source = tmp_path / "part.3mf"
    slice_geometry.painted_project(trimesh.creation.box(extents=[16, 12, 4]), {}, 1, source)
    with zipfile.ZipFile(source, "a") as z:
        z.writestr("Metadata/model_settings.config", """<config><plate/><plate><model_instance>
            <metadata key="object_id" value="1"/></model_instance></plate></config>""")
        if embedded:
            dark = io.BytesIO()
            Image.new("RGB", (170, 170), "#101720").save(dark, "PNG")
            z.writestr("Metadata/thumbnail.png", dark.getvalue())
    # Explicit plate selection when slicing must still reject the empty plate.
    with pytest.raises(ValueError, match="printbare"):
        slice_geometry.project_mesh(source, plate=1)
    monkeypatch.setattr(app, "file_disk_path", lambda row: source)
    monkeypatch.setattr(app, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app, "THUMBS_DIR", tmp_path / "thumbs")
    monkeypatch.setattr(app, "PREVIEW_MODELS_DIR", tmp_path / "previews")
    row = {"ext": ".3mf", "id": 22}
    blocks = list(app.thumbnail_sources.project(source))
    assert sum(map(len, blocks)) == 12
    if app._turntable_available():
        rel, warning = app._generate_thumbnail_file(row)
        assert not warning
        assert app.thumbnail_mesh.current_turntable(app.THUMBS_DIR / rel)
        with Image.open(app.THUMBS_DIR / rel) as image:
            assert image.format == "PNG" and image.getbbox()
            assert image.width == image.height and image.width > 90
            assert image.convert("RGBA").getpixel((0, 0))[3] == 0
            assert image.convert("RGBA").getpixel((image.width//2, image.height//2))[3] > 0
    assert app._ensure_preview_glb_for_row(row).read_bytes().startswith(b"glTF")


def test_3mf_image_only_fallback_keeps_transparent_margins(tmp_path):
    import app
    from PIL import Image

    source = tmp_path / "sliced.3mf"
    preview = io.BytesIO()
    Image.new("RGBA", (150, 90), "#428fbf").save(preview, "PNG")
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Metadata/thumbnail.png", preview.getvalue())
    output = tmp_path / "fallback.png"
    assert app._write_3mf_embedded_thumbnail(source, output, size_px=120)
    with Image.open(output) as image:
        assert image.getpixel((0, 0))[3] == 0
        assert image.getpixel((60, 60)) == (66, 143, 191, 255)


def test_3mf_fallback_skips_empty_plates(tmp_path):
    import app
    from PIL import Image

    source = tmp_path / "large.3mf"
    output = tmp_path / "fallback.png"
    empty = io.BytesIO()
    Image.new("RGBA", (128, 128), (250, 250, 250, 0)).save(empty, "PNG")
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Metadata/plate_1.png", empty.getvalue())
        archive.writestr("Metadata/plate_1_small.png", empty.getvalue())
    assert not app._write_3mf_embedded_thumbnail(source, output, size_px=120)
    assert not output.exists()
    second = Image.new("RGBA", (128, 128))
    second.paste("#428fbf", (10, 4, 26, 36))
    preview = io.BytesIO()
    second.save(preview, "PNG")
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("Metadata/plate_2.png", preview.getvalue())
    assert app._write_3mf_embedded_thumbnail(source, output, size_px=120)
    with Image.open(output) as image:
        assert image.getpixel((60, 60)) == (66, 143, 191, 255)
        assert image.getbbox() == (36, 13, 83, 107)


def test_first_frame_reuse_requires_matching_vertices_and_size(monkeypatch, tmp_path):
    import app
    import numpy as np
    from PIL import Image
    from types import SimpleNamespace

    draws = []

    def capture(args, **kwargs):
        draws.append((len(kwargs["input"]), int(args[-1])))
        output = io.BytesIO()
        Image.new("RGBA", (int(args[-1]),) * 2, "#428fbf").save(output, "PNG")
        return SimpleNamespace(stdout=output.getvalue())

    monkeypatch.setattr(app.subprocess, "run", capture)
    monkeypatch.setattr(app, "_TURNTABLE_FRAMES", {})
    mesh = np.array([[[0., 0, 0], [1, 0, 0], [0, 1, 0]]])
    app._render_turntable_frame(mesh, tmp_path / "first.png", 120)
    app._render_turntable_frame(mesh.copy(), tmp_path / "again.png", 120)
    assert (tmp_path / "first.png").read_bytes() == (tmp_path / "again.png").read_bytes()
    app._render_turntable_frame(mesh, tmp_path / "large.png", 320)
    mesh[0, 1, 1] = 2.
    app._render_turntable_frame(mesh, tmp_path / "other.png", 120)
    assert draws == [(36, 240), (36, 640), (36, 240)]


def test_sliced_archive_uses_existing_plate_image(monkeypatch, tmp_path):
    import app
    from PIL import Image

    source = tmp_path / "export.gcode.3mf"
    preview = io.BytesIO()
    Image.new("RGBA", (128, 128), "#428fbf").save(preview, "PNG")
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Metadata/plate_1.png", preview.getvalue())
    monkeypatch.setattr(app, "file_disk_path", lambda row: source)
    monkeypatch.setattr(app, "_render_turntable_frame", lambda *a, **k: pytest.fail("unnecessary 3D render"))
    monkeypatch.setattr(app, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app, "THUMBS_DIR", tmp_path / "thumbs")
    rel, warning = app._generate_thumbnail_file({"id": 13, "ext": ".3mf"})
    assert not warning
    assert not app.thumbnail_mesh.current_turntable(app.THUMBS_DIR / rel)
    with Image.open(app.THUMBS_DIR / rel) as image:
        assert image.getpixel((image.width//2, image.height//2)) == (66, 143, 191, 255)


def test_independent_3mf_component_under_a_transformed_parent(tmp_path):
    import numpy as np

    source = tmp_path / "components.3mf"
    slice_geometry.painted_project(trimesh.creation.box(extents=[16, 8, 4]), {}, 1, source)
    with zipfile.ZipFile(source) as z:
        mesh = z.read("3D/3dmodel.model").decode().split("</object>")[0]
    project = mesh + '</object><object id="2" type="model"><components>' + "".join(
        f'<component objectid="1" transform="1 0 0 0 1 0 0 0 1 {x} 0 0"/>' for x in (-35, 35)
    ) + '</components></object></resources><build><item objectid="2"/></build></model>'
    with zipfile.ZipFile(source, "w") as z:
        z.writestr("3D/3dmodel.model", project)

    structure = []
    raw = slice_geometry.project_mesh(source, structure=structure)
    assert structure[0]["ranges"] == [[0, 0, 12], [1, 12, 12]]
    params = slice_geometry.transform(dict(sx=125, z=2))
    original = raw.copy()
    slice_geometry.arrange(original, params, [0, 0, 90], (256, 256))
    shift = [1, 0, 0, 4, 0, 1, 0, 7, 0, 0, 1, 3]
    change = slice_geometry.transform({**params, "edits": [dict(part=1, matrix=shift)], "volume_counts": [1]})
    assert "volume_counts" not in change
    # Cover both source paths: working directly with the project and after the
    # server stages the same faces in the temporary STL used by Studio.
    staged = tmp_path / "converted.stl"
    raw.export(staged)
    for model in (raw.copy(), slice_geometry.load(staged)):
        if not model.metadata.get("volume_counts"):
            change["volume_counts"] = raw.metadata["volume_counts"]
        slice_geometry.arrange(model, change, [0, 0, 90], (256, 256))
        assert np.allclose(model.triangles[:12], original.triangles[:12])
        assert np.allclose(model.triangles[12:], original.triangles[12:]+[-7, 5, 3])
    change["edits"][0]["part"] = 2
    with pytest.raises(ValueError, match="findes ikke"):
        slice_geometry.arrange(raw.copy(), change, [0, 0, 0], (256, 256))
    for matrix in ([0]*12, [1]*11, [float("nan")]*12, [float("inf")]*12):
        with pytest.raises(ValueError):
            slice_geometry.transform({"edits": [dict(part=1, matrix=matrix)]})
    for translation in ((0, 0, -4), (250, 0, 0)):
        shift[3::4] = translation
        invalid = slice_geometry.transform({"edits": [dict(part=0, matrix=shift)]})
        with pytest.raises(ValueError, match="under den"):
            slice_geometry.arrange(raw.copy(), invalid, [0, 0, 0], (256, 256))
