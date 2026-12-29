"""Round-trip real geometry, editable plates and Studio painting without a printer."""
from contextlib import closing
import io
import json
from pathlib import Path
import tempfile
import time
import zipfile

import numpy as np
import pytest
import trimesh

import slice_geometry as geometry
import slice_draft_3mf
import slice_drafts
import slice_objects
import slice_multi_support
import slice_paint as paint
import slice_project as project


PRINTER = "Bambu Lab H2D 0.4 nozzle"
CATALOG = {PRINTER: dict(model="Bambu Lab H2D", limits=[1, 1], diameter="0.4",
                         processes=["Draft"], filaments=["PLA"])}
BEDS = {PRINTER: dict(width_mm=350, depth_mm=320)}
INFO = {"PLA": dict(material="PLA", filament_id="GFA00")}
ROWS = [dict(profile="PLA", diameter="0.4", color=c, source={"serial": "PRIVATE"})
        for c in ("#ff0022", "#0055aa")]
FIRST = dict(name="Test & blå <1>", file_id=27, geometry=dict(x=24, sx=-150), rotation=dict(z=90),
             paint={"1": 2, "3": "84483", "11": "848844833"})
PLATE = dict(printer=PRINTER, process="Draft", rows=ROWS, models=[FIRST], mode="paint",
             settings=dict(wall_loops=3, post_process="PRIVATE", machine_start_gcode="PRIVATE"))


def write(tmp_path, plates):
    items = project.prepare(plates, CATALOG, BEDS, INFO)
    for plate in items:
        for obj in plate["models"]:
            path = tmp_path / f"PRIVATE-{obj['file_id']}.stl"
            size = 10 if obj["file_id"] == 27 else 5
            trimesh.creation.box(extents=[size, 12, 4]).apply_translation([10, -5, 1]).export(path)
            obj["path"] = str(path)
    path = tmp_path / "test.3mf"
    project.export(items, path)
    for original in tmp_path.glob("PRIVATE-*"):
        original.unlink()
    return path


def test_support_project(tmp_path):
    supports = [dict(type="tree(manual)", faces={"1": 2, "2": 3, "5": "48483"})]
    path = write(tmp_path, [dict(PLATE, supports=supports, multi_support=True, support_enabled=True)])
    plate, = project.manifest(path)
    assert plate["supports"] == supports and plate["multi_support"] and plate["support_enabled"]
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("3D/3dmodel.model")
        assert b'paint_color="8" paint_supports="4"' in xml
        assert b'paint_supports="8"' in xml and b'paint_supports="04043"' in xml
        assert b'key="support_type" value="tree(manual)"' in archive.read("Metadata/model_settings.config")


def test_mixed_support_detail_roundtrip_and_native_masks(tmp_path):
    # All four states on one triangle: Normal, Tree, Block and Erase.
    layer = dict(type="tree(manual)", typed=True, faces={"3": "81C0C43", "4": 4, "6": 2})
    path = write(tmp_path, [dict(PLATE, supports=[layer], multi_support=True, support_enabled=True)])
    plate, = project.manifest(path)
    assert plate["supports"] == [layer]
    primary, secondary = paint.split_supports(plate["supports"])
    assert primary == [dict(type="tree(manual)", faces={"3": "0C80C43", "4": 2, "6": 3})]
    assert secondary == [dict(type="normal(manual)", faces={"3": "80C0C43", "4": 3, "6": 2})]
    assert paint.split_supports([dict(layer, faces={"0": 4})]) == ([dict(type="tree(manual)", faces={"0": 2})], None)
    legacy = [dict(type="tree(auto)", faces={"0": 2})]
    assert paint.split_supports(legacy) == (legacy, None)


def test_native_support_layers(tmp_path):
    def layer(x, z=.2):
        x *= 10_000
        end = x + 1_000_000
        points = [x+20000, 500000, end-20000, 500000]
        path = dict(width=.4, role=14, polyline=dict(points=points, arc_fitting=[]))
        return dict(height=.2, print_z=z, layer_id=0, interface_id=0,
                    support_islands=[dict(contour=[x,0,end,0,end,1000000,x,1000000], holes=[])],
                    support_fills=dict(entities=[dict(entity_type="path", paths=[path])]))
    for folder, x in (("normal", 0), ("tree", 150)):
        (tmp_path/folder).mkdir()
        data = dict(layers=[{"model": 1}], name="Fjord3D-1", support_layers=[layer(x)])
        (tmp_path/folder/"obj_8_1_100.json").write_text(json.dumps(data))
    slice_multi_support._combine(tmp_path/"tree", tmp_path/"normal", {"Fjord3D-1"})
    combined = json.loads((tmp_path/"tree"/"obj_8_1_100.json").read_text())
    assert combined["layers"] == [{"model": 1}]
    row, = combined["support_layers"]
    assert row["support_fills"]["entities"] == [layer(x)["support_fills"]["entities"][0] for x in (150, 0)]
    assert len(row["support_islands"]) == 2
    with pytest.raises(ValueError, match="overlapper"):
        slice_multi_support.merge_layers([layer(0)], [layer(0)])
    with pytest.raises(ValueError):
        slice_multi_support.merge_layers([layer(0)], [layer(150, .3)])
    with pytest.raises(ValueError):
        slice_multi_support.merge_layers([], [layer(150)])


def test_tree_branch_tip_with_tiny_fold():
    # A narrow, reversed segment on the branch at Z=49.4 mm. Keep the
    # winding of the surrounding contour when removing the crossing.
    def mask(contour):
        return slice_multi_support._islands(dict(
            support_islands=[dict(contour=contour, holes=[])],
            support_fills=dict(entities=[])))

    folded = [0,0, 100000,0, 115551,32714, 111884,25000,
              119409,40829, 125000,100000, 0,100000]
    shape = mask(folded)
    assert shape.is_valid and shape.area > 1e10
    # A real bow tie is ambiguous and must still fail closed.
    with pytest.raises(ValueError):
        mask([0,0, 100000,100000, 0,100000, 100000,0])


def test_tree_through_middle_of_normal_support():
    # 2 mm tree in a 10 mm square. A single normal extrusion goes through
    # the centre. The two remaining pieces must be independent travel targets.
    def layer(radius, y):
        r = radius * 100000
        polyline = dict(points=[-r, y, r, y], arc_fitting=[{"path_type": 2}])
        path = dict(width=.4, mm3_per_mm=.07, role=14, polyline=polyline)
        group = dict(entity_type="collection", no_sort=True,
                     entities=[dict(entity_type="path", paths=[path])])
        return dict(height=.2, print_z=.2, layer_id=0, interface_id=0,
                    support_islands=[dict(contour=[-r,-r,r,-r,r,r,-r,r], holes=[])],
                    support_fills=dict(entities=[group]))

    tree, normal = layer(1, 0), layer(5, 0)
    row, = slice_multi_support.merge_layers([tree], [normal])
    trunk, surround = row["support_islands"]
    assert trunk == tree["support_islands"][0]
    assert len(surround["holes"]) == 1
    original, cut = row["support_fills"]["entities"]
    assert original == tree["support_fills"]["entities"][0]
    assert cut["no_sort"] and len(cut["entities"]) == 2
    left, right = [e["paths"][0] for e in cut["entities"]]
    assert left["polyline"]["points"][2] <= -160000
    assert right["polyline"]["points"][0] >= 160000
    for part in (left, right):
        assert part["mm3_per_mm"] == .07 and part["role"] == 14
        assert part["polyline"]["arc_fitting"] == [dict(start_index=0, end_index=1, path_type=1)]
    assert len(normal["support_fills"]["entities"][0]["entities"]) == 1


def test_support_objects(tmp_path):
    boxes = [trimesh.creation.box().apply_translation([x, 5, .5]) for x in (4, 8)]
    mesh = trimesh.util.concatenate(boxes)
    mesh.metadata.update(part_counts=[12, 12], part_bounds=[b.bounds for b in boxes])
    layers = [dict(type="tree(manual)", faces={"1": 2}), dict(type="normal(auto)", faces={"1": 3})]
    path = tmp_path / "objects.3mf"
    geometry.painted_project(mesh, {}, 1, path, [{}], layers)
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("3D/3dmodel.model")
        assert xml.count(b"<object ") == 2 and xml.count(b"<item ") == 2
        assert xml.index(b'paint_supports="4"') < xml.index(b'</object>') < xml.index(b'paint_supports="8"')
        config = archive.read("Metadata/model_settings.config")
        assert config.index(b'tree(manual)') < config.index(b'</object>') < config.index(b'normal(auto)')
    for invalid in [[], [{}], [dict(type="invalid")], [dict(type="tree(auto)", faces={"1": 4})]]:
        with pytest.raises(ValueError):
            paint.support_layers(invalid, 1)
    layers[0]["faces"] = {"12": 2}
    with pytest.raises(ValueError):
        geometry.painted_project(mesh, {}, 1, path, [{}], layers)


def test_plate_names_round_trip_in_manifest_and_studio_metadata(tmp_path):
    name = "Låg & hængsler <2>"
    path = write(tmp_path, [dict(PLATE, name="  "+name+"  "), dict(PLATE, models=[], name="Ekstra"), PLATE])
    assert [plate.get("name") for plate in project.manifest(path)] == [name, "Ekstra", None]
    assert [plate["name"] for plate in geometry.plates(path)] == [name, "Ekstra", "Plade 3"]
    for invalid in ["a" * 61, "linje\nskift", [], 13]:
        with pytest.raises(ValueError):
            project.prepare([dict(PLATE, name=invalid)], CATALOG, BEDS, INFO)


def test_large_editor_archive_reuses_objects_and_invalidates_on_replace(tmp_path, monkeypatch):
    # A model partition can occupy more than 36 small build plates. Exercise
    # the complete editor path with a real multi-object 3MF and local painting.
    def make(radius):
        items = project.prepare([PLATE]*37, CATALOG, BEDS, INFO)
        path = tmp_path / "source.stl"
        trimesh.creation.icosphere(subdivisions=3, radius=radius).export(path)
        for plate in items:
            plate["models"][0]["path"] = str(path)
        archive = tmp_path / "new.3mf"
        project.export(items, archive)
        return archive.replace(tmp_path / "large.3mf")

    reads = []
    read = geometry._read_model

    def trace(*args):
        reads.append(args[1])
        return read(*args)

    monkeypatch.setattr(geometry, "_read_model", trace)
    path = make(4)
    with zipfile.ZipFile(path) as archive:
        assert archive.getinfo("3D/3dmodel.model").file_size > 1_000_000
    for plate in (1, 37, 17):
        structure, colors = [], {}
        mesh = geometry.project_mesh(path, plate=plate, source_model=1, structure=structure, paint=colors)
        assert np.allclose(mesh.extents, [8]*3)
        assert colors and structure[0]["name"] == FIRST["name"]
    assert len(reads) == 1
    make(6)
    assert np.allclose(geometry.project_mesh(path, plate=37, source_model=1).extents, [12]*3)
    assert len(reads) == 2


def test_reopen_without_originals(tmp_path):
    other = dict(FIRST, file_id=48, name="Anden", geometry=dict(x=-24), paint={"4": 2})
    path = write(tmp_path, [dict(PLATE, models=[FIRST, other]), dict(PLATE, models=[]),
                            dict(PLATE, rows=ROWS[::-1])])
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        assert {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model",
                "Metadata/model_settings.config", "Metadata/project_settings.config"} < set(archive.namelist())
        assert not any(name.endswith(".gcode") for name in archive.namelist())
        assert all(b"PRIVATE" not in archive.read(name) for name in archive.namelist())
    saved = project.manifest(path)
    assert [len(p["models"]) for p in saved] == [2, 0, 1]
    assert [p["palette"] for p in saved] == [[1, 2], [1, 2], [2, 1]]
    assert saved[0]["settings"] == {"wall_loops": 3}
    assert saved[0]["models"][0]["name"] == FIRST["name"]
    assert saved[0]["models"][0]["geometry"]["sx"] == -150
    assert "file_id" not in saved[0]["models"][0]
    for page, model, item, size in [(1, 1, FIRST, 10), (1, 2, other, 5), (3, 1, FIRST, 10)]:
        colors = {}
        local = geometry.project_mesh(path, colors, page, source_model=model)
        assert np.allclose(local.extents, [size, 12, 4])
        assert np.allclose(local.bounds.mean(axis=0), [0, 0, 0])
        assert project.local_paint(path, page, colors, len(local.faces)) == item["paint"]
    full = geometry.project_mesh(path, plate=1)
    assert len(full.faces) == 24 and full.volume > 0
    assert np.allclose(full.bounds, [[145, 152.5, 0], [205, 167.5, 4]])
    # Independently read the 3MF core, without Fjord3D's manifest parser.
    scene = trimesh.load(str(path), force="scene")
    assert len(scene.graph.nodes_geometry) == 3
    assert np.allclose(scene.bounds[1], full.bounds[1])
    with pytest.raises(ValueError):
        geometry.project_mesh(path, plate=1, source_model=3)


@pytest.mark.parametrize("manual", [False, True])
def test_embedded_assembly(tmp_path, manual):
    layout = dict(manual=manual, objects=[
        dict(file_id=27, filament=1, x=-30, wall_loops=3, orient=True),
        dict(file_id=48, filament=2, x=30, scale=160, rotation=90, sparse_infill_density=23)])
    path = write(tmp_path, [dict(PLATE, models=[dict(FIRST, paint={})], layout=layout)])
    plate, = project.manifest(path)
    assembly = plate["assembly"]
    assert assembly["manual"] is manual
    assert assembly["primary"]["geometry"]["x"] == 24
    assert assembly["objects"][1]["sparse_infill_density"] == 23
    assert "file_id" not in json.dumps(assembly)
    faces = {}
    mesh = geometry.project_mesh(path, faces)
    assert faces == {str(i): 2 for i in range(12, 24)}
    assert len(mesh.faces) == 24 and mesh.volume > 0
    first, second = sorted(mesh.split(), key=lambda obj: obj.centroid[0])
    assert first.bounds[1, 0] < second.bounds[0, 0]
    assert np.allclose(second.extents, [19.2, 8, 6.4])
    if manual:
        assert np.allclose([first.centroid[0], second.centroid[0]], [145, 205])
    # Only the saved project is available when the assembly is sliced again.
    rows = [dict(item, file_id=123, source_plate=1, source_model=i)
            for i, item in enumerate(assembly["objects"], 1)]
    validated = slice_objects.prepare(dict(assembly, objects=rows), 2)
    validated["objects"][1]["path"] = str(path)
    primary = tmp_path / "local.stl"
    geometry.project_mesh(path, source_model=1).export(primary)
    result = slice_objects.assembly(validated, primary, tmp_path, (350, 320))
    second = json.loads(result.read_text())["plates"][0]["objects"][1]
    assert second["print_params"]["sparse_infill_density"] == "23%"
    assert np.allclose(trimesh.load(second["path"]).extents, [19.2, 8, 6.4])


def test_duplicate_colors_do_not_collapse_slots(tmp_path):
    path = write(tmp_path, [dict(PLATE, rows=[ROWS[0], ROWS[0]])])
    assert project.manifest(path)[0]["palette"] == [1, 2]


def test_unpainted_faces_inherit_roles(tmp_path):
    roles = dict(wall_filament=1, sparse_infill_filament=2, solid_infill_filament=2)
    path = write(tmp_path, [dict(PLATE, mode="roles", roles=roles, models=[dict(FIRST, paint={})])])
    assert project.manifest(path)[0]["roles"] == roles
    with zipfile.ZipFile(path) as archive:
        assert b"paint_color" not in archive.read("3D/3dmodel.model")
        assert b'key="solid_infill_filament" value="2"' in archive.read("Metadata/model_settings.config")


@pytest.mark.parametrize("painted", [False, True])
@pytest.mark.parametrize("external", [False, True])
def test_read_in_lib3mf(tmp_path, painted, external, monkeypatch):
    reader_lib = pytest.importorskip("lib3mf")
    obj = FIRST if painted else dict(FIRST, paint={})
    if external:
        monkeypatch.setattr(project, "INLINE_BYTES", 0)
    count = 2 if external else 1
    path = write(tmp_path, [dict(PLATE, models=[obj])]*count)
    model = reader_lib.get_wrapper().CreateModel()
    reader = model.QueryReader("3mf")
    # Studio requires an unqualified paint_color on painted triangles. Other
    # projects should also open in the 3MF Consortium's strict reader.
    reader.SetStrictModeActive(not painted)
    reader.ReadFromFile(str(path))
    assert model.GetMeshObjects().Count() == model.GetBuildItems().Count() == count
    assert model.GetBaseMaterialGroups().Count() >= 1
    if not painted:
        assert reader.GetWarningCount() == 0


def test_large_package_loads_only_the_selected_geometry(tmp_path, monkeypatch):
    monkeypatch.setattr(project, "INLINE_BYTES", 0)
    monkeypatch.setattr(geometry, "MAX_FACES", 12)
    path = write(tmp_path, [PLATE] * 3)
    with zipfile.ZipFile(path) as archive:
        models = [i for i in archive.infolist() if i.filename.startswith("3D/Objects/")]
        assert len(models) == 3
        links = archive.read("3D/_rels/3dmodel.model.rels")
        assert all(m.filename.encode() in links for m in models)
        limit = archive.getinfo("3D/3dmodel.model").file_size + max(m.file_size for m in models)
    monkeypatch.setattr(geometry, "MAX_MODEL_BYTES", limit)
    colors = {}
    mesh = geometry.project_mesh(path, colors, plate=3, source_model=1)
    assert len(mesh.faces) == 12 and project.local_paint(path, 3, colors, 12) == FIRST["paint"]
    assert geometry.project_mesh(path, plate=2, compact=True).is_volume
    monkeypatch.setattr(geometry, "MAX_MODEL_BYTES", limit - 128)
    with pytest.raises(ValueError, match="for stort"):
        geometry.project_mesh(path, plate=1, source_model=1)
    monkeypatch.setattr(geometry, "MAX_MODEL_BYTES", limit * 10)
    monkeypatch.setattr(geometry, "MAX_PLATE_FACES", 24)
    pair = dict(PLATE, models=[FIRST, dict(FIRST, geometry={"x": -24})])
    path = write(tmp_path, [pair])
    assert len(geometry.project_mesh(path, first_nonempty=True, compact=True).faces) == 24
    for model in (1, 2):
        assert len(geometry.project_mesh(path, source_model=model).faces) == 12
    with pytest.raises(ValueError, match="geometri"):
        geometry.project_mesh(path, compact=True)
    with pytest.raises(ValueError, match="geometri"):
        write(tmp_path, [dict(PLATE, models=[FIRST] * 3)])


def test_validate_paint_trees_and_offsets(tmp_path):
    for i in range(1, 19):
        assert paint.convert(paint.code(i)) == i
    for code in ("84483", "848844833", "8440C3"):
        flipped = paint.convert(code, mirror=True)
        assert paint.convert(flipped, mirror=True) == paint.convert(code)
    for invalid in ("", "8448", "0000F", "3", "44B", "4"*160001, "4"+"4443"*11, "8!3", "0C", 0, 3, True):
        with pytest.raises(ValueError):
            paint.convert(invalid, 2)
    with pytest.raises(ValueError):
        paint.validate([{"-1": 2}], 2)
    with pytest.raises(ValueError):
        write(tmp_path, [dict(PLATE, models=[dict(FIRST, paint={"12": 2})])])
    mesh = trimesh.creation.box()
    mesh.metadata.update(part_counts=[4, 8], mirrored_ranges=[(4, 12)])
    assert paint.merge(mesh, [{"1": 2}, {"1": "84483"}], 2) == {1: 2, 5: "44883"}


def test_project_limits_and_untrusted_metadata(tmp_path):
    for plates in ([], [PLATE]*(project.MAX_PLATES+1), [dict(PLATE, models=[])], [dict(PLATE, models=[FIRST]*33)],
                   [dict(PLATE, process="unknown")], [dict(PLATE, rows=[dict(ROWS[0], profile="../../test")])],
                   [dict(PLATE, models=[dict(FIRST, file_id=True)])],
                   [dict(PLATE, models=[dict(FIRST, rotation={"x": float("nan")})])]):
        with pytest.raises(ValueError):
            project.prepare(plates, CATALOG, BEDS, INFO)
    path = tmp_path / "bad.3mf"
    for mapping in ([1, 1], [1, 19], [1], [1, "2"]):
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(project.MANIFEST, json.dumps(dict(schema=project.SCHEMA, plates=[dict(PLATE, palette=mapping)])))
        with pytest.raises(ValueError):
            project.manifest(path)


def test_tower_shared_area_and_clearance():
    cfg = dict(extruder_printable_area=["0x0,325x0,325x320,0x320", "25x0,350x0,350x320,25x320"],
               prime_tower_width="60", default_wipe_tower_pos="0x1")
    bed = (350, 320)
    x, y = project.tower_position(bed, cfg, [])
    assert x >= 35 and x+60 <= 315 and y >= 10 and y+55 <= 310
    other = project.tower_position(bed, cfg, [(x, x+60, y, y+55)])
    assert abs(other[0]-x) > 60 or abs(other[1]-y) > 55


def test_saved_tower_avoids_moved_component(tmp_path):
    source = write(tmp_path, [PLATE])
    shift = [1, 0, 0, -140, 0, 1, 0, 110, 0, 0, 1, 0]
    moved = dict(FIRST, source_model=1, geometry=dict(edits=[dict(part=0, matrix=shift)]), rotation={})
    items = project.prepare([dict(PLATE, models=[moved])], CATALOG, BEDS, INFO)
    items[0]["models"][0]["path"] = str(source)
    path = tmp_path / "moved.3mf"
    project.export(items, path, studio=dict(default_wipe_tower_pos="0x1", prime_tower_width="60"))
    mesh = geometry.project_mesh(path)
    assert np.allclose(mesh.bounds.mean(axis=0), [35, 270, 2])
    with zipfile.ZipFile(path) as archive:
        settings = json.loads(archive.read("Metadata/project_settings.config"))
    x, y = [float(settings["wipe_tower_" + axis][0]) for axis in "xy"]
    (a, c), (b, d) = mesh.bounds[:, :2]
    assert x+60 < a or b < x or y+60 < c or d < y


@pytest.fixture
def library(tmp_path, monkeypatch):
    import app
    import slice_project_api as api

    for key, name in (("DB_PATH","library.db"), ("INSTALL_STATE_PATH","install.json"), ("UPLOAD_ROOT","files")):
        monkeypatch.setattr(app, key, tmp_path / name)
    app.init_db()
    with closing(app.get_conn()) as db, db:
        db.executemany("INSERT INTO users (username,role,home_folder,password_hash,created_at) "
                       "VALUES (?,?,?,'','2026-02-01')",
                       [("tester", "admin", "users/tester"), ("member", "user", "users/member")])
    folder = "users/tester"
    directory = app.folder_abs_path(folder)[1]
    directory.mkdir(exist_ok=True, parents=True)
    source = directory/"cube.stl"
    trimesh.creation.box(extents=[10, 12, 4]).export(source)
    entry = app.upsert_file_record(folder, source.name, source, "tester", None)
    monkeypatch.setattr(app, "enqueue_thumbnail", lambda *_:None)
    monkeypatch.setattr(app, "_read_bambustudio_profiles", lambda:dict(printer_beds=BEDS))
    monkeypatch.setattr(app, "_slice_machine_catalog", lambda data, info:CATALOG)
    # The Docker smoke test covers full native presets. This test exercises
    # the real worker and database with no installed Studio on the test host.
    monkeypatch.setattr(api, "_native_settings", lambda *args:None)
    monkeypatch.setattr(app.cut_queue, "start", lambda: None)
    with tempfile.TemporaryDirectory() as scratch:
        monkeypatch.setattr(app.cut_queue.drafts, "root", Path(scratch)/"drafts")
        yield app, app.app.test_client(), entry, source


def test_support_queue(library, monkeypatch):
    app, client, entry, source = library
    with client.session_transaction() as session:
        session["_user_id"] = "1"
    monkeypatch.setattr(app, "_start_slice_worker_if_needed", lambda: None)
    monkeypatch.setattr(app, "_validate_selected_slice_profiles", lambda *args, **kwargs: "")
    monkeypatch.setattr(app, "_resolve_bambustudio_executable", lambda: "")
    monkeypatch.setattr(app, "SLICING_DISABLED", False)
    endpoint = f"/api/files/{entry['id']}/slice"
    layers = [dict(type="normal(manual)", faces={"2": 2}), dict(type="tree(auto)", faces={"3": 3})]
    assert client.post(endpoint, json=dict(supports=layers)).status_code == 400
    response = client.post(endpoint, json=dict(parts=[{"file_id": entry["id"], "geometry": {"x": 40}}],
                                               supports=layers))
    assert response.status_code == 200, response.json
    job = app._next_slice_job()
    assert job["support_mode"] == "on"
    assert job["geometry"]["supports"] == layers


def test_save_in_library_permissions_reopen_and_rollback(library, monkeypatch):
    app, client, entry, source = library
    directory, folder = source.parent, entry["folder_path"]
    endpoint = "/api/slice/projects"
    plate = dict(PLATE, models=[dict(FIRST,file_id=entry["id"])])
    payload = dict(name="Ny.3mf", folder=folder, plates=[plate])
    assert client.post(endpoint, json=payload).status_code == 401
    with client.session_transaction() as session:
        session["_user_id"] = "2"
    assert client.post(endpoint, json=payload).status_code == 403
    with client.session_transaction() as session:
        session["_user_id"] = "1"
    for name in ("../escape", "secret.gcode.3mf", "bad/name", "."):
        assert client.post(endpoint, json=dict(payload, name=name)).status_code == 400
    assert client.post(endpoint, json=dict(payload, plates=[PLATE])).status_code == 403
    response = client.post(endpoint, json=payload)
    assert response.status_code == 201, response.json
    item = response.json["item"]
    assert item["filename"] == "Ny.3mf"
    file = directory/item["filename"]
    original = file.read_bytes()
    assert client.get(item["download_url"]).data == original
    url = f"/api/files/{item['id']}/slice-preview"
    assert client.get(url+"/plates").json["workspace"][0]["models"][0]["name"] == FIRST["name"]
    assert client.get(url+"/model?plate=1&model=1&structure=1").status_code == 200
    files = set(directory.iterdir())
    before = app.upsert_file_record
    def failure(*args, **kwargs):
        before(*args, **kwargs)
        raise ValueError("Simuleret fejl i databasen")
    monkeypatch.setattr(app, "upsert_file_record", failure)
    assert client.post(endpoint, json=payload).status_code == 400
    assert set(directory.iterdir()) == files and file.read_bytes() == original
    with closing(app.get_conn()) as db:
        assert db.execute("SELECT COUNT(*) FROM files WHERE ext='.3mf'").fetchone()[0] == 1


@pytest.fixture
def cut(library):
    app, client, entry, source = library
    with client.session_transaction() as session:
        session["_user_id"] = "1"
    response = client.post(f"/api/files/{entry['id']}/cut", json={"axis": "x", "offset": 4})
    assert response.status_code == 200, response.json
    a, b = response.json["items"]
    assert a["id"] == b["id"] == entry["id"] and a["draft"] != b["draft"]
    assert list(source.parent.iterdir()) == [source]
    archive, = app.cut_queue.drafts.root.iterdir()
    assert archive.suffix == ".3mf"
    with zipfile.ZipFile(archive) as z:
        assert not any(name.lower().endswith(".stl") for name in z.namelist())
        assert len([name for name in z.namelist() if name.startswith("3D/Objects/")]) == 2
    assert np.allclose(geometry.project_mesh(archive,plate=1).extents, [4,12,4])
    assert np.allclose(geometry.project_mesh(archive,plate=2).extents, [6,12,4])
    with closing(app.get_conn()) as db:
        assert db.execute("SELECT count(*) FROM files").fetchone()[0] == 1
    return a, b


def test_cut_again_save_once_and_reopen_without_working_files(library, cut):
    app, client, entry, source = library
    original = source.read_bytes()
    a, b = cut
    first = client.get(a["content_url"])
    assert first.status_code == 200 and "no-store" in first.headers["Cache-Control"]
    assert np.allclose(trimesh.load(io.BytesIO(first.data), file_type="stl").extents, [4, 12, 4])
    xyz = client.get(b["content_url"] + "&coordinates=1")
    assert np.allclose(np.ptp(np.frombuffer(xyz.data, "<f4").reshape(-1, 3), axis=0), [6, 12, 4])
    response = client.post(
        f"/api/files/{entry['id']}/cut", json={"axis": "x", "offset": 1, "draft": a["draft"]}
    )
    assert response.status_code == 200, response.json
    c, d = response.json["items"]
    archive, = app.cut_queue.drafts.root.iterdir()
    assert archive.suffix == ".3mf"
    assert client.get(a["content_url"]).data == first.data
    models = [
        {"name": item["filename"], "file_id": item["id"], "draft": item["draft"], "geometry": {"x": 20 * i}}
        for i, item in enumerate([c, d, b])
    ]
    body = {
        "name": "Mit snit",
        "folder": entry["folder_path"],
        "plates": [dict(PLATE, models=models[:2]), dict(PLATE, models=models[2:])],
    }
    result = client.post("/api/slice/projects", json=body)
    assert result.status_code == 201, result.json
    saved = source.parent / result.json["item"]["filename"]
    assert {source, saved} == set(source.parent.iterdir()) and source.read_bytes() == original
    ids = {item["draft"].split(".")[0] for item in (a, b, c, d)}
    assert len(ids) == 2
    release = {"drafts": list(ids), "release": True}
    assert client.post("/api/slice/drafts", json=release).status_code == 200
    assert not list(app.cut_queue.drafts.root.iterdir())
    assert client.get(a["content_url"]).status_code == 409
    assert client.post("/api/slice/projects", json=body).status_code == 400
    with zipfile.ZipFile(saved) as archive:
        for name in archive.namelist():
            data = archive.read(name)
            assert all(token.encode() not in data for token in ids)
            assert b'"file_id"' not in data and b'"draft"' not in data
    for plate, number, width in [(1, 1, 1), (1, 2, 3), (2, 1, 6)]:
        mesh = geometry.project_mesh(saved, plate=plate, source_model=number)
        assert np.allclose(mesh.extents, [width, 12, 4])
    assert {source, saved} == set(source.parent.iterdir())


def test_draft_owner_source_version_and_expiry(library, cut):
    app, client, entry, source = library
    a, _ = cut
    token = a["draft"].split(".")[0]
    archive, = app.cut_queue.drafts.root.iterdir()
    with closing(app.get_conn()) as db, db:
        db.execute(
            "INSERT INTO users (username,role,home_folder,password_hash,created_at) "
            "VALUES ('other','admin','users/other','','2026-02-01')"
        )
    with client.session_transaction() as session:
        session["_user_id"] = "3"
    assert client.get(a["content_url"]).status_code == 409
    post = "/api/slice/drafts"
    assert client.post(post, json={"drafts": [token], "release": True}).status_code == 200
    assert archive.is_file()
    with client.session_transaction() as session:
        session["_user_id"] = "1"
    assert client.get(a["content_url"]).status_code == 200
    for ref in [None, "..", token + ".pins", token + "../a", token + ".a.stl", ["a"]]:
        r = client.post(f"/api/files/{entry['id']}/cut", json={"draft": ref, "offset": 1})
        assert r.status_code == 409
    assert client.post(post, json={"drafts": ["../"], "release": True}).status_code == 400
    assert client.post(post, json={"drafts": [token], "release": False}).status_code == 200
    source.write_bytes(source.read_bytes() + b" ")
    assert client.get(a["content_url"]).status_code == 409
    with closing(app.get_conn()) as db, db:
        db.execute("UPDATE cut_drafts SET expires=1")
    app.cut_queue.drafts.prune()
    assert not archive.exists() and source.is_file()


def test_missing_scratch_directory_invalidates_drafts(library, cut):
    app, client, _, source = library
    root = app.cut_queue.drafts.root
    token = cut[0]["draft"].split(".")[0]
    root.rename(root.with_name("old-scratch"))
    assert client.get(cut[0]["content_url"]).status_code == 409
    app.cut_queue.drafts.prune()
    with closing(app.get_conn()) as db:
        assert not db.execute("SELECT id FROM cut_drafts WHERE id=?", (token,)).fetchone()
    assert list(source.parent.iterdir()) == [source]


def test_cut_workspaces_are_independent_and_share_one_bundle_per_tab(library):
    app, client, entry, source = library
    with client.session_transaction() as session:
        session["_user_id"] = "1"
    endpoint = f"/api/files/{entry['id']}/cut"
    post = "/api/slice/drafts"
    root = app.cut_queue.drafts.root
    a, b = "a"*32, "b"*32
    for bad in ["../bad", 1, [], "a"*33]:
        assert client.post(post,json={"workspace":bad,"release":True}).status_code==400
        assert client.post(endpoint,json={"workspace":bad,"offset":2}).status_code==409
    def run(workspace, offset, **kwargs):
        response = client.post(endpoint,json=dict(workspace=workspace, axis="x",offset=offset,**kwargs))
        assert response.status_code == 200,response.json
        return response.json["items"][0]
    first = run(a,4)
    second = run(a,2,draft=first["draft"])
    third = run(a,3)
    archive, = root.iterdir()
    assert archive.suffix == ".3mf"
    other = run(b,6)
    assert len(list(root.iterdir())) == 2
    assert client.post(endpoint,json={"workspace":b,"draft":first["draft"],"offset":1}).status_code==400
    for item in [first,second,third,other]:
        assert client.get(item["content_url"]).status_code == 200
    with closing(app.get_conn()) as db, db:
        db.execute("UPDATE cut_drafts SET expires=?", (int(time.time())+30,))
    assert client.post(post, json={"workspace":a,"release":False}).status_code == 200
    with closing(app.get_conn()) as db:
        assert db.execute("SELECT COUNT(*) FROM cut_drafts WHERE expires>?",(time.time()+60,)).fetchone()[0]==3
    for _ in range(2):
        assert client.post(post, json={"workspace":a,"release":True}).status_code == 200
    for item in [first,second,third]:
        assert client.get(item["content_url"]).status_code == 409
    assert not archive.exists() and len(list(root.iterdir()))==1
    assert client.get(other["content_url"]).status_code==200
    assert client.post(post, json={"workspace":b,"release":True}).status_code==200
    assert not list(root.iterdir()) and list(source.parent.iterdir()) == [source]


def test_close_while_worker_is_busy_cannot_republish_or_leave_a_pdf(library):
    app, client, entry, source = library
    with client.session_transaction() as session:
        session["_user_id"] = "1"
    endpoint = f"/api/files/{entry['id']}/cut"
    actor = app.get_user_by_id(1)
    workspace = "c"*32
    params = {"workspace":workspace,"action":"divide","background":True}
    queued = client.post(endpoint,json=params)
    assert queued.status_code==202
    with app.cut_queue.directory() as tmp:
        directory = Path(tmp)
        publication = prepare_volume(app,actor,source,directory,geometry.load(source),params)
        (directory/"assembly.pdf").write_bytes(b"%PDF-")
        # No part ID exists on the client yet.
        close = client.post("/api/slice/drafts",json={"workspace":workspace,"release":True})
        assert close.status_code==200
        with pytest.raises(ValueError,match=slice_drafts.EXPIRED):
            app._store_cut_parts(entry,directory,["a"],actor=actor,publication=publication,guide=True)
    app.cut_queue.drain()
    assert client.get(endpoint+"-jobs/"+queued.json["job_id"]).json["state"]=="canceled"
    assert not publication.path.exists() and list(source.parent.iterdir()) == [source]
    with closing(app.get_conn()) as db:
        assert not db.execute("SELECT 1 FROM cut_drafts").fetchone()


def test_failed_recut_keeps_previous_3mf_intact(library, cut):
    app, client, entry, _ = library
    actor = app.get_user_by_id(1)
    with closing(app.get_conn()) as db:
        member = app.cut_queue.drafts.resolve(db,actor,entry,cut[0]["draft"])
    previous = member.archive.read_bytes()
    def cancel(*args):
        assert member.archive.read_bytes()!=previous
        raise ValueError("canceled")
    with app.cut_queue.directory() as tmp:
        directory = Path(tmp)
        pub = prepare_volume(app,actor,member,directory,geometry.draft_mesh(member.descriptor()))
        with pytest.raises(ValueError,match="canceled"):
            app._store_cut_parts(entry,directory,["a"],actor=actor,publication=pub,complete=cancel)
    assert member.archive.read_bytes()==previous
    assert client.get(cut[0]["content_url"]).status_code==200
    with closing(app.get_conn()) as db:
        assert db.execute("SELECT count(*) FROM cut_drafts").fetchone()[0]==1


def prepare_volume(app, actor, source, directory, mesh, options=None):
    publication = app.cut_queue.drafts.prepare(actor, source, options or {})
    mesh.export(directory / "a.stl")
    with zipfile.ZipFile(directory / slice_draft_3mf.ARCHIVE,"w") as archive:
        writer = slice_draft_3mf.Writer(archive, **publication.options())
        writer.add("a",directory / "a.stl")
        publication.sizes = writer.finish({},None)
    return publication


def test_canceled_publication_rolls_back_both_guide_and_draft(library):
    app, _, entry, source = library
    actor = app.get_user_by_id(1)
    original = source.read_bytes()

    def cancel(db, records, guide, draft):
        assert not records and guide and publication.path.is_file() and draft==publication.token
        raise ValueError("canceled")

    with app.cut_queue.directory() as tmp:
        directory = Path(tmp)
        publication = prepare_volume(app,actor,source,directory,geometry.load(source))
        (directory / "assembly.pdf").write_bytes(b"%PDF-")
        with pytest.raises(ValueError, match="canceled"):
            app._store_cut_parts(entry,directory,["a"],actor=actor,guide=True,complete=cancel,publication=publication)
    assert not list(app.cut_queue.drafts.root.iterdir())
    assert list(source.parent.iterdir()) == [source] and source.read_bytes() == original
    with closing(app.get_conn()) as db:
        assert not db.execute("SELECT id FROM cut_drafts").fetchone()
        assert db.execute("SELECT count(*) FROM files").fetchone()[0] == 1


@pytest.mark.parametrize("temporary", [True, False])
def test_repair_keeps_temporary_parts_private(library, cut, temporary):
    app, client, entry, source = library
    endpoint = f"/api/files/{entry['id']}/cut"
    params = {}
    mesh = geometry.load(source)
    mesh.invert()
    if temporary:
        actor = app.get_user_by_id(1)
        with app.cut_queue.directory() as tmp:
            publication = prepare_volume(app,actor,source,Path(tmp),mesh)
            items,_ = app._store_cut_parts(entry,Path(tmp),["a"],actor=actor,publication=publication)
        params["draft"] = items[0]["draft"]
        before = client.get(items[0]["content_url"]).data
    else:
        mesh.export(source)
        before = source.read_bytes()

    def request_job(**options):
        response = client.post(endpoint, json={**params, **options})
        assert response.status_code == 202
        app.cut_queue.drain()
        result = client.get(endpoint + "-jobs/" + response.json["job_id"]).json
        assert result["state"] == "ready", result
        return result

    info = request_job(action="inspect")["inspection"]
    assert info["needsRepair"]
    result = request_job(action="repair", confirmRepair=True, signature=info["signature"])
    assert not result["inspection"]["needsRepair"]
    assert (client.get(items[0]["content_url"]).data if temporary else source.read_bytes()) == before
    (item,) = result["items"]
    if temporary:
        assert item["draft"] != params["draft"] and item["id"] == entry["id"]
        assert client.get(item["content_url"]).status_code == 200
        assert list(source.parent.iterdir()) == [source]
    else:
        assert "draft" not in item and item["id"] != entry["id"]
        assert {source, source.parent / "cube - Repareret.stl"} == set(source.parent.iterdir())


def test_slice_queue_uses_draft_geometry_until_finished(library, cut, monkeypatch):
    app, client, entry, _ = library
    a, b = cut
    monkeypatch.setattr(app, "_start_slice_worker_if_needed", lambda: None)
    monkeypatch.setattr(app, "_validate_selected_slice_profiles", lambda *args, **kwargs: "")
    monkeypatch.setattr(app, "_resolve_bambustudio_executable", lambda: "")
    monkeypatch.setattr(app, "SLICING_DISABLED", False)
    body = {
        "draft": a["draft"],
        "cut_input": "/not/a/path",
        "parts": [{"file_id": b["id"], "draft": b["draft"]}],
    }
    endpoint = f"/api/files/{entry['id']}/slice"
    assert client.post(endpoint, json=dict(body, draft="unknown")).status_code == 400
    response = client.post(endpoint, json=body)
    assert response.status_code == 200, response.json
    job = app._next_slice_job()
    archive = Path(job["cut_input"]["archive"])
    assert job["geometry"]["parts"][0]["path"]["archive"]==str(archive)
    assert job["cut_input"]["ref"]==a["draft"]
    token = a["draft"].split(".")[0]
    assert client.post("/api/slice/drafts", json={"drafts": [token], "release": True}).status_code == 200
    assert client.get(a["content_url"]).status_code == 409
    assert archive.is_file()
    with tempfile.TemporaryDirectory() as temp:
        job["plate"] = dict(extra=[job["cut_input"]],layout=dict(objects=[{},dict(path=job["cut_input"])]))
        app.cut_queue.drafts.materialize(job,Path(temp))
        first = Path(job["cut_input"])
        second = Path(job["geometry"]["parts"][0]["path"])
        assert first != second and first.parent == second.parent == Path(temp)
        assert job["plate"]["extra"] == [str(first)]
        assert job["plate"]["layout"]["objects"][1]["path"]==str(first)
        assert np.allclose(geometry.load(first).extents, [4, 12, 4])
        assert np.allclose(geometry.load(second).extents, [6, 12, 4])
    assert app._set_file_slice_state(entry["id"], "canceled", job_id=job["job_id"])
    app.cut_queue.drafts.prune()
    assert not archive.exists() and not first.exists() and not second.exists()


def test_division_pdf_is_separate_and_optional(library):
    app, client, entry, source = library
    with client.session_transaction() as session:
        session["_user_id"] = "1"
    endpoint = f"/api/files/{entry['id']}/cut"
    params = {
        "geometry": {"sx": 400, "sy": 400, "sz": 400},
        "size": [20, 48, 16],
        "bed": [240] * 3,
        "mode": "none",
    }
    preview = client.post(endpoint, json=dict(params, action="preview"))
    assert preview.status_code == 200, preview.json
    params.update(signature=preview.json["plan"]["signature"], action="divide", background=True)
    for guide in (False, True):
        queued = client.post(endpoint, json=dict(params, guide=guide))
        assert queued.status_code == 202
        url = endpoint + "-jobs/" + queued.json["job_id"]
        app.cut_queue.drain()
        published = client.get(url).json
        assert published["state"] == "ready", published.get("error")
        first, second = published["items"]
        assert first["draft"] != second["draft"]
        assert bool(published["guide"]) == guide
        assert len(list(source.parent.iterdir())) == (2 if guide else 1)
        if guide:
            assert published["guide"]["folder_path"] == entry["folder_path"]
            assert client.get(published["guide"]["download_url"]).data.startswith(b"%PDF-")
        token = first["draft"].split(".")[0]
        assert client.post("/api/slice/drafts", json={"drafts": [token], "release": True}).status_code == 200
        assert client.get(url).status_code == 409
    assert sorted(p.suffix for p in source.parent.iterdir()) == [".pdf", ".stl"]


def test_continuous_support_wall():
    import slice_multi_support as mixed

    def path(points, role=14):
        return dict(role=role, width=.42, height=.2, mm3_per_mm=.075,
                    polyline=dict(points=points, arc_fitting=[]))

    def layer(toolpath, radius):
        contour = [-radius,-radius, radius,-radius, radius,radius, -radius,radius]
        return dict(height=.2, print_z=.2, interface_id=0,
                    support_islands=[dict(contour=contour, holes=[])],
                    support_fills=dict(entities=[dict(entity_type="path", paths=[toolpath])]))

    ring = [-100000,-100000, 100000,-100000, 100000,100000,
            -100000,100000, -100000,-100000]
    tree = layer(path(ring), 121000)
    def merged(points, role=14):
        row, = mixed.merge_layers([tree], [layer(path(points, role), 500000)])
        return list(mixed._paths(row["support_fills"]["entities"]))

    # Each incoming line prints half the perimeter. The centre remains empty.
    left, right = merged([-500000,0, 500000,0])
    assert [mixed._line(p).length for p in (left, right)] == [800000, 800000]
    assert all(mixed._line(p).distance(mixed.LineString([(0,0), (0,1)])) >= 99999
               for p in (left, right))
    # A line near the wall with no original intersection cannot join.
    assert merged([-500000,0, -130000,0])[0]["polyline"]["points"] == ring
    assert merged([-500000,0, 500000,0], role=15)[0]["polyline"]["points"] == ring
    assert tree["support_fills"]["entities"][0]["paths"][0]["polyline"]["points"] == ring

    # An open branch has a short inward start, then traces the outside.
    # Preserve the hook without adding a chord across the hollow centre.
    hook = [-20000,-60000, -60000,-60000, -60000,-100000,
            100000,-100000, 100000,100000, -100000,100000, -100000,-100000]
    tree = layer(path(hook), 121000)
    lines = [mixed._line(p) for p in merged([-500000,0, 500000,0])]
    assert sum(line.length for line in lines) == mixed._line(path(hook)).length + 800000
    for x in (-100000, 100000):
        assert any((x, 0) in list(line.coords)[1:-1] for line in lines)
    # Follow the original turn inside the clearance area, never shortcut it.
    turn = merged([-500000,0, -135000,0, -135000,30000, 0,30000])
    coords = list(mixed._line(turn[-1]).coords)
    assert (-135000, 30000) in coords and (-100000, 30000) in coords
    # Collinear contact must not retrace the same wall.
    runs = merged([-500000,100000, 500000,100000])
    assert sum(mixed._line(p).length for p in runs) == mixed._line(path(hook)).length + 800000


def test_stabilizer_project_roundtrip(tmp_path):
    layer = dict(type="tree(manual)", typed=True, brace_gap=.25, faces={"3":"81C2C43", "4":5})
    path = write(tmp_path, [dict(PLATE, supports=[layer], multi_support=True, support_enabled=True)])
    plate, = project.manifest(path)
    assert plate["supports"] == [layer]
    primary, secondary = paint.split_supports(plate["supports"])
    assert primary[0]["faces"] == {"3":"0C80C43", "4":3}
    assert secondary[0]["faces"] == {"3":"80C0C43", "4":3}
    for bad in [True, .05, .6, float("nan")]:
        with pytest.raises(ValueError):
            paint.support_layers([dict(layer,brace_gap=bad)], 1)
