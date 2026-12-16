"""Bounded solid-model cutting worker. All dimensions are in printable mm."""

import json
import sys
from pathlib import Path

import manifold3d as md
import numpy as np
import trimesh

import slice_geometry as geometry
import slice_partition as partition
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
        raise CutError("En del efter snittet har flere end 2.000.000 trekanter.")
    data = body.to_mesh()
    return trimesh.Trimesh(vertices=data.vert_properties[:, :3], faces=data.tri_verts, process=False)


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
    return dict(
        pins=[(xy - center[[u, v]]).round(5).tolist() for xy in points],
        diameter=chosen.diameter,
        depth=chosen.depth,
    )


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


def process(mesh, options, output, source_name="Model"):
    """Report a preview without writing, or materialise exactly the reviewed plan."""
    action = options.get("action", "cut")
    if action == "auto":
        return {"suggestion": auto_pins(mesh, options)}
    if action in ("preview", "divide"):
        body = prepared(mesh, options)
        plan, pieces = partition.plan(body, options)
        if action == "preview":
            return {"plan": plan}
        if plan["count"] < 2:
            raise CutError("Modellen passer allerede inden for målene.")
        if options.get("signature") != plan["signature"]:
            raise CutError("Opdelingen er ændret. Tjek den nye forhåndsvisning.")
        if plan["missing"] and options.get("allowMissing") is not True:
            raise CutError("Bekræft de snitflader, hvor der mangler plads til en plug.")
        make_guide = options.get("guide") is True and bool(plan["assembly"]["steps"])
        if make_guide:
            import slice_guide

            origin = bounds(body)[0]
            meshes = []
        keys = []
        total = 0
        for (key, solid), size in zip(partition.build(plan, pieces), plan["sizes"], strict=True):
            model = mesh_of(solid)
            total += len(model.faces)
            if total > geometry.MAX_FACES:
                raise CutError("Delene har tilsammen flere end 2.000.000 trekanter. Vælg større dele.")
            if make_guide and key.startswith("part"):
                meshes.append(slice_guide.illustration_mesh(solid, origin))
            model.apply_translation([*-model.bounds.mean(axis=0)[:2], -model.bounds[0, 2]])
            # Verify the same float32 vertices the printer will receive.
            extents = np.ptp(np.asarray(model.vertices, dtype=np.float32), axis=0)
            if np.any(extents > np.asarray(plan["limit"]) + partition.EPS) or not np.allclose(
                extents, size, rtol=1e-6, atol=partition.EPS
            ):
                raise CutError("En færdig del overskrider målene. Justér delstørrelsen.")
            model.export(output / (key + ".stl"))
            keys.append(key)
        if make_guide:
            active = int(number(options.get("activePlate", 1), 1, geometry.MAX_PLATES, "Aktiv plade"))
            other = int(options.get("otherPlates", 0))
            slice_guide.write_guide(output / "assembly.pdf", source_name, plan, meshes, active, other)
        return {"parts": keys, "plan": plan, "guide": make_guide}
    if action != "cut":
        raise CutError("Ukendt snitværktøj.")
    parts = cut(mesh, options)
    for key, model in parts.items():
        model.export(output / (key + ".stl"))
    return {"parts": list(parts)}


def run():
    # Keep native geometry work out of the web worker, with a separate
    # deadline in the parent and a memory limit where the OS supports it.
    if sys.platform == "linux":
        import resource

        limit = 3 * 1024**3
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    source, output = map(Path, sys.argv[1:])
    options = json.load(sys.stdin)
    if not isinstance(options, dict):
        raise CutError("Kontrollér indstillingerne for snittet.")
    if source.suffix.lower() == ".3mf":
        if source.stat().st_size > 128 * 1024**2:
            raise CutError("Snit understøtter 3MF-filer på op til 128 MB.")
        mesh = geometry.project_mesh(
            source, plate=options.get("source_plate", 1), source_model=options.get("source_model")
        )
    else:
        if source.stat().st_size > geometry.MAX_STL_BYTES:
            raise CutError("Snit understøtter STL-filer på op til 768 MB og 2.000.000 trekanter.")
        try:
            mesh = slice_stl.mesh(source, geometry.MAX_FACES)
        except ValueError as exc:
            raise CutError(str(exc)) from exc
    print(json.dumps(process(mesh, options, output, source.name), allow_nan=False))


if __name__ == "__main__":
    try:
        run()
    except MemoryError:
        print(json.dumps({"error": "Der er ikke nok hukommelse til snittet. Prøv en enklere model."}))
    except (CutError, geometry.ProjectError) as error:
        print(json.dumps({"error": str(error)}))
