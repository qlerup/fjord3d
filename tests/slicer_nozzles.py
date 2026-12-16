"""Exercise the installed H3C Studio engine without a printer or network."""

import json
import re
import tempfile
import zipfile
from pathlib import Path

import trimesh

import slice_geometry
import slice_materials
import slice_nozzles as nozzle

MACHINE = "Bambu Lab H3C 0.2 nozzle"
PROCESS = "0.10mm Standard @BBL H3C 0.2 nozzle"


def striped_project(path):
    """Local fixture with a height range. Never forward uploaded project options."""
    slice_geometry.painted_project(trimesh.creation.box(extents=[28, 24, 7]), {}, 3, path)
    with zipfile.ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, re.sub(b' paint_color="[^"]+"', b"", data))
        archive.writestr(
            "Metadata/layer_config_ranges.xml",
            """
            <objects><object id="1"><range min_z="0.6" max_z="0.9">
            <option opt_key="layer_height">0.1</option>
            <option opt_key="wall_filament">3</option>
            <option opt_key="sparse_infill_filament">2</option>
            <option opt_key="solid_infill_filament">1</option>
            </range></object></objects>""",
        )


class StripeProbe(nozzle.Paths):
    """Compare every extruded wall with the fixture, independent of Studio comments about colour."""

    def __init__(self, plan):
        super().__init__(plan)
        self.roles = self.roles.copy()
        self.walls, self.sparse = {}, {}

    def deposit(self, z, x, y):
        layer = round(z, 3)
        if nozzle.FEATURES.get(self.feature) == nozzle.WALL:
            self.roles[nozzle.WALL] = 3 if 0.6 < layer <= 0.9 else 1
            assert self.height == 0.1
            self.walls[layer] = self.rows[self.tool]["color"]
        if self.feature == "Sparse infill":
            self.sparse.setdefault(layer, set()).add(self.height)
        super().deposit(z, x, y)


def exercise(app, machines):
    rows = [
        {"diameter": size, "color": color, "profile": f"Bambu PLA Basic @BBL H3C {size} nozzle"}
        for size, color in [("0.2", "#008833"), ("0.8", "#000000"), ("0.2", "#F12010")]
    ]
    roles = dict(zip(slice_materials.ROLES, (1, 2, 1, 1, 3), strict=True))
    sizes = {k: rows[n - 1]["diameter"] for k, n in roles.items()}
    request = {"rows": rows, "roles": roles, "nozzle_slots": [1, 3, 2], "nozzle_regions": sizes}
    plan = slice_materials.prepare(request, MACHINE, machines, rows[0]["profile"], PROCESS, {})
    exe = app._resolve_bambustudio_executable()
    machine, process, _ = app._resolve_selected_profile_jsons(
        exe, MACHINE, PROCESS, "", auto_pick_when_blank=False
    )
    config = json.loads(Path(process).read_text())
    config.update(
        sparse_infill_density="20%",
        sparse_infill_pattern="zig-zag",
        wall_loops="3",
        enable_support="1",
        support_on_build_plate_only="1",
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        preset = root / "process.json"
        preset.write_text(json.dumps(config))
        settings = machine + ";" + str(preset)
        source, output = root / "overhang.stl", root / "support.gcode.3mf"
        stem = trimesh.creation.box(extents=[28, 25, 7])
        top = trimesh.creation.box(extents=[56, 25, 3]).apply_translation([0, 0, 5])
        trimesh.util.concatenate([stem, top]).export(source)
        app._slice_material_plate(exe, plan, settings, source, output)
        report = nozzle.verify(output, plan)
        regions = report["regions"]
        assert [r["slot"] for r in regions] == [1, 1, 3, 1, 2], report
        assert [r["heights"] for r in regions] == [[0.1], [0.1], [0.4], [0.1], [0.1]], report
        assert report["tower_trips"] and report["switches"] and report["min_hop"] > 0
        print("OK H3C distinct support interface, 0.10 mm walls, 0.40 mm infill", report)

        # A controlled Studio-only experiment. A height range owns the red
        # wall tool here. This is separate from the UI's fixed region plan.
        config.update(enable_support="0", support_on_build_plate_only="0")
        preset.write_text(json.dumps(config))
        plan["roles"][nozzle.INTERFACE] = 1
        source, output = root / "stripes.3mf", root / "stripes.gcode.3mf"
        striped_project(source)
        app._slice_material_plate(exe, plan, settings, source, output)
        probe = StripeProbe(plan)
        with zipfile.ZipFile(output) as archive, archive.open("Metadata/plate_1.gcode") as code:
            for line in code:
                probe.line(line)
        result = probe.result()
        assert result["min_hop"] > 0 and result["tower_trips"] and result["switches"]
        assert [probe.walls[i / 10] for i in range(5, 10)] == ["#008833"] * 2 + ["#F12010"] * 3
        # The 0.50 mm bead spans the five wall layers, but there is also a
        # 0.20 mm pass inside the same interval. Never claim one pass per five.
        interval = {z: h for z, h in probe.sparse.items() if 0.4 < z <= 0.9}
        assert interval == {0.6: {0.2}, 0.9: {0.5}}, interval
        print("OK H3C two green then three red walls, actual black infill (Z: heights)", interval)
