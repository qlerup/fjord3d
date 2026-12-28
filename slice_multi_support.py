"""Combine Studio's native per-object support layers before it plans G-code.

Only use caches created by this job. An imported 3MF never supplies cache data.
"""
import json
import math
import mmap
from pathlib import Path
import tempfile

import manifold3d as md
import numpy as np


INVALID = "Bambu Studio kunne ikke kombinere støttelagene. Kontrollér pladen og supportindstillingerne."


def _islands(layer):
    # Studio stores XY as integer coordinates. Keep those units throughout.
    contours = []
    for island in layer["support_islands"]:
        for ring in [island["contour"], *island["holes"]]:
            contours.append(np.asarray(ring, dtype=float).reshape(-1, 2))
    if not contours and layer["support_fills"]["entities"]:
        raise ValueError(INVALID)
    return md.CrossSection(contours) if contours else md.CrossSection()


def merge_layers(tree, normal):
    """Keep ordered extrusion collections intact and reject intersecting supports."""
    if not all(any(row["support_fills"]["entities"] for row in rows) for rows in (tree, normal)):
        raise ValueError("Begge pensler skal ramme et udhæng, hvor Studio kan danne support.")
    merged = {}
    for layer in [*tree, *normal]:
        z = round(layer["print_z"], 6)
        if z not in merged:
            merged[z] = layer
            continue
        target = merged[z]
        if not math.isclose(target["height"], layer["height"], abs_tol=1e-6):
            raise ValueError(INVALID)
        if not (_islands(target) ^ _islands(layer)).is_empty():
            raise ValueError("Normal og træsupport overlapper ved Z = %g mm. Øg afstanden mellem områderne." % z)
        target["support_fills"]["entities"].extend(layer["support_fills"]["entities"])
        target["support_islands"].extend(layer["support_islands"])
        target["interface_id"] = max(target["interface_id"], layer["interface_id"])
    result = []
    last = 0
    for z, row in sorted(merged.items()):
        if z - row["height"] < last - 1e-5:
            raise ValueError(INVALID)
        row["layer_id"] = len(result)
        result.append(row)
        last = z
    return result


def _read_cache(path):
    # The model toolpaths can be much larger than the support data. Leave
    # those bytes untouched and only decode the final fields of Studio's JSON.
    with path.open("rb") as src, mmap.mmap(src.fileno(), 0, access=mmap.ACCESS_READ) as data:
        start = data.rfind(b'"name"')
        if start < 0 or len(data) - start > 96 * 1024**2:
            raise ValueError("Ukendt eller for stor supportfil fra Bambu Studio.")
        tail = json.loads(b"{" + data[start:])
        return start, tail


def _combine(primary, secondary, expected):
    pending = set(expected)
    for path in primary.glob("obj_*.json"):
        start, data = _read_cache(path)
        if data["name"] not in pending:
            continue
        # The filename encodes the Studio instance ID, region count and hash.
        peer = secondary / path.name
        if not peer.is_file():
            raise ValueError(INVALID)
        _, other = _read_cache(peer)
        if data["name"] != other["name"]:
            raise ValueError(INVALID)
        data["support_layers"] = merge_layers(data["support_layers"], other["support_layers"])
        with path.open("r+b") as output:
            output.seek(start)
            output.write(json.dumps(data, separators=(",", ":"), allow_nan=False).encode()[1:])
            output.truncate()
        pending.remove(data["name"])
    if pending:
        raise ValueError(INVALID)


def run(command, executable, invoke, extra):
    """Run normal jobs unchanged. For mixed paint, Studio still plans all travel,
    nozzle changes, adhesion, speeds and extrusion in one final native pass.
    """
    if not extra:
        return invoke(command, executable)
    source, expected = extra
    export = command.index("--export-3mf")
    archive = Path(command[export + 1])
    if command[export+3:] or "--arrange" not in command or command[command.index("--arrange")+1] != "0":
        raise ValueError("Multi support kræver faste placeringer på pladen.")

    with tempfile.TemporaryDirectory(dir=archive.parent, prefix="supports-") as tmp:
        def stage(folder, model, options):
            folder.mkdir()
            # Studio executes actions in argument order. Cache options must
            # precede --slice. With --outputdir, export names are relative.
            cmd = [command[0], *options, "--outputdir", str(folder),
                   "--independent-support-layer-height=0", *command[1:export],
                   "--export-3mf", archive.name, str(model)]
            proc, details = invoke(cmd, executable)
            if proc.returncode or not (folder / archive.name).is_file():
                raise ValueError(INVALID + " " + details[-400:])
            return proc, details

        tree, normal, final, check = (Path(tmp) / s for s in ("tree", "normal", "final", "check"))
        stage(tree, command[-1], ["--export-slicedata", str(tree)])
        stage(normal, source, ["--export-slicedata", str(normal)])
        try:
            _combine(tree / "1", normal / "1", expected)
            check.mkdir()
            result = stage(final, command[-1], ["--load-slicedata", str(tree), "--export-slicedata", str(check)])
            # Studio silently reslices on a cache miss. It exports only objects
            # recomputed in this pass. Never publish a single-type fallback.
            report = json.loads((final / "result.json").read_bytes())
            plate, = report["sliced_plates"]
            if (plate["obj_cached_cnt"] != 0 or plate["times"]["sliced_time_with_cache"] <= 0
                    or any(check.rglob("obj_*.json"))):
                raise ValueError(INVALID)
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError(INVALID) from error
        (final / archive.name).replace(archive)
        return result
