"""Memory and placement regressions for the normal editor slicing path."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import trimesh

import app
import slice_geometry
import slice_progress
import slice_stl


@pytest.mark.parametrize("scale,x,y", [(100, 0, 0), (80, 0, 0), (80, 51, -32)])
def test_editor_uses_one_positioned_input(tmp_path, monkeypatch, scale, x, y):
    source = tmp_path / "source.stl"
    output = tmp_path / "ready.gcode.3mf"
    machine = tmp_path / "machine.json"
    machine.write_text(json.dumps({"printable_area": ["0x0", "330x0", "330x320", "0x320"]}))
    trimesh.creation.box(extents=[33, 17, 8]).apply_translation([57, -61, 8]).export(source)
    monkeypatch.setattr(app, "_resolve_bambustudio_executable", lambda: "studio")
    monkeypatch.setattr(app, "_effective_bambustudio_config_path", lambda: "")
    monkeypatch.setattr(app, "_build_modern_profile_args", lambda *a, **k: ["--load-settings", str(machine)])
    monkeypatch.setattr(app, "_write_centered_stl_for_slicing", lambda *a, **k: pytest.fail("unused fallback"))
    monkeypatch.setattr(slice_geometry, "load", lambda *a, **k: pytest.fail("full STL reload"))
    monkeypatch.setattr(app, "_adopt_sliced_3mf_archive", lambda *a, **k: True)
    commands = []

    def studio(cmd, exe):
        commands.append(cmd)
        assert cmd[cmd.index("--arrange") + 1] == "0"
        points = np.concatenate(list(slice_stl.triangles(Path(cmd[-1]), 12))).reshape(-1, 3)
        low, high = points.min(0), points.max(0)
        np.testing.assert_allclose((low[:2] + high[:2]) / 2, [165 + x, 160 + y])
        assert low[2] == 0
        np.testing.assert_allclose(high - low, np.array([33, 17, 8]) * scale / 100, atol=2e-5)
        return SimpleNamespace(returncode=0), ""

    monkeypatch.setattr(app, "_run_bambu_with_runtime_fallback", studio)
    geometry = slice_geometry.transform(dict(sx=scale, sy=scale, sz=scale, x=x, y=y))
    app._slice_stl_to_gcode(source, output, geometry=geometry, debug_trace=[], bed_width_mm=330, bed_depth_mm=320)
    assert len(commands) == 1


def test_verbose_studio_log_keeps_both_ends():
    cmd = [sys.executable, "-c", "import sys; sys.stderr.write('first' + 'x'*2000000 + 'last')"]
    result, details = app._run_bambu_with_runtime_fallback(cmd, sys.executable)
    assert result.returncode == 0
    assert len(details) < 66000 and details.startswith("first") and details.endswith("last")


def test_only_confirmed_memory_kills_report_the_limit(monkeypatch):
    command = [sys.executable, "-c", "raise SystemExit(137)"]
    counts = iter([2, 2, 2, 3])
    monkeypatch.setattr(app, "_slice_oom_kills", lambda: next(counts))
    result, _ = app._run_bambu_with_runtime_fallback(command, sys.executable)
    assert result.returncode == 137
    with pytest.raises(MemoryError, match="RAM-loftet"):
        app._run_bambu_with_runtime_fallback(command, sys.executable)


def test_material_import_reads_face_colors_without_a_full_xml_tree(tmp_path, monkeypatch):
    source = tmp_path / "colored.3mf"
    cube = trimesh.creation.box(extents=[17, 15, 20])
    colors = {"0": 2, "3": 3, "11": 2}
    slice_geometry.painted_project(cube, colors, 3, source)
    monkeypatch.setattr(slice_geometry, "_read_model", lambda *a: pytest.fail("parsed an entire XML tree"))
    paint = {}
    mesh = slice_geometry.project_mesh(source, paint)
    np.testing.assert_array_equal(mesh.triangles, cube.triangles)
    assert paint == colors


def test_paint_shares_corners_but_separately_edited_parts_stay_independent(tmp_path, monkeypatch):
    source = tmp_path / "touching.stl"
    first = trimesh.creation.box(extents=[10, 10, 10])
    second = first.copy().apply_translation([10, 0, 0])
    trimesh.util.concatenate([first, second]).export(source)
    monkeypatch.setattr(slice_geometry, "_LARGE_STL_BYTES", 1)
    indexed = slice_geometry.load(source, weld=True)
    independent = slice_geometry.load(source)
    assert len(indexed.vertices) == 12 and len(independent.vertices) == 72
    np.testing.assert_array_equal(indexed.triangles, independent.triangles)
    geometry = slice_geometry.transform({"edits": [dict(part=1, matrix=[1, 0, 0, 5, 0, 1, 0, 0, 0, 0, 1, 0])]})
    geometry["volume_counts"] = [12, 12]
    target = tmp_path / "placed.stl"
    slice_geometry.place_stl(source, target, geometry, (0, 0, 0), (330, 320))
    left, right = np.split(np.concatenate(list(slice_stl.triangles(target, 24))), 2)
    assert left[:, :, 0].max() == 165 and right[:, :, 0].min() == 170


@pytest.mark.skipif(sys.platform != "linux", reason="Linux Studio launcher")
def test_private_scratch_survives_missing_progress_pipe_and_is_cleaned(monkeypatch):
    def unavailable(*args):
        raise OSError("no FIFO")

    monkeypatch.setattr(slice_progress.os, "mkfifo", unavailable)
    command = ["studio", "--slice", "1"]
    with slice_progress.observe(command, True) as (args, env, observer):
        assert args == command and observer is None
        scratch = Path(env["FJORD3D_SLICE_SCRATCH"])
        assert str(scratch) == env["TMPDIR"] and scratch.is_dir()
        (scratch / "temporary").touch()
    assert not scratch.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux Studio launcher")
@pytest.mark.parametrize("flag,enabled", [("--export-gcode", True), ("--slice", False)])
def test_scratch_does_not_depend_on_live_preview(flag, enabled):
    command = ["studio", flag, "1"]
    with slice_progress.observe(command, enabled) as (args, env, observer):
        assert args == command and observer is None
        scratch = Path(env["FJORD3D_SLICE_SCRATCH"])
        assert scratch.is_dir()
    assert not scratch.exists()
    with slice_progress.observe(["studio", "--help"], enabled) as (_, env, observer):
        assert env is None and observer is None
