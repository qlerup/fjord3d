"""Round-trip real geometry, editable plates and Studio painting without a printer."""
import json
import zipfile

import numpy as np
import pytest
import trimesh

import slice_geometry as geometry
import slice_objects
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
def test_read_in_lib3mf(tmp_path, painted):
    reader_lib = pytest.importorskip("lib3mf")
    obj = FIRST if painted else dict(FIRST, paint={})
    path = write(tmp_path, [dict(PLATE, models=[obj])])
    model = reader_lib.get_wrapper().CreateModel()
    reader = model.QueryReader("3mf")
    # Studio requires an unqualified paint_color on painted triangles. Other
    # projects should also open in the 3MF Consortium's strict reader.
    reader.SetStrictModeActive(not painted)
    reader.ReadFromFile(str(path))
    assert model.GetMeshObjects().Count() == model.GetBuildItems().Count() == 1
    assert model.GetBaseMaterialGroups().Count() == 1
    if not painted:
        assert reader.GetWarningCount() == 0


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


def test_save_in_library_permissions_reopen_and_rollback(tmp_path, monkeypatch):
    from contextlib import closing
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
    endpoint = "/api/slice/projects"
    plate = dict(PLATE, models=[dict(FIRST,file_id=entry["id"])])
    payload = dict(name="Ny.3mf", folder=folder, plates=[plate])
    client = app.app.test_client()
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
