"""Extended Docker regression for installed printer/diameter presets and routing."""
import argparse
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import zipfile
from xml.etree import ElementTree

import trimesh


def filament(profile, flow="", side=""):
    if flow in {"tpu_high_flow", "tpu285"}:
        for name in profile["filaments"]:
            if flow in profile["filament_flows"].get(name, []) and (
                    profile["filament_sides"].get(name, 3) & (2 if side == "right" else 1)):
                return name
        raise ValueError(f"No {flow} filament for {profile['model']} {profile['diameter']}")
    for material in ("Bambu PLA Basic", "Generic PLA", "Bambu PLA Matte", "Bambu PLA"):
        for name in profile["filaments"]:
            if name.split(" @")[0] == material:
                return name
    raise ValueError(f"No PLA profile for {profile['model']} {profile['diameter']}")


def run(app, machines, model, sizes, side="", flow="", geometry=None, overrides=None, source=None, process=None):
    names = [f"{model} {size} nozzle" for size in sizes]
    presets = [machines[name] for name in names]
    rows = [dict(diameter=m["diameter"], profile=filament(m, flow[i] if isinstance(flow, tuple) else flow, side),
                 color=f"#{i+1:02X}88CC")
            for i, m in enumerate(presets)]
    selection = dict(printer_profile=names[0], print_profile=process or presets[0]["process"],
                     filament_profile=rows[0]["profile"], nozzle_left_diameter=sizes[0],
                     nozzle_left_flow=flow, process_overrides=overrides or {}, geometry=geometry or {})
    if len(rows) > 1:
        selection["plate"] = dict(rows=rows)
        if isinstance(flow, tuple):
            selection["nozzle_left_flow"] = flow[0]
            for row, value in zip(rows,flow):
                row["flow"] = value
    elif side:
        selection.update(print_nozzle=side, nozzle_right_diameter=sizes[0],
                         nozzle_left_flow=flow if side == "left" else "standard",
                         nozzle_right_flow=flow if side == "right" else "standard")
    if source is None:
        source = app.UPLOAD_ROOT / "part.stl"
        if not source.exists():
            trimesh.creation.box(extents=[16,12,4]).export(source)
    record = app.upsert_file_record("", source.name, source, "matrix", None)
    uid = record["id"]
    admin = SimpleNamespace(is_admin=True, username="matrix", id=1)
    with app.app.test_request_context(method="POST", json=selection), patch.object(app, "current_user", admin), \
            patch.object(app, "_start_slice_worker_if_needed"):
        response = app.app.make_response(app.api_file_slice.__wrapped__(uid))
        assert response.status_code == 200 and response.get_json()["queued"], response.get_json()
    app._process_slice_job_payload(app._next_slice_job())
    with app.app.test_request_context(), patch.object(app, "current_user", admin):
        result = app.api_file_slice_result.__wrapped__(uid).get_json()
        assert result["source"]["slice_status"] == "ready", result["source"]
        item = result["item"]
        assert item["filename"].endswith(".gcode.3mf"), item
        response = app.api_file_download.__wrapped__(item["id"])
        try:
            assert response.status_code == 200
            with zipfile.ZipFile(io.BytesIO(b"".join(response.response))) as archive:
                assert archive.testzip() is None
                config = json.loads(archive.read("Metadata/project_settings.config"))
                info = ElementTree.fromstring(archive.read("Metadata/slice_info.config"))
                for item in info.findall("plate/filament"):
                    i = int(item.get("id")) - 1
                    expected = flow[i] if isinstance(flow,tuple) else flow
                    assert item.get("volume_type") == app.slice_materials.flow_name(expected), item.attrib
                code = archive.read("Metadata/plate_1.gcode")
                checksum = archive.read("Metadata/plate_1.gcode.md5").decode().strip().lower()
                assert hashlib.md5(code).hexdigest() == checksum
        finally:
            response.close()
    settings = dict(re.findall(r"^; (\w+) = (.*)$", code.decode(), re.M))
    assert settings["printer_model"] == model, settings["printer_model"]
    assert config["printer_settings_id"] == names[0], config["printer_settings_id"]
    assert config["print_settings_id"] == selection["print_profile"], config["print_settings_id"]
    assert config["filament_settings_id"] == [r["profile"] for r in rows], config["filament_settings_id"]
    # The archive can have correct nozzle metadata while still silently
    # applying the Standard temperatures and flow from the first variant.
    check_filament_values(app, rows, info, settings)
    if process:
        exe = app._resolve_bambustudio_executable()
        folder = app._find_bambu_profile_root(exe) / "process"
        path = app._pick_profile_json(folder, process, fallback_first=False)
        data, _ = app._resolve_effective_slicer_profile_payload(exe, path, "process")
        for key in ("layer_height", "initial_layer_print_height", "sparse_infill_density",
                    "wall_loops", "top_shell_layers", "bottom_shell_layers", "enable_support"):
            if key in data:
                assert settings[key] == str(data[key]), (key, data[key], settings[key])
    assert b"; FEATURE: Outer wall" in code
    if len(rows)==1:
        assert set(settings["nozzle_diameter"].split(",")) == {sizes[0]}, settings["nozzle_diameter"]
        if side:
            assert settings["filament_map"] == ("1" if side=="left" else "2"), settings["filament_map"]
    else:
        tools = set(re.findall(r"^T(\d+)\b", code.decode(), re.M))
        assert set(map(str,range(len(rows)))) <= tools, tools
    return settings


def check_filament_values(app, rows, info, settings):
    exe = app._resolve_bambustudio_executable()
    folder = app._find_bambu_profile_root(exe) / "filament"
    selected = settings["filament_extruder_variant"].replace('"', "").split(";")
    assert len(selected) == len(rows)
    for part in info.findall("plate/filament"):
        i = int(part.get("id")) - 1
        path = app._pick_profile_json(folder, rows[i]["profile"], fallback_first=False)
        data, _ = app._resolve_effective_slicer_profile_payload(exe, path, "filament")
        variant = selected[i]
        assert variant.endswith(" " + part.get("volume_type")), variant
        index = data["filament_extruder_variant"].index(variant)
        for key in ("filament_flow_ratio", "filament_max_volumetric_speed", "nozzle_temperature",
                    "nozzle_temperature_initial_layer"):
            values = data[key]
            expected = float(values[index] if len(values) > 1 else values[0])
            actual = float(settings[key].split(",")[i])
            assert abs(expected - actual) < 0.0001, (key, variant, expected, actual)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", default="all", choices=("all","single","mixed","capacity","flow","advanced","process"))
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as tmp:
        for key in ("DATA_DIR", "UPLOAD_ROOT", "TUS_TMP_DIR", "THUMBS_DIR"):
            os.environ[key] = str(Path(tmp) / key)
        import app
        app._ensure_storage_dirs()
        app.init_db()
        profiles = app._read_bambustudio_profiles()
        machines = app._slice_machine_catalog(profiles)
        # Match the pinned engine's actual printable areas even for profiles
        # that inherit their build plate several levels up the chain.
        # Asymmetric strips of the bed reachable by just one nozzle.
        # These are independent expectations for the pinned Studio profiles.
        margins = {"Bambu Lab H2D": (25, 25), "Bambu Lab H2D Pro": (25, 25),
                   "Bambu Lab H2C": (25, 5), "Bambu Lab X2D": (20.5, 0)}
        for name, machine in machines.items():
            path = Path(profiles["profile_root"]) / "machine" / (name + ".json")
            payload, _ = app._resolve_effective_slicer_profile_payload(
                app._resolve_bambustudio_executable(), str(path), "machine")
            width, depth = app._extract_printer_bed_size_mm(payload)
            height = float(payload["printable_height"])
            expected = dict(width_mm=width, depth_mm=depth, height_mm=height)
            if machine["model"] in margins:
                left, right = margins[machine["model"]]
                expected.update(left_only_mm=left, right_only_mm=right)
            actual = profiles["printer_beds"][name]
            assert actual == expected, (name, actual, expected)
        print(len(machines), "build volumes verified")
        cases = []
        dual = {"Bambu Lab H2D", "Bambu Lab H2D Pro", "Bambu Lab H2C", "Bambu Lab X2D"}
        if args.group in ("all","single"):
            for m in machines.values():
                for side in (("left","right") if m["model"] in dual else ("",)):
                    cases.append((m["model"],(m["diameter"],),side))
        if args.group in ("all","mixed"):
            for model in sorted({m["model"] for m in machines.values() if m["mixed"]}):
                sizes = sorted(m["diameter"] for m in machines.values() if m["model"]==model and m["mixed"])
                for pair in itertools.permutations(sizes,2):
                    cases.append((model,pair,""))
        if args.group in ("all","capacity"):
            for m in machines.values():
                if m["diameter"]=="0.4":
                    cases.append((m["model"], ("0.4",)*m["capacity"],""))
        cases = [(*case, "") for case in cases]
        if args.group in ("all","flow"):
            for m in machines.values():
                for index, supported in enumerate(m["high_flow"]):
                    if supported:
                        side = ("left","right")[index] if m["model"] in dual else ""
                        cases.append((m["model"],(m["diameter"],),side,"high_flow"))
                if m["diameter"] != "0.4" or not all(m["high_flow"]) or not m["high_flow"]:
                    continue
                count = m["capacity"]
                sizes = ("0.4",) * count
                high = "high_flow"
                cases.append((m["model"],sizes,"",(high,)*count))
                if m["limits"] != [1]:
                    alternating = tuple(high if i%2 else "standard" for i in range(count))
                    cases.append((m["model"],sizes,"",alternating))
                    if m["mixed"] and count>2:
                        cases.append((m["model"],("0.4","0.6","0.8"),"",alternating[:3]))
        if args.group in ("all", "advanced"):
            for m in machines.values():
                for index, options in enumerate(m["flows"]):
                    for key in options:
                        if key in {"standard", "high_flow"}:
                            continue
                        side = ("left", "right")[index] if m["model"] in dual else ""
                        cases.append((m["model"], (m["diameter"],), side, key))
                if not m["mixed"] or m["model"] not in dual:
                    continue
                for other in machines.values():
                    if other["model"] != m["model"] or not other["mixed"] or m["diameter"] == other["diameter"]:
                        continue
                    for flows in itertools.product(m["flows"][0], other["flows"][1]):
                        if "tpu_high_flow" in flows or set(flows) == {"standard"}:
                            continue
                        cases.append((m["model"],(m["diameter"],other["diameter"]),"",flows))
        cases = [(*case, None) for case in cases]
        if args.group in ("all", "process"):
            covered = set()
            for m in machines.values():
                for process in m["processes"]:
                    side = "left" if m["model"] in dual else ""
                    cases.append((m["model"], (m["diameter"],), side, "", process))
                    covered.add(process)
            assert covered == set(profiles["print_profiles"]) and len(covered) >= 265
        assert cases
        failed = 0
        for model, sizes, side, flow, process in cases:
            try:
                run(app,machines,model,sizes,side,flow,process=process)
                print("OK",model,sizes,side,flow,process or "",flush=True)
            except Exception as exc:
                failed += 1
                print("FAIL",model,sizes,side,flow,process or "",type(exc).__name__,repr(str(exc))[:800],flush=True)
        # A published plate also queues a thumbnail. Let its database write
        # finish before TemporaryDirectory removes the test storage.
        app.THUMB_QUEUE.join()
        print(f"{len(cases)-failed}/{len(cases)} passed")
        if failed:
            raise SystemExit(1)


if __name__=="__main__":
    main()
