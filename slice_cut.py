"""Bounded solid-model cutting worker. All dimensions are in printable mm."""
import json
import math
import sys
from pathlib import Path

import manifold3d as md
import numpy as np
import trimesh

import slice_geometry as geometry


class CutError(ValueError):
    """An actionable message that may be shown in the slicer."""


AXES = {"x": (0, 1, 2), "y": (1, 0, 2), "z": (2, 0, 1)}
MAX_PINS = 24


def number(value, low, high, label):
    if type(value) not in (int, float) or not low <= value <= high:
        raise CutError(f"{label} skal være mellem {low:g} og {high:g}.")
    return float(value)


def solid_of(mesh):
    if (not isinstance(mesh, trimesh.Trimesh) or not 1 <= len(mesh.faces) <= geometry.MAX_FACES
            or not np.isfinite(mesh.vertices).all() or np.max(np.abs(mesh.vertices)) > 1e6):
        raise CutError("Vælg en gyldig model med højst 1.000.000 trekanter.")

    def convert():
        data = md.Mesh(np.ascontiguousarray(mesh.vertices, dtype=np.float32),
                       np.ascontiguousarray(mesh.faces, dtype=np.uint32))
        data.merge()  # STL has independent vertices for each triangle.
        return md.Manifold(data)

    body = convert()
    if body.status() != md.Error.NoError or body.volume() <= 0:
        # Weld, drop zero-area and duplicate faces, then fix inverted normals.
        # Avoid filling arbitrary holes in an uploaded model.
        mesh.process(validate=True)
        body = convert()
    if body.status() != md.Error.NoError or body.is_empty() or body.volume() <= 0:
        raise CutError("Modellen har åbne kanter eller fejl i overfladen. Reparér modellen før snittet.")
    return body


def mesh_of(body):
    if body.status() != md.Error.NoError or body.is_empty() or body.volume() <= 0:
        raise CutError("Snittet giver en tom eller ugyldig del. Flyt snitplanet eller samlingerne.")
    if body.num_tri() > geometry.MAX_FACES:
        raise CutError("En del efter snittet har flere end 1.000.000 trekanter.")
    data = body.to_mesh()
    return trimesh.Trimesh(vertices=data.vert_properties[:, :3], faces=data.tri_verts, process=False)


def pin(shape, radius, length):
    # Dimensions for polygons are measured across flats. Clearance is per side.
    if shape == "square":
        return md.Manifold.cube((2*radius, 2*radius, length)).translate((-radius, -radius, 0))
    if shape == "hex":
        return md.Manifold.cylinder(length, radius / math.cos(math.pi/6), circular_segments=6)
    return md.Manifold.cylinder(length, radius, circular_segments=64)


def join(parts, body, options, axes, plane):
    mode = options.get("mode", "none")
    if mode == "none":
        return None
    shape = options.get("shape", "round")
    pins = options.get("pins")
    side = options.get("side", "a")
    if mode not in ("plug", "dowel") or shape not in ("round", "hex", "square") or side not in ("a", "b"):
        raise CutError("Vælg en gyldig samling, form og side.")
    if not isinstance(pins, list) or not 1 <= len(pins) <= MAX_PINS:
        raise CutError(f"Placér mellem 1 og {MAX_PINS} samlinger på snitfladen.")
    radius = number(options.get("diameter"), .5, 100, "Diameter") / 2
    depth = number(options.get("depth"), .25, 100, "Dybde")
    gap = number(options.get("clearance"), 0, 5, "Tolerancen pr. side")
    extra = number(options.get("extra"), 0, 5, "Ekstra huldybde")
    bore = depth + extra
    axis, u, v = axes
    low, high = np.array(body.bounding_box()).reshape((2, 3))
    center = (low + high) / 2
    center[axis] = plane
    transform = np.eye(3)[:, [u, v, axis]]
    # Avoid a reflection on Y. A symmetric cross-section is unchanged.
    if axis == 1:
        transform[:, 0] *= -1
    envelopes = []
    for i, point in enumerate(pins, 1):
        if not isinstance(point, list) or len(point) != 2:
            raise CutError("Ugyldig placering af samlingen.")
        position = center.copy()
        for index, value in zip((u, v), point):
            position[index] += number(value, -10000, 10000, "Placering")

        def placed(rad, start, end):
            origin = position.copy()
            origin[axis] += start
            return pin(shape, rad, end-start).transform(np.column_stack((transform, origin)))

        # Check the whole socket, including the bottom and a thin wall. A pin
        # can fit the 2D section but still emerge through a sloping outer face.
        a = bore if mode == "dowel" or side == "b" else .1
        b = bore if mode == "dowel" or side == "a" else .1
        envelope = placed(radius + gap + .15, -a-.15, b+.15)
        if (envelope - body).volume() > 1e-5:
            raise CutError(f"Samling {i} går uden for modellen. Flyt den, eller reducér diameter eller dybde.")
        if any((envelope ^ other).volume() > 1e-5 for other in envelopes):
            raise CutError(f"Samling {i} ligger for tæt på en anden samling.")
        envelopes.append(envelope)
        if mode == "dowel" or side == "b":
            parts["a"] -= placed(radius + gap, -bore, .1)
        else:
            parts["a"] += placed(radius, -.1, depth)
        if mode == "dowel" or side == "a":
            parts["b"] -= placed(radius + gap, -.1, bore)
        else:
            parts["b"] += placed(radius, -depth, .1)
    if mode == "dowel":
        # All dowels have the same size. The workspace creates one instance
        # per socket pair using this reusable, independently printable STL.
        parts["pins"] = pin(shape, radius, 2*depth)
    return side if mode == "plug" else None


def cut(mesh, options):
    axis_name = options.get("axis", "z")
    keep = options.get("keep", "both")
    flat = options.get("flat", False)
    if (axis_name not in tuple(AXES) or keep not in ("a", "b", "both") or type(flat) is not bool):
        raise CutError("Vælg en akse og mindst én del.")
    axes = AXES[axis_name]
    axis = axes[0]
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
    body = solid_of(mesh)
    low, high = np.array(body.bounding_box()).reshape((2, 3))
    offset = number(options.get("offset"), .01, high[axis] - low[axis] - .01, "Snitposition")
    normal = np.eye(3)[axis]
    plane = low[axis] + offset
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


def run():
    # Keep native geometry work out of the web worker, with a separate
    # deadline in the parent and a memory limit where the OS supports it.
    if sys.platform == "linux":
        import resource
        limit = 3 * 1024**3
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    source, output = map(Path, sys.argv[1:])
    options = json.load(sys.stdin)
    if not isinstance(options, dict) or source.stat().st_size > 128 * 1024**2:
        raise CutError("Snit understøtter modeller på op til 128 MB.")
    if source.suffix.lower() == ".3mf":
        mesh = geometry.project_mesh(source, plate=options.get("source_plate", 1), source_model=options.get("source_model"))
    else:
        mesh = geometry.load(source)
    parts = cut(mesh, options)
    for key, model in parts.items():
        model.export(output / (key + ".stl"))
    print(json.dumps({"parts": list(parts)}))


if __name__ == "__main__":
    try:
        run()
    except (CutError, geometry.ProjectError) as error:
        print(json.dumps({"error": str(error)}))
