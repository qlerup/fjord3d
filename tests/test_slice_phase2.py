"""Slicer API input and job ownership regressions."""
import json
import sys
from pathlib import Path
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

import app
import slicer_options


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(app, "_start_slice_worker_if_needed", lambda: None)
    monkeypatch.setattr(app, "_insert_activity_log_conn", lambda *a, **kw: None)
    monkeypatch.setattr(app, "file_disk_path", lambda row: tmp_path / "box.stl")
    monkeypatch.setattr(app, "folder_abs_path", lambda folder: ("", tmp_path))
    monkeypatch.setattr(app, "current_user", SimpleNamespace(id=1, is_admin=True, username="admin"))
    monkeypatch.setattr(app, "SLICING_DISABLED", False)
    monkeypatch.setattr(app, "SLICER_STATS", dict(app.SLICER_STATS))
    with closing(app.get_conn()) as conn:
        conn.execute("""CREATE TABLE files (id INTEGER PRIMARY KEY, folder_path, filename,
                     ext, slice_status, slice_job_id, slice_error, slice_updated_at)""")
        conn.execute("INSERT INTO files VALUES (1, '', 'box.stl', 'stl', 'none', NULL, NULL, NULL)")
        app._init_slice_jobs(conn)
        conn.commit()
    return tmp_path


def status():
    with closing(app.get_conn()) as conn:
        return conn.execute("SELECT slice_status FROM files").fetchone()[0]


def enqueue():
    assert app.enqueue_slice_job(1, "admin")
    return app._next_slice_job()


def cancel(job):
    with app.app.test_request_context(method="POST", query_string={"job_id": job["job_id"]}):
        return app.app.make_response(app.api_slice_cancel.__wrapped__(1)).status_code


@pytest.mark.parametrize("bad", [
    [], {"support_mode": "wrong"}, {"nozzle_left_diameter": 0.41},
    {"support_type": "normal(auto)", "support_style": "tree_slim"},
    {"process_overrides": []},
] + [{"process_overrides": {k: v}} for k, v in [
    ("layer_height", 0), ("layer_height", -1), ("wall_loops", 1.5),
    ("sparse_infill_density", "101%"), ("support_threshold_angle", 91),
    ("brim_width", True), ("enable_support", "maybe"), ("top_surface_pattern", "xyz"),
    ("raft_layers", ""), ("travel_speed", float("nan")), ("outer_wall_speed", -1),
    ("layer_height", []), ("post_process", "test"),
]])
def test_invalid_before_queue(model, bad):
    with app.app.test_request_context(method="POST", json=bad):
        assert app.app.make_response(app.api_file_slice.__wrapped__(1)).status_code == 400
    assert status() == "none" and app._next_slice_job() is None


def test_dropdown_roundtrip():
    settings = dict(wall_infill_order="inner wall/outer wall/infill", only_one_wall_top="1",
                    top_surface_pattern="monotonicline", sparse_infill_pattern="zig-zag",
                    fuzzy_skin_noise_type="ridgedmulti", support_ironing_pattern="concentric")
    choices = {}
    slicer_options.web_settings(settings, choices)
    assert settings["wall_infill_order"] == "inner_outer"
    assert settings["only_one_wall_top"] == "top_surfaces"
    assert settings["top_surface_pattern"] == "monotonic_line"
    assert settings["sparse_infill_pattern"] == "rectilinear"
    assert settings["fuzzy_skin_noise_type"] == "ridged_multifractal"
    for key, values in choices.items():
        for value in values:
            slicer_options.validate_overrides({key: value})


def test_editor_bed_center_survives_queue(model, monkeypatch):
    monkeypatch.setattr(app.filament_profiles, "snapshot", lambda *a: {})
    monkeypatch.setattr(app, "_resolve_bambustudio_executable", lambda: "studio")
    monkeypatch.setattr(app, "_validate_selected_slice_profiles", lambda *a, **k: "")
    monkeypatch.setattr(app, "_save_user_slice_selection", lambda *a: None)
    geometry = dict(x=0, y=0, z=0, sx=100, sy=100, sz=100)
    with app.app.test_request_context(method="POST", json={"geometry": geometry}):
        response = app.app.make_response(app.api_file_slice.__wrapped__(1))
    assert response.status_code == 200 and response.get_json()["queued"], response.get_json()
    assert app._next_slice_job()["geometry"] == geometry


def test_cancel_before_start_and_resubmit(model):
    old = enqueue()
    assert not app.enqueue_slice_job(1, "admin")
    assert cancel(old) == 200
    new = enqueue()
    app._process_slice_job_payload(old)
    assert cancel(old) == 409 and status() == "queued"
    assert app._set_file_slice_state(1, "processing", job_id=new["job_id"])
    assert app._set_file_slice_state(1, "publishing", job_id=new["job_id"])
    assert cancel(new) == 409


def test_cancel_before_publish(model, monkeypatch):
    job = enqueue()

    def finish(source, output, **kwargs):
        output.write_bytes(b"partial")
        assert cancel(job) == 200

    monkeypatch.setattr(app, "_slice_stl_to_gcode", finish)
    app._process_slice_job_payload(job)
    assert status() == "canceled" and not list(model.glob("*.3mf"))


def test_cancel_running_subprocess(model, monkeypatch):
    job = enqueue()
    marker = model / "started"

    def run(*args, **kwargs):
        app._run_bambu_with_runtime_fallback([
            sys.executable, "-c", f"import time; open({str(marker)!r}, 'w').close(); time.sleep(20)"
        ], sys.executable)

    monkeypatch.setattr(app, "_slice_stl_to_gcode", run)
    worker = threading.Thread(target=app._process_slice_job_payload, args=(job,), daemon=True)
    worker.start()
    deadline = time.monotonic() + 5
    while not marker.exists() and worker.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert marker.exists() and cancel(job) == 200
    worker.join(3)
    assert not worker.is_alive() and status() == "canceled"


def test_queue_recovery_keeps_settings_and_limits_retries(model):
    geometry = {"x": 12, "y": -4, "sx": 90, "sy": 80, "sz": 75}
    job = app.enqueue_slice_job(1, "admin", filament_color="#11AA77", geometry=geometry,
                                rotation_z_degrees=45, process_overrides={"enable_support": True})
    first = app._next_slice_job()
    assert first["job_id"] == job and first["geometry"] == geometry
    assert first["filament_color"] == "#11AA77" and first["rotation_z_degrees"] == 45
    assert first["process_overrides"]["enable_support"]
    assert app._set_file_slice_state(1, "processing", job_id=job)
    # The first dispatcher died. The second sees exactly the original settings.
    assert app._next_slice_job() == first and status() == "queued"
    assert app._set_file_slice_state(1, "processing", job_id=job)
    assert app._next_slice_job() is None and status() == "error"
    with closing(app.get_conn()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM slice_jobs").fetchone()[0] == 0


@pytest.mark.parametrize("old_state", ["processing", "queued", "publishing"])
def test_never_republish_or_guess_an_interrupted_legacy_job(model, old_state):
    if old_state == "publishing":
        job = enqueue()["job_id"]
        assert app._set_file_slice_state(1, "processing", job_id=job)
        assert app._set_file_slice_state(1, old_state, job_id=job)
    else:
        with closing(app.get_conn()) as conn:
            conn.execute("UPDATE files SET slice_status=?", (old_state,))
            conn.commit()
    assert app._next_slice_job() is None
    assert status() == "error"


def test_slice_result_polls_only_source_and_drops_stale_progress(model, monkeypatch):
    job = enqueue()["job_id"]
    assert app._set_file_slice_state(1, "processing", job_id=job)
    progress = {"stage": "Skriver G-kode", "percent": 75, "layer": 9, "layers": 81}
    app._slice_context.job = (1, job)
    try:
        app._store_slice_progress(SimpleNamespace(poll=lambda: progress))
        def no_folder_scan(*args):
            pytest.fail("A working job must not scan the folder for output files")
        monkeypatch.setattr(app, "_slice_output_rows_for_source_row", no_folder_scan)
        with app.app.test_request_context():
            response = app.api_file_slice_result.__wrapped__(1).get_json()
        assert response["source"]["slice_job_id"] == job
        assert response["progress"] == progress and response["item"] is None
        assert "payload" not in json.dumps(response)
        assert app._set_file_slice_state(1, "canceled", job_id=job)
        new = enqueue()["job_id"]
        app._store_slice_progress(SimpleNamespace(poll=lambda: progress))
        with app.app.test_request_context():
            response = app.api_file_slice_result.__wrapped__(1).get_json()
        assert response["source"]["slice_job_id"] == new and response["progress"] == {}
    finally:
        del app._slice_context.job


def test_progress_reads_fragmented_studio_events_and_actual_gcode_markers(tmp_path):
    import os
    from slice_progress import observe
    if os.name != "posix":
        pytest.skip("Bambu Studio uses a FIFO on Linux")
    with observe(["studio", "--slice", "1"], True) as (command, env, observer):
        assert command[1] == "--pipe"
        with open(command[2], "wb", buffering=0) as writer:
            writer.write(b'bad line\n{"total_percent":48,"mes')
            assert observer.poll() is None
            writer.write(b'sage":"Generating support"}\n')
            assert observer.poll() == {"stage": "Genererer støttestrukturer", "percent": 48}
            assert observer.poll() is None
            folder = Path(env["TMPDIR"]) / "bamboo_model/day/job/Metadata"
            folder.mkdir(parents=True)
            gcode = folder / ".3.0.gcode.tmp"
            gcode.write_bytes(b"; layer num/total_layer_count: {layer_num+1}/[total_layer_count]\n")
            assert observer.poll() is None
            gcode.write_bytes(b"; layer num/total_layer_count: 7/90\n; layer num/total_layer_count: 12/90\n")
            writer.write(b'{"total_percent":75,"message":"Generating G-code"}\n')
            assert observer.poll() == dict(stage="Skriver G-kode", percent=75, layer=12, layers=90)
            gcode.rename(folder / ".3.0.gcode")
            writer.write(b'{"total_percent":100,"message":"All done, Success"}\n')
            assert observer.poll()["percent"] < 100
    assert not folder.exists()
    assert app._parse_gcode_summary_from_text_lines(["; total layer number: 90"])["layer_count"] == 90
