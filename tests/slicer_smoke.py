"""Run inside the built image with python tests/slicer_smoke.py. No printer needed."""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import trimesh


def scratch_allocation():
    """Run in a fresh process with the same allocator as the Studio launcher."""
    import ctypes

    libc = ctypes.CDLL(None)
    libc.malloc.argtypes = [ctypes.c_size_t]
    libc.malloc.restype = ctypes.c_void_p
    libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
    libc.calloc.restype = ctypes.c_void_p
    libc.free.argtypes = [ctypes.c_void_p]
    directory = os.environ["FJORD3D_SLICE_SCRATCH"]
    size = 576 * 1024**2
    for clear in (False, True):
        ptr = libc.calloc(size, 1) if clear else libc.malloc(size)
        assert ptr
        for line in Path("/proc/self/maps").read_text().splitlines():
            low, high = (int(field, 16) for field in line.split()[0].split("-"))
            if low <= ptr < high:
                assert "rw-s" in line and directory in line and "(deleted)" in line, line
                break
        else:
            raise AssertionError("Missing Studio scratch mapping")
        # Touch two pages only. Reusing an extent must respect calloc's zeroing.
        for offset in (0, size - 1):
            byte = ctypes.c_ubyte.from_address(ptr + offset)
            if clear:
                assert byte.value == 0
            byte.value = 173
        libc.free(ptr)


def exercise(app, model, side, diameter, support, sizes=(), objects=False, case=""):
    machine = f"Bambu Lab {model} {diameter} nozzle"
    suffix = "" if diameter == "0.4" else f" {diameter} nozzle"
    process = f"{float(diameter)/2:.2f}mm"
    # X2D includes the diameter in its 0.4 mm filament preset name.
    material_suffix = f" {diameter} nozzle" if model == "X2D" else suffix
    selection = app._normalize_user_slice_selection({
        "printer_profile": machine,
        "print_profile": f"{process} Standard @BBL {model}{suffix}",
        "filament_profile": f"Bambu PLA Basic @BBL {model}{material_suffix}",
        "print_nozzle": side,
        "process_overrides": {
            "enable_support": support, "support_on_build_plate_only": support,
            "wall_infill_order": "outer_inner", "only_one_wall_top": "all_top_surfaces",
            "top_surface_pattern": "monotonic_line", "sparse_infill_pattern": "rectilinear",
            "brim_type": "outer_only", "seam_gap": 17, "top_interface_spacing": 0.3,
        },
    })
    assert selection["print_nozzle"] == side
    error = app._validate_selected_slice_profiles(
        app._resolve_bambustudio_executable(), machine, selection["print_profile"], selection["filament_profile"])
    assert not error, error
    source = app.UPLOAD_ROOT / f"{model}.stl"
    if not source.exists():
        stem = trimesh.creation.box(extents=[6, 12, 15])
        top = trimesh.creation.box(extents=[42, 12, 3]).apply_translation([0, 0, 9])
        trimesh.util.concatenate([stem, top]).export(source)
    row = app.upsert_file_record("", source.name, source, "smoke", None)
    if case:
        project = case.startswith("project")
        source = app.UPLOAD_ROOT / (case + (".3mf" if project else ".stl"))
        model_mesh = trimesh.creation.box(extents=[24, 16, 10])
        if project:
            import slice_geometry
            slice_geometry.painted_project(model_mesh, {}, 1, source)
            if sizes:
                # The first plate is empty. A copy accidentally opening plate 1
                # instead of reusing the selected object's mesh must fail.
                with zipfile.ZipFile(source, "a") as z:
                    z.writestr("Metadata/model_settings.config",
                               '<config><plate/><plate><model_instance>'
                               '<metadata key="object_id" value="1"/>'
                               '<metadata key="instance_id" value="0"/>'
                               '</model_instance></plate></config>')
                selection["source_plate"] = 2
        else:
            model_mesh.export(source)
        row = app.upsert_file_record("", source.name, source, "smoke", None)
        if case in ("move", "center", "scale"):
            selection["geometry"] = {
                "move": dict(x=14, y=8, sx=-150, sy=120, sz=80),
                "center": dict(x=0, y=0, sx=100, sy=100, sz=100),
                "scale": dict(x=0, y=0, sx=80, sy=80, sz=80),
            }[case]
    if sizes:
        import slice_materials
        rows = [dict(diameter=size, profile=f"Bambu PLA Basic @BBL {model}" +
                     (f" {size} nozzle" if size != "0.4" else ""), color=f"#{i+1:02X}88CC")
                for i, size in enumerate(sizes)]
        selection["plate"] = dict(rows=rows)
        if case.startswith("layout") or case == "project-layout":
            selection["plate"]["side"] = "right" if case == "layout-right" else "left"
            selection["plate"]["layout"] = dict(manual=case=="layout", objects=[
                dict(file_id=row["id"], filament=i%len(sizes)+1, x=i*60-30, orient=bool(i),
                     wall_loops=4+i, sparse_infill_density=24+i) for i in range(2)])
        elif case == "paint":
            selection["plate"]["paint"] = {str(i): 2 for i in range(6)}
            if model == "H2C":
                selection["plate"].update(extruders=[2,2], hotends=[17,19])
        elif not objects:
            selection["plate"]["roles"] = dict(zip(slice_materials.ROLES, (1, 2, 2, 1, 1)))
    admin = SimpleNamespace(is_admin=True, username="smoke", id=1)
    with app.app.test_request_context(method="POST", json=selection), patch.object(app, "current_user", admin), \
            patch.object(app, "_start_slice_worker_if_needed"):
        response = app.app.make_response(app.api_file_slice.__wrapped__(row["id"]))
        assert response.status_code == 200 and response.get_json()["queued"], response.get_json()
    app._process_slice_job_payload(app._next_slice_job())
    with app.app.test_request_context(), patch.object(app, "current_user", SimpleNamespace(is_admin=True)):
        result = app.api_file_slice_result.__wrapped__(row["id"]).get_json()
        assert result["source"]["slice_status"] == "ready", result["source"]
        item = result["item"]
        assert item["filename"].endswith(".gcode.3mf"), item
        response = app.api_file_download.__wrapped__(item["id"])
        try:
            assert response.status_code == 200 and ".gcode.3mf" in response.headers["Content-Disposition"]
            with zipfile.ZipFile(io.BytesIO(b"".join(response.response))) as archive:
                assert archive.testzip() is None
                config = json.loads(archive.read("Metadata/project_settings.config"))
                assert config["print_settings_id"] == selection["print_profile"], config["print_settings_id"]
                assert config["filament_settings_id"][0] == selection["filament_profile"]
                assert archive.read("Metadata/slice_info.config")
                if case.startswith("layout") or case == "project-layout":
                    xml = archive.read("Metadata/model_settings.config")
                    assert b'key="wall_loops" value="5"' in xml and b'key="sparse_infill_density" value="24%"' in xml
                code = archive.read("Metadata/plate_1.gcode").decode("utf-8")
        finally:
            response.close()
    if sizes:
        downloaded = app.UPLOAD_ROOT / item["filename"]
        project = app._import_studio_project(downloaded)
        assert [r["profile"] for r in project["rows"]] == [row["profile"] for row in rows]
        assert [r["diameter"] for r in project["rows"]] == list(sizes)
        if selection["plate"].get("roles"):
            assert project["roles"] == selection["plate"]["roles"]
        elif len(sizes) > 1:
            assert set(project["paint"].values()) == set(range(2, len(sizes) + 1))
    import slicer_options
    version = ".".join(str(int(v)) for v in slicer_options.STUDIO["version"][1:].split("."))
    header = re.search(r"; BambuStudio ([0-9.]+)", code)
    assert header and ".".join(str(int(v)) for v in header[1].split(".")) == version
    settings = dict(re.findall(r"^; (\w+) = (.*)$", code, re.M))
    assert settings["printer_model"] == f"Bambu Lab {model}"
    if sizes:
        assert settings["filament_colour"].split(";") == [r["color"] for r in rows]
        tools = set(re.findall(r"^T(\d+)\b", code, re.M))
        if len(rows)>1:
            assert set(map(str, range(len(rows)))) <= tools, tools
        print("OK", model, case or ("objects" if objects else "roles"), sizes)
    else:
        assert set(settings["nozzle_diameter"].split(",")) == {diameter}
    assert settings["wall_sequence"] == "outer wall/inner wall", settings.get("wall_sequence")
    assert settings["top_one_wall_type"] == "topmost"
    assert settings["top_surface_pattern"] == "monotonicline"
    assert settings["sparse_infill_pattern"] == "zig-zag"
    assert settings["brim_type"] == "outer_only" and settings["seam_gap"] == "17%"
    assert settings["support_interface_spacing"] == "0.3"
    assert settings["enable_support"] == settings["support_on_build_plate_only"] == str(int(support))
    if not case:
        assert bool(code.count("; FEATURE: Support")) == support
    if case in ("move", "center", "scale"):
        # Check actual extrusions, including a deliberately centred model.
        # Startup, purge and travel commands are unrelated to part placement.
        wall = code.split("; FEATURE: Outer wall", 1)[1].split("; FEATURE:", 1)[0]
        points = re.findall(r"^G1 X([0-9.]+) Y([0-9.]+) E", wall, re.M)
        assert points
        g = selection["geometry"]
        for axis, key, center, width in ((0, "x", 165, 24), (1, "y", 160, 16)):
            coords = [float(p[axis]) for p in points]
            assert abs((max(coords) + min(coords))/2 - center - g[key]) < .2, coords[:6]
            span = width * abs(g["s" + key]) / 100
            assert span - 2 < max(coords) - min(coords) < span + .1, coords[:6]
    if side:
        wanted = "1" if side == "left" else "2"
        assert settings["filament_map"] == wanted, settings["filament_map"]
        assert set(settings["print_extruder_id"].split(",")) == {wanted}
    print("OK", item["filename"], side, diameter, code.count("; FEATURE: Support"))


def native_project(app, machines):
    """Studio must be able to slice the actual saved library file directly."""
    import bambu_lan
    import secrets
    from flask_login import login_user

    uid = app.create_user("projecttest", secrets.token_hex(18), "admin")
    user = app.load_user(str(uid))
    folder = app.ensure_user_storage_ready(user)
    directory = app.folder_abs_path(folder)[1]
    source = directory / "part.stl"
    trimesh.creation.box(extents=[16,12,4]).export(source)
    record = app.upsert_file_record(folder, source.name, source, user.username, None)
    exe = app._resolve_bambustudio_executable()
    part = dict(name="Æske", file_id=record["id"], geometry=dict(x=21), rotation=dict(z=24),
                paint={"4":"84483", "6":2})
    second = dict(part, name="Kopi", geometry=dict(x=-24), paint={"2":2, "3":2})
    for model in ("H2D", "H3C"):
        machine = f"Bambu Lab {model} 0.4 nozzle"
        rows = [dict(diameter="0.4", color=c, profile=f"Bambu PLA Basic @BBL {model}")
                for c in ("#F4290D", "#03C8FD")]
        setup = dict(printer=machine, process=machines[machine]["process"], rows=rows,
                     settings=dict(wall_loops=3), mode="paint", models=[part, second])
        payload = dict(name="Testprojekt", folder=folder, plates=[setup, dict(setup,models=[part])])
        with app.app.test_request_context("/api/slice/projects", method="POST", json=payload):
            login_user(user)
            response = app.app.make_response(app.app.view_functions["save_slice_project"]())
        assert response.status_code == 201, response.get_json()
        path = directory / response.get_json()["item"]["filename"]
        assert path.suffix == ".3mf" and path not in [source, directory/"part.3mf"]
        assert len(list(directory.glob("Testprojekt*.3mf"))) == (1 if model=="H2D" else 2)
        out = directory / f"native-{model}.gcode.3mf"
        proc, details = app._run_bambu_with_runtime_fallback(
            [exe, "--slice", "1", "--export-3mf", str(out), str(path)], exe)
        assert not proc.returncode and out.is_file(), details[-800:]
        with out.open("rb") as stream:
            plate = bambu_lan.inspect_plate(stream)
        assert plate["model"] == f"Bambu Lab {model}"
        assert [m["color"] for m in plate["materials"]] == [r["color"] for r in rows]
        print("OK", model, "native two-plate project with sub-face color")


def cancel_active_slice(app):
    source = app.UPLOAD_ROOT / "cancel.stl"
    source.write_bytes((app.UPLOAD_ROOT / "H3C.stl").read_bytes())
    row = app.upsert_file_record("", source.name, source, "smoke", None)
    with patch.object(app, "_start_slice_worker_if_needed"):
        job = app.enqueue_slice_job(row["id"], "smoke", "Bambu Lab H3C 0.4 nozzle",
                                    "0.20mm Standard @BBL H3C", "Bambu PLA Basic @BBL H3C")
    started = threading.Event()
    launches = []
    popen = app.subprocess.Popen

    def observe(cmd, *args, **kwargs):
        child = popen(cmd, *args, **kwargs)
        if "--slice" in cmd:
            launches.append(child)
            started.set()
        return child

    admin = SimpleNamespace(is_admin=True, username="smoke")
    with patch.object(app.subprocess, "Popen", observe):
        worker = threading.Thread(target=app._process_slice_job_payload, args=(app._next_slice_job(),))
        worker.start()
        assert started.wait(15) and launches[0].poll() is None
        with app.app.test_request_context(method="POST", query_string={"job_id": job}), \
                patch.object(app, "current_user", admin):
            assert app.api_slice_cancel.__wrapped__(row["id"]).get_json()["canceled"]
        worker.join(5)
        assert not worker.is_alive() and len(launches) == 1 and launches[0].poll() is not None
    assert not list(app.UPLOAD_ROOT.glob("cancel*.3mf"))
    print("OK canceled H3C during slicing")


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as tmp:
        library = Path("/usr/local/lib/studio_scratch.so")
        if library.exists():
            with tempfile.TemporaryDirectory(dir=tmp) as scratch:
                env = dict(os.environ, LD_PRELOAD=f"libjemalloc.so.2:{library}", FJORD3D_SLICE_SCRATCH=scratch,
                           MALLOC_CONF="narenas:1,oversize_threshold:0,retain:true,dirty_decay_ms:0,muzzy_decay_ms:0")
                subprocess.run([sys.executable, __file__, "--scratch"], check=True, env=env)
                assert not list(Path(scratch).iterdir())
                print("OK Studio file-backed allocation, reuse and cleanup")
        for key in ("DATA_DIR", "UPLOAD_ROOT", "TUS_TMP_DIR", "THUMBS_DIR"):
            os.environ[key] = str(Path(tmp) / key)
        import app
        app._ensure_storage_dirs()
        app.init_db()
        machines = app._slice_machine_catalog(app._read_bambustudio_profiles())
        assert len(machines) == 64 and len({m["model"] for m in machines.values()}) == 16
        for name, info in machines.items():
            assert info["process"] in info["processes"] and info["filaments"], name
        exercise(app, "H3C", "", "0.4", False, ("0.4","0.6"), case="layout")
        exercise(app, "H3C", "", "0.4", False, ("0.4",), case="layout-auto")
        exercise(app, "H2D", "", "0.4", False, ("0.4",), case="layout-auto")
        exercise(app, "A1", "", "0.4", False, ("0.4",), case="layout-auto")
        exercise(app, "H2D", "", "0.4", False, ("0.4",), case="layout-right")
        exercise(app, "H2C", "", "0.4", False, ("0.4",), case="layout-right")
        for case in ("project-layout", "project-objects"):
            exercise(app, "H3C", "", "0.4", False, ("0.4", "0.6"), objects=True, case=case)
        for case in ("move", "center", "scale", "paint", "project"):
            exercise(app, "H3C", "", "0.4", False, ("0.4", "0.6") if case == "paint" else (), case=case)
        exercise(app, "H2C", "", "0.4", False, ("0.4", "0.4"), case="paint")
        for model, sizes, objects in [
            ("H3C", ("0.4", "0.6"), False),
            ("H2D", ("0.4", "0.6"), False),
            ("H2C", ("0.4", "0.4", "0.4"), True),
            ("A1", ("0.4", "0.4"), False),
            ("H3C", ("0.4", "0.6", "0.8") * 3, True),
            ("H2D", ("0.4", "0.2"), True),
            ("P3C", ("0.4", "0.6"), True),
        ]:
            exercise(app, model, "", "0.4", True, sizes, objects)
        for support in (True, False):
            exercise(app, "A1", "", "0.4", support)
        for model in ("H2D", "H2C", "X2D"):
            for side in ("left", "right"):
                exercise(app, model, side, "0.4", True)
        for diameter in ("0.2", "0.4", "0.6", "0.8"):
            exercise(app, "H3C", "", diameter, True)
        import slicer_nozzles
        slicer_nozzles.exercise(app, machines)
        native_project(app, machines)
        cancel_active_slice(app)
        app.THUMB_QUEUE.join()


if __name__ == "__main__":
    if sys.argv[1:] == ["--scratch"]:
        scratch_allocation()
    else:
        main()
