"""Offline system preset audit. Run in the release image with network disabled."""

import argparse
import os
import re
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

import trimesh


def exercise(app, library, name, model, directory, catalog_only):
    p = library.stock_preset(name)
    import filament_profiles as fp

    info = fp.describe(p)
    for key in fp.TUNABLE & p.keys():
        fp.validate_setting(key, p[key], len(info["variants"]))
    copy = fp.resolve(
        {"name": "QA copy", "filament_cost": ["135"]}, p, library.machines, fp.system_scripts(library.root)
    )
    assert copy["filament_cost"] == ["135"]
    options = []
    for printer in info["printers"]:
        machine = library.machines[printer]
        for i, available in enumerate(machine["flows"]):
            if not (info["sides"] & (1 << i)):
                continue
            for key in available:
                if key in machine["filament_flows"].get(name, []):
                    options.append((printer, i + 1, key))
    if not options:
        raise ValueError("Ingen fælles flowtype")
    printer, side, flow = options[0]
    machine = library.machines[printer]
    if len(machine["limits"]) < 2:
        side = 0
    overrides = (
        app._apply_slice_print_nozzle_mapping_overrides({}, "right" if side == 2 else "left") if side else {}
    )
    flows = ["standard", "standard" if side else ""]
    flows[max(0, side - 1)] = flow
    if catalog_only:
        return
    with tempfile.TemporaryDirectory(dir=directory) as work:
        result = Path(work) / "test.gcode.3mf"
        app._slice_stl_to_gcode(
            model,
            result,
            printer,
            machine["process"],
            name,
            process_overrides=overrides,
            nozzle_left_flow=flows[0],
            nozzle_right_flow=flows[1],
            disable_legacy_retry=True,
            allow_support_override_fallback=False,
        )
        app.slice_materials.verify_single(result, printer, machine["process"], name, flows, side)
        with zipfile.ZipFile(result) as z:
            code = z.read("Metadata/plate_1.gcode")
            assert b"; FEATURE: Outer wall" in code
        settings = dict(re.findall(r"^; (\w+) = (.*)$", code.decode(), re.MULTILINE))
        variant = settings["filament_extruder_variant"].strip('"')
        slot = p["filament_extruder_variant"].index(variant)
        assert variant.endswith(" " + app.slice_materials.flow_name(flow))
        for key in (
            "filament_flow_ratio",
            "filament_max_volumetric_speed",
            "nozzle_temperature",
            "nozzle_temperature_initial_layer",
        ):
            values = p[key]
            if values[slot if len(values) > 1 else 0] == "nil":
                continue
            expected = float(values[slot if len(values) > 1 else 0])
            actual = float(settings[key])
            if abs(expected - actual) > 0.00011:
                raise ValueError(f"{key} {expected} -> {actual}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog", action="store_true", help="Validate every preset and route without generating toolpaths"
    )
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as work:
        for key in ("DATA_DIR", "UPLOAD_ROOT", "TUS_TMP_DIR", "THUMBS_DIR"):
            os.environ[key] = str(Path(work) / key)
        import app
        import filament_profiles

        app._ensure_storage_dirs()
        app.init_db()
        model = Path(work) / "box.stl"
        trimesh.creation.box(extents=[16, 12, 4]).export(model)
        with closing(app.get_conn()) as db:
            audit(app, filament_profiles.Library(app, db, 1), model, work, args.catalog)


def audit(app, profiles, model, work, catalog_only):
    assert len(profiles.stock) >= 2247, "Bundled BBL filament catalog is incomplete"
    subset = sorted(profiles.stock)
    if os.environ.get("CHECK_MATCH"):
        subset = [n for n in subset if re.search(os.environ["CHECK_MATCH"], n)]
    shard = int(os.getenv("CHECK_SHARD", "0"))
    subset = subset[shard :: int(os.getenv("CHECK_SHARDS", "1"))]
    assert subset, "No stock profiles selected"
    print(len(subset), "standard profiles")
    failed = 0
    for i, name in enumerate(subset, 1):
        try:
            exercise(app, profiles, name, model, work, catalog_only)
        except Exception as exc:  # noqa: BLE001 - report all broken profiles in the same run
            failed += 1
            print("FAIL", name, "|", type(exc).__name__, str(exc)[:240].replace("\n", " "), flush=True)
        if i % 50 == 0:
            print(i, "/", len(subset), failed, "failures", flush=True)
    print(f"{len(subset) - failed}/{len(subset)} passed")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
