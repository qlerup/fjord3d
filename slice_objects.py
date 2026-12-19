"""Validated Studio assembly lists. Paths are resolved by the authenticated caller."""
import json
from pathlib import Path

import numpy as np
import trimesh

import slice_geometry as geometry
import slice_stl


def prepare(layout, count):
    if not isinstance(layout, dict) or type(layout.get("manual")) is not bool:
        raise ValueError("Ugyldig placering.")
    objects = layout.get("objects")
    if not isinstance(objects, list) or not 1 <= len(objects) <= 32:
        raise ValueError("Vælg 1–32 objekter.")
    rows = []
    for item in objects:
        if not isinstance(item, dict):
            raise ValueError("Ugyldigt objekt.")
        def number(key, low, high, default=0, integer=False):
            value = item.get(key, default)
            if type(value) not in ((int,) if integer else (int, float)) or not low <= value <= high:
                raise ValueError("Ugyldig objektværdi for " + key)
            return value
        params = {}
        for key, low, high in (("wall_loops", 1, 100), ("sparse_infill_density", 0, 100),
                               ("top_shell_layers", 0, 100), ("bottom_shell_layers", 0, 100)):
            if item.get(key) is not None:
                params[key] = str(number(key, low, high, integer=True)) + ("%" if key.endswith("density") else "")
        rows.append(dict(file_id=number("file_id", 1, 2**63-1, integer=True),
                         filament=number("filament", 1, count, integer=True),
                         x=number("x", -1000, 1000), y=number("y", -1000, 1000),
                         scale=number("scale", geometry.MIN_SCALE, geometry.MAX_SCALE, 100),
                         rotation=number("rotation", -360, 360),
                         orient=item.get("orient") is True, params=params))
        if item.get("source_model") is not None:
            rows[-1]["source_model"] = number("source_model", 1, 32, integer=True)
            rows[-1]["source_plate"] = number("source_plate", 1, geometry.MAX_PLATES, integer=True)
    if {r["filament"] for r in rows} != set(range(1, count+1)):
        raise ValueError("Tildel hvert filament mindst ét objekt.")
    return dict(manual=layout["manual"], objects=rows)


def orientation(mesh):
    # Prefer broad contact patches and a low resulting height.
    normals, ids = np.unique(mesh.face_normals.round(5), axis=0, return_inverse=True)
    area = np.bincount(ids.ravel(), weights=mesh.area_faces)
    candidates = np.argsort(area)[-16:]
    def score(i):
        projection = mesh.vertices @ normals[i]
        touching = projection[mesh.faces].min(axis=1) >= projection.max() - .02
        return mesh.area_faces[touching].sum() / max(.001, np.ptp(projection))
    best = normals[max(candidates, key=score)]
    return trimesh.geometry.align_vectors(best / np.linalg.norm(best), [0, 0, -1])


def orient(mesh):
    mesh.apply_transform(orientation(mesh))


def assembly(layout, source, directory, bed, bounds=None):
    if not bed:
        raise ValueError("Ukendt pladestørrelse.")
    manual = layout["manual"]
    boxes, objects = [], []
    for i, row in enumerate(layout["objects"]):
        input_path = Path(row["path"]) if i else source
        path = directory / f"part-{i}.stl"
        scale = row["scale"]
        params = dict(sx=scale, sy=scale, sz=scale, x=0, y=0)
        angles = (0, 0, row["rotation"])
        if not row["orient"] and input_path.suffix.lower() == ".stl":
            [box] = geometry.place_stl(input_path, path, params, angles, None)
        else:
            if i and row.get("source_model"):
                mesh = geometry.project_mesh(input_path, plate=row["source_plate"],
                                             source_model=row["source_model"], compact=True)
            else:
                mesh = geometry.load(input_path)
            if row["orient"]:
                orient(mesh)
            geometry.arrange(mesh, params, angles, None)
            box = mesh.bounds.copy()
            slice_stl.write_binary(mesh, path)
            del mesh
        pos = np.asarray(bed)/2 + [row["x"], row["y"]]
        lo, hi = box[:, :2] + pos
        if manual:
            if np.any(lo < 0) or np.any(hi > bed):
                raise ValueError(f"Objekt {i+1} ligger uden for pladen.")
            if any(np.all(lo < b) and np.all(hi > a) for a,b in boxes):
                raise ValueError("Objekternes afgrænsninger overlapper.")
            boxes.append((lo, hi))
            if bounds is not None:
                bounds.append((lo, hi))
        obj = dict(path=str(path), count=1, filaments=[row["filament"]], print_params=row["params"])
        if manual:
            obj.update(pos_x=[float(pos[0])], pos_y=[float(pos[1])], pos_z=[0])
        objects.append(obj)
    path = directory / "assembly.json"
    path.write_text(json.dumps(dict(plates=[dict(plate_name="Fjord3D", need_arrange=not manual, objects=objects)])))
    return path
