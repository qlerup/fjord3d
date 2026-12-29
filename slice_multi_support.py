"""Combine Studio's native per-object support layers before it plans G-code.

Only use caches created by this job. An imported 3MF never supplies cache data.
"""
import json
import math
import mmap
from pathlib import Path
import tempfile

from shapely import LineString, MultiLineString, Polygon, get_parts, set_precision, union_all
from shapely.geometry.polygon import orient
from shapely.errors import GEOSException
import numpy as np


INVALID = "Bambu Studio kunne ikke kombinere støttelagene. Kontrollér pladen og supportindstillingerne."


# Bambu Studio 2.9 cache XY is scaled by 1e5, while widths and Z are mm.
XY = 100_000
CLEARANCE = .2 * XY
# Compensate for polygonal round joins and integer rounding at cut ends.
ROUNDING_MARGIN = .005 * XY


def _islands(layer):
    shapes = []
    for island in layer["support_islands"]:
        shell = np.asarray(island["contour"]).reshape(-1, 2)
        holes = [np.asarray(ring).reshape(-1, 2) for ring in island["holes"]]
        polygon = Polygon(shell, holes)
        if not polygon.is_valid:
            # Studio can fold a contour back across itself at a branch tip.
            # Clean only the clipping mask, never the original extrusion paths.
            fixed = polygon.buffer(0)
            if (fixed.geom_type != "Polygon" or fixed.is_empty or not fixed.is_valid
                    or len(fixed.interiors) != len(polygon.interiors)
                    or not math.isclose(fixed.area, polygon.area, rel_tol=1e-5)
                    or abs(fixed.area - polygon.area) > .0001 * XY**2):
                raise ValueError(INVALID)
            polygon = fixed
        shapes.append(polygon)
    if not shapes and layer["support_fills"]["entities"]:
        raise ValueError(INVALID)
    return union_all(shapes)


def _paths(entities):
    for entity in entities:
        if entity["entity_type"] == "collection":
            yield from _paths(entity["entities"])
        else:
            yield from entity["paths"]


def _line(path):
    return LineString(np.asarray(path["polyline"]["points"]).reshape(-1, 2))


def _flat(coords):
    return np.rint(coords).astype(np.int64).ravel().tolist()


def _cut_entities(entities, keepout, masks):
    # Every break must be a separate extrusion entity. Otherwise Studio can
    # join the two cut ends with an extruding move through the tree.
    for entity in entities:
        if entity["entity_type"] == "collection":
            children = list(_cut_entities(entity["entities"], keepout, masks))
            if children:
                yield dict(entity, entities=children)
            continue
        if entity["entity_type"] != "path" or len(entity["paths"]) != 1:
            raise ValueError(INVALID)
        path, = entity["paths"]
        width = path["width"] * XY
        if width <= 0 or not math.isfinite(width):
            raise ValueError(INVALID)
        if width not in masks:
            masks[width] = keepout.buffer(width / 2 + ROUNDING_MARGIN)
        mask = masks[width]
        line = _line(path)
        if line.disjoint(mask):
            yield entity
            continue
        for part in get_parts(line.difference(mask)):
            if part.geom_type != "LineString" or part.length < width:
                continue
            points = _flat(part.coords)
            # Old fitted arcs refer to indices before clipping.
            fitting = [dict(start_index=0, end_index=len(points)//2 - 1, path_type=1)]
            clipped = dict(path, polyline=dict(points=points, arc_fitting=fitting))
            yield dict(entity, paths=[clipped])


def _clear_tree(tree, normal):
    trunk, support = _islands(tree), _islands(normal)
    if trunk.is_empty or support.is_empty:
        return normal
    # Include bead widths even when a brim extends outside its island.
    by_width = {}
    for path in _paths(tree["support_fills"]["entities"]):
        if not math.isfinite(path["width"]) or path["width"] <= 0:
            raise ValueError(INVALID)
        by_width.setdefault(path["width"], []).append(_line(path))
    keepout = union_all([trunk, *(MultiLineString(lines).buffer(width * XY / 2)
                                 for width, lines in by_width.items())]).buffer(CLEARANCE)
    fills = normal["support_fills"]
    entities = list(_cut_entities(fills["entities"], keepout, {}))
    if not entities:
        return dict(normal, support_islands=[], support_fills=dict(fills, entities=[]))
    if support.disjoint(keepout) and entities == fills["entities"]:
        return normal
    islands = []
    for polygon in get_parts(set_precision(support.difference(keepout), 1)):
        if polygon.is_empty:
            continue
        shape = orient(polygon, sign=1)
        islands.append(dict(contour=_flat(shape.exterior.coords[:-1]),
                            holes=[_flat(ring.coords[:-1]) for ring in shape.interiors]))
    if not islands:
        raise ValueError(INVALID)
    return dict(normal, support_islands=islands, support_fills=dict(fills, entities=entities))


def merge_layers(tree, normal):
    """Give tree support priority and trim normal support at matching heights."""
    if not all(any(row["support_fills"]["entities"] for row in rows) for rows in (tree, normal)):
        raise ValueError("Begge pensler skal ramme et udhæng, hvor Studio kan danne support.")
    merged = {round(row["print_z"], 6): row for row in tree}
    if len(merged) != len(tree) or len({round(row["print_z"], 6) for row in normal}) != len(normal):
        raise ValueError(INVALID)
    kept_normal = False
    for layer in normal:
        z = round(layer["print_z"], 6)
        if z not in merged:
            merged[z] = layer
            kept_normal |= bool(layer["support_fills"]["entities"])
            continue
        target = merged[z]
        if not math.isclose(target["height"], layer["height"], abs_tol=1e-6):
            raise ValueError(INVALID)
        try:
            layer = _clear_tree(target, layer)
        except (GEOSException, KeyError, TypeError, ValueError) as error:
            raise ValueError("Støttelagene overlapper eller kan ikke opdeles sikkert ved Z = %g mm." % z) from error
        kept_normal |= bool(layer["support_fills"]["entities"])
        target = dict(target, support_islands=list(target["support_islands"]),
                      support_fills=dict(target["support_fills"], entities=list(target["support_fills"]["entities"])))
        merged[z] = target
        target["support_fills"]["entities"].extend(layer["support_fills"]["entities"])
        target["support_islands"].extend(layer["support_islands"])
        target["interface_id"] = max(target["interface_id"], layer["interface_id"])
    if not kept_normal:
        raise ValueError("Støtterne overlapper helt. Der er ikke plads til normal support.")
    result = []
    last = 0
    for z, row in sorted(merged.items()):
        if z - row["height"] < last - 1e-5:
            raise ValueError(INVALID)
        result.append(dict(row, layer_id=len(result)))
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
