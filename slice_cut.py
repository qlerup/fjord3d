"""Bounded solid-model cutting worker. All dimensions are in printable mm."""

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

# Set affinity before the geometry libraries initialise native thread pools.
if __name__ == "__main__" and sys.platform == "linux":
    import ctypes
    import resource
    import signal

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Kill the child if the queue process holding the lock dies. Check for
    # parent death during startup, before PR_SET_PDEATHSIG could take effect.
    if "FJORD_CUT_PARENT" in os.environ and (
        ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0)
        or os.getppid() != int(os.environ["FJORD_CUT_PARENT"])
    ):
        sys.exit(1)
    cpus = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, cpus[: int(os.environ.get("FJORD_CUT_CPUS", "2"))])
    os.nice(8)

import manifold3d as md
import numpy as np
import trimesh

import slice_geometry as geometry
import slice_partition as partition
import slice_repair
import slice_staged
import slice_stl
from slice_connectors import (
    AXES,
    MAX_PINS,
    CutError,
    Joint,
    bounds,
    contains,
    envelope,
    feature,
    horizontal,
    number,
    pin,
    propose,
)


def solid_of(mesh):
    if (
        not isinstance(mesh, trimesh.Trimesh)
        or not 1 <= len(mesh.faces) <= geometry.MAX_FACES
        or not np.isfinite(mesh.vertices).all()
        or np.max(np.abs(mesh.vertices)) > 1e6
    ):
        raise CutError("Vælg en gyldig model med højst 2.000.000 trekanter.")

    def convert():
        data = md.Mesh(
            np.ascontiguousarray(mesh.vertices, dtype=np.float32),
            np.ascontiguousarray(mesh.faces, dtype=np.uint32),
        )
        data.merge()  # STL has independent vertices for each triangle.
        return md.Manifold(data)

    body = convert()
    if body.status() != md.Error.NoError or body.is_empty() or body.volume() <= 0:
        raise CutError("Modellen har åbne kanter eller fejl i overfladen. Reparér modellen før snittet.")
    return body


def mesh_of(body):
    if body.status() != md.Error.NoError or body.is_empty() or body.volume() <= 0:
        raise CutError("Snittet giver en tom eller ugyldig del. Flyt snitplanet eller samlingerne.")
    if body.num_tri() > geometry.MAX_FACES:
        raise CutError("En del efter snittet har flere end 2.000.000 trekanter.")
    data = body.to_mesh64()
    return trimesh.Trimesh(vertices=data.vert_properties[:, :3], faces=data.tri_verts, process=False)


def _print_mesh(model):
    """Preserve distinct indexed fans when STL rounds to coincident corners.

    Manifold can separate a pinched surface into two vertices at exactly
    the same location. STL has no vertex indices. A subsequent weld would
    merge those fans again. Move only such duplicates toward their own
    neighbours, by a few float32 units and never outside the original box.
    """
    v = np.array(model.vertices, dtype=np.float32, order="C", copy=True)
    f = np.asarray(model.faces)
    v[v == 0] = 0
    _, inverse, counts = np.unique(v.view("V12").ravel(), return_inverse=True, return_counts=True)
    mask = counts[inverse] > 1
    if mask.any():
        ids = np.flatnonzero(mask)
        if len(ids) > 20000:
            raise CutError("For mange sammenfaldende punkter. Kontrollér modellens overflade.")
        # Accumulate neighbouring positions only for the affected corners.
        neighbours = np.zeros_like(v, dtype="d")
        for i in range(3):
            adjacent = f[mask[f[:, i]]]
            np.add.at(
                neighbours,
                adjacent[:, i],
                v[adjacent[:, i - 1]] + v[adjacent[:, i - 2]] - 2 * v[adjacent[:, i]],
            )
        low, high = v.min(0), v.max(0)
        occupied = set()
        for i in ids:
            xyz = v[i]
            key = tuple(xyz)
            if key in occupied:
                direction = neighbours[i]
                length = np.linalg.norm(direction)
                if length:
                    direction /= length
                for n in range(1, 9):
                    trial = np.clip(xyz + direction * n * 0.00001, low, high).astype("f")
                    if tuple(trial) not in occupied:
                        xyz[:] = trial
                        break
            occupied.add(tuple(xyz))
    keep = np.ones(len(f), dtype=bool)
    for i in range(3):
        keep &= np.any(v[f[:, i]] != v[f[:, i - 1]], axis=1)
    return trimesh.Trimesh(v, f[keep], process=False)


def join(parts, body, options, axes, plane):
    if options.get("mode", "none") == "none":
        return None
    spec = Joint.read(options)
    pins = options.get("pins")
    if not isinstance(pins, list) or not 1 <= len(pins) <= MAX_PINS:
        raise CutError(f"Placér mellem 1 og {MAX_PINS} samlinger på snitfladen.")
    axis, u, v = axes
    center = bounds(body).mean(axis=0)
    center[axis] = plane
    envelopes = []
    for i, point in enumerate(pins, 1):
        if not isinstance(point, list) or len(point) != 2:
            raise CutError("Ugyldig placering af samlingen.")
        position = center.copy()
        for index, value in zip((u, v), point, strict=True):
            position[index] += number(value, -10000, 10000, "Placering")
        volume = envelope(axes, position, spec)
        if not contains(body, volume):
            raise CutError(
                f"Samling {i} går uden for modellen eller har under {spec.wall:g} mm væg. Flyt den, eller reducér diameter eller dybde."
            )
        if any((volume ^ other).volume() > 1e-7 for other in envelopes):
            raise CutError(f"Samling {i} ligger for tæt på en anden samling.")
        envelopes.append(volume)
        for side in ("a", "b"):
            tool = feature(axes, position, spec, side)
            parts[side] = parts[side] - tool if spec.socket(side) else parts[side] + tool
    if spec.mode == "dowel":
        parts["pins"] = pin(spec.shape, spec.diameter / 2, 2 * spec.depth)
    return spec.side if spec.mode == "plug" else None


def prepared(mesh, options):
    rotation = options.get("rotation", {})
    if not isinstance(rotation, dict):
        raise CutError("Ugyldig rotation.")
    angles = [number(rotation.get(k, 0), -180, 180, "Rotation") for k in "xyz"]
    try:
        params = geometry.transform(options.get("geometry", {}))
        # UI offsets are relative to the transformed bounding box. Moving the
        # model on the bed must not change the cut or the new file's origin.
        params["x"] = params["y"] = 0
        geometry.arrange(mesh, params, angles, None)
    except ValueError as exc:
        raise CutError("Kontrollér modellens skalering og dimensioner.") from exc
    return solid_of(mesh)


def section(mesh, options):
    axis_name = options.get("axis", "z")
    if axis_name not in tuple(AXES):
        raise CutError("Vælg en gyldig snitakse.")
    axes = AXES[axis_name]
    axis = axes[0]
    body = prepared(mesh, options)
    low, high = bounds(body)
    offset = number(options.get("offset"), 0.01, high[axis] - low[axis] - 0.01, "Snitposition")
    normal = np.eye(3)[axis]
    plane = low[axis] + offset
    return body, axes, plane, normal


def auto_pins(mesh, options):
    body, axes, plane, _ = section(mesh, options)
    axis, u, v = axes
    spec = Joint.read(options, auto=True)
    local = horizontal(body, axes)
    center = bounds(body).mean(axis=0)
    center[axis] = plane

    def valid(choice, xy):
        point = center.copy()
        point[[u, v]] = xy
        return contains(body, envelope(axes, point, choice))

    chosen, points, _ = propose(local, local, plane, spec, valid)
    if not points:
        raise CutError(
            f"Ingen plads til en sikker samling med {spec.wall:g} mm væg. Flyt snittet, eller skift side."
        )
    return {
        "pins": [(xy - center[[u, v]]).round(5).tolist() for xy in points],
        "diameter": chosen.diameter,
        "depth": chosen.depth,
    }


def cut(mesh, options):
    keep = options.get("keep", "both")
    flat = options.get("flat", False)
    if keep not in ("a", "b", "both") or type(flat) is not bool:
        raise CutError("Vælg mindst én del.")
    body, axes, plane, normal = section(mesh, options)
    upper, lower = body.split_by_plane(normal, plane)
    parts = {"a": lower, "b": upper}
    if lower.is_empty() or upper.is_empty():
        raise CutError("Snittet skal gå gennem modellen.")
    peg_side = join(parts, body, options, axes, plane)
    result = {}
    for key, part in parts.items():
        if key != "pins" and keep not in (key, "both"):
            continue
        model = mesh_of(part)
        if flat and key not in ("pins", peg_side):
            outward = normal if key == "a" else -normal
            model.apply_transform(trimesh.geometry.align_vectors(outward, [0, 0, -1]))
        model.apply_translation([*-model.bounds.mean(axis=0)[:2], -model.bounds[0, 2]])
        result[key] = model
    return result


def process(mesh, options, output, source_name="Model", *, staged=None, report=None, writer=None):
    """Report a preview without writing, or materialise exactly the reviewed plan."""
    action = options.get("action", "cut")
    if action == "auto":
        return {"suggestion": auto_pins(mesh, options)}
    if action in ("preview", "divide"):
        body = None if staged else prepared(mesh, options)
        plan, pieces = partition.plan(body, options, staged=staged)
        if action == "preview":
            return {"plan": plan}
        if plan["count"] < 2:
            raise CutError("Modellen passer allerede inden for målene.")
        if options.get("signature") != plan["signature"]:
            raise CutError("Opdelingen er ændret. Tjek den nye forhåndsvisning.")
        if plan["missing"] and options.get("allowMissing") is not True:
            raise CutError("Bekræft de snitflader, hvor der mangler plads til en plug.")
        if plan.get("islands") and options.get("acceptSurface") is not True:
            raise CutError("Bekræft delene med løse stykker før opdelingen.")
        make_guide = options.get("guide") is True and bool(plan["assembly"]["steps"])
        if make_guide:
            import slice_guide

            origin = staged.origin if staged else bounds(body)[0]
            meshes = []
        keys = []
        for (key, solid), size in zip(partition.build(plan, pieces), plan["sizes"], strict=True):
            if report:
                n = len(plan["sizes"])
                report(70 + int(18 * len(keys) / n), f"Gemmer del {len(keys) + 1} af {n}")
            model = mesh_of(solid)
            if make_guide and key.startswith("part"):
                meshes.append(slice_guide.illustration_mesh(solid, origin))
            model.apply_translation([*-model.bounds.mean(axis=0)[:2], -model.bounds[0, 2]])
            # Verify the same float32 vertices the printer will receive.
            extents = np.ptp(np.asarray(model.vertices, dtype=np.float32), axis=0)
            if key.startswith("part") and min(extents) < plan["minimum"] - partition.EPS:
                raise CutError("En færdig del måler under 15 mm. Øg de maksimale mål, eller rotér modellen.")
            if np.any(extents > np.asarray(plan["limit"]) + partition.EPS) or not np.allclose(
                extents, size, rtol=1e-6, atol=partition.EPS
            ):
                raise CutError("En færdig del overskrider målene. Justér delstørrelsen.")
            path = output / ("verify.stl" if writer else key + ".stl")
            slice_stl.write_binary(_print_mesh(model), path)
            del model, solid
            # Welding and rounding happen at STL export. Verify the actual
            # end product before any files can be published to the library.
            with tempfile.TemporaryDirectory(dir=output) as check_dir:
                if not slice_repair.verify_export(path, Path(check_dir)):
                    raise CutError(f"Overfladefejl i del {len(keys) + 1} efter snittet. Prøv andre mål.")
            if writer:
                writer.add(key, path)
            keys.append(key)
        if make_guide:
            active = int(number(options.get("activePlate", 1), 1, geometry.MAX_PLATES, "Aktiv plade"))
            other = int(options.get("otherPlates", 0))
            slice_guide.write_guide(
                output / "assembly.pdf",
                source_name,
                plan,
                meshes,
                active,
                other,
                report=report,
            )
        return {"parts": keys, "plan": plan, "guide": make_guide}
    if action != "cut":
        raise CutError("Ukendt snitværktøj.")
    parts = cut(mesh, options)
    for key, model in parts.items():
        path = output / ("verify.stl" if writer else key + ".stl")
        slice_stl.write_binary(model, path)
        if writer:
            writer.add(key, path)
    return {"parts": list(parts)}


def execute(source, options, output, report, writer=None):
    if not isinstance(options, dict):
        raise CutError("Kontrollér indstillingerne for snittet.")
    project = source.suffix.lower() == ".3mf"
    divide = options.get("action") in ("preview", "divide")
    size = source.stat().st_size
    if project:
        if size > 128 * 1024**2:
            raise CutError("Snit understøtter 3MF-filer på op til 128 MB.")
        with zipfile.ZipFile(source) as archive:
            model_bytes = sum(
                i.file_size for i in archive.infolist() if i.filename.lower().endswith(".model")
            )
        large = model_bytes > slice_staged.STAGE_AT * 48
    else:
        if size > geometry.MAX_STL_BYTES:
            raise CutError("Snit understøtter STL-filer på op til 768 MB.")
        large = size > slice_staged.STAGE_AT * 50
    if options.get("action") in ("inspect", "repair"):
        result = slice_repair.execute(source, options, output, report)
        if writer:
            writer.add("repaired", output / "repaired.stl")
        return result
    if divide and large:
        with tempfile.TemporaryDirectory(dir=output) as scratch:
            staged = slice_staged.Staged(source, options, scratch, report)
            return process(None, options, output, source.name, staged=staged, report=report, writer=writer)
    report(5, "Læser modellen")
    if project:
        mesh = geometry.project_mesh(
            source,
            plate=options.get("source_plate", 1),
            source_model=options.get("source_model"),
            compact=True,
        )
    else:
        try:
            mesh = slice_stl.mesh(source, geometry.MAX_FACES)
        except ValueError as exc:
            raise CutError(str(exc)) from exc
    report(15, "Beregner snit og samlinger")
    return process(mesh, options, output, source.name, report=report, writer=writer)


def run():
    if sys.platform == "linux":
        # Separate virtual and resident budgets. The parent monitors RSS.
        limit = int(os.environ.get("FJORD_CUT_AS_MB", "4096")) * 1024**2
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        maximum = int(os.environ.get("FJORD_CUT_DISK_MB", "3072")) * 1024**2
        resource.setrlimit(resource.RLIMIT_FSIZE, (maximum, maximum))
    source, output = map(Path, sys.argv[1:3])
    # Private paths come only from the supervisor, never from HTTP options.
    private = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
    options = json.load(sys.stdin)

    def report(percent, stage):
        if options.get("action") == "preview":
            percent = min(98, int(percent * 1.4))
        tmp = output / "progress.tmp"
        tmp.write_text(json.dumps({"percent": percent, "stage": stage}))
        tmp.replace(output / "progress.json")

    try:
        if private.get("input"):
            source = output / "input.stl"
            slice_stl.write_binary(geometry.draft_mesh(private["input"]), source)
        if private.get("draft"):
            import slice_draft_3mf

            with zipfile.ZipFile(
                output / slice_draft_3mf.ARCHIVE, "w", zipfile.ZIP_DEFLATED, compresslevel=2
            ) as archive:
                writer = slice_draft_3mf.Writer(archive, **private["draft"])
                result = execute(source, options, output, report, writer)
                result["draft_sizes"] = writer.finish(result, options.get("bed"))
        else:
            result = execute(source, options, output, report)
    except MemoryError:
        result = {"error": "Snittet kræver for meget hukommelse. Prøv mindre dele under Opdel model."}
    except (CutError, geometry.ProjectError) as error:
        result = {"error": str(error)}
    except (
        zipfile.BadZipFile,
        ET.ParseError,
        OverflowError,
        TypeError,
        KeyError,
        ValueError,
    ) as error:
        print(type(error).__name__, file=sys.stderr)
        result = {"error": "Kontrollér model, plade og indstillinger for snittet."}
    except OSError as error:
        print(f"OS error {error.errno}", file=sys.stderr)
        result = {"error": slice_staged.DISK_ERROR}
    if sys.platform == "linux":
        # ru_maxrss includes the forked web process before exec. VmHWM
        # measures the worker itself, like the supervisor's periodic samples.
        try:
            with open("/proc/self/status", encoding="ascii") as status:
                peak = next(int(line.split()[1]) for line in status if line.startswith("VmHWM:"))
        except (OSError, StopIteration, ValueError):
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        result["peak_mb"] = peak // 1024
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    run()
