"""Slicer API input and job ownership regressions."""
import queue
import sys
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
    monkeypatch.setattr(app, "SLICE_QUEUE", queue.Queue())
    monkeypatch.setattr(app, "_start_slice_worker_if_needed", lambda: None)
    monkeypatch.setattr(app, "_insert_activity_log_conn", lambda *a, **kw: None)
    monkeypatch.setattr(app, "file_disk_path", lambda row: tmp_path / "box.stl")
    monkeypatch.setattr(app, "folder_abs_path", lambda folder: ("", tmp_path))
    monkeypatch.setattr(app, "current_user", SimpleNamespace(is_admin=True, username="admin"))
    monkeypatch.setattr(app, "SLICING_DISABLED", False)
    monkeypatch.setattr(app, "SLICER_STATS", dict(app.SLICER_STATS))
    with closing(app.get_conn()) as conn:
        conn.execute("""CREATE TABLE files (id INTEGER PRIMARY KEY, folder_path, filename,
                     ext, slice_status, slice_job_id, slice_error, slice_updated_at)""")
        conn.execute("INSERT INTO files VALUES (1, '', 'box.stl', 'stl', 'none', NULL, NULL, NULL)")
        conn.commit()
    return tmp_path


def status():
    with closing(app.get_conn()) as conn:
        return conn.execute("SELECT slice_status FROM files").fetchone()[0]


def enqueue():
    assert app.enqueue_slice_job(1, "admin")
    return app.SLICE_QUEUE.get_nowait()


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
    assert status() == "none" and app.SLICE_QUEUE.empty()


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
