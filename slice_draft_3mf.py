"""One private 3MF per editor session. Only the bounded cut worker writes it."""

import json
import math
import shutil
import uuid
import zipfile
from xml.etree import ElementTree as ET

import slice_geometry as geometry
import slice_project as project
import slice_stl

ARCHIVE = "working.3mf"
INDEX = "Metadata/working.json"
HEADER = project.MODEL_HEADER + project.PRODUCTION + ">"
MATERIALS = '<basematerials id="1"><base name="Model" displaycolor="#DDDDDD"/></basematerials>'
REL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"


def _element(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {"p:UUID": str(uuid.uuid4()), **attrs})


def _member(ref):
    return "3D/Objects/" + ref + ".model"


def label(key):
    if key.startswith("part"):
        return "Del " + key[-3:]
    if key.startswith("pack"):
        return "Plugs " + key[-3:]
    return {"a": "Del A", "b": "Del B", "pins": "Dyvel", "repaired": "Repareret"}[key]


def _model(archive, objects):
    """Provide standard Production components and Studio plate assignments."""
    root = ET.Element("resources")
    root.append(ET.fromstring(MATERIALS))
    build = ET.Element("build", {"p:UUID": str(uuid.uuid4())})
    links = ET.Element("Relationships", xmlns="http://schemas.openxmlformats.org/package/2006/relationships")
    config = ET.Element("config")
    sheets = {}
    cols = math.ceil(math.sqrt(max(obj["page"] for obj in objects) + 1))
    for i, obj in enumerate(objects, 1):
        vid, oid = str(i * 2), str(i * 2 + 1)
        member = "/" + _member(obj["ref"])
        ET.SubElement(links, "Relationship", Target=member, Id="rel" + vid, Type=REL)
        parent = _element(root, "object", id=oid, type="model", name=obj["name"])
        _element(ET.SubElement(parent, "components"), "component", objectid=vid, **{"p:path": member})
        page = obj["page"]
        if page not in sheets:
            sheets[page] = ET.Element("plate")
            project._metadata(sheets[page], "plater_id", page + 1)
            project._metadata(sheets[page], "plater_name", f"Plade {page + 1}")
        w, d = obj["bed"]
        x = obj["x"] + w * (0.5 + 1.2 * (page % cols))
        y = obj["y"] + d * (0.5 - 1.2 * (page // cols))
        _element(
            build, "item", objectid=oid, transform=f"1 0 0 0 1 0 0 0 1 {x:.12g} {y:.12g} {obj['z']:.12g}"
        )
        entry = ET.SubElement(config, "object", id=oid)
        project._metadata(entry, "name", obj["name"])
        part = ET.SubElement(entry, "part", id=vid, subtype="normal_part")
        project._metadata(part, "name", obj["name"])
        project._metadata(part, "matrix", project.IDENTITY)
        ET.SubElement(part, "mesh_stat", face_count=str(obj["faces"]))
        instance = ET.SubElement(sheets[page], "model_instance")
        project._metadata(instance, "object_id", oid)
        project._metadata(instance, "instance_id", 0)
    config.extend(sheets[k] for k in sorted(sheets))
    archive.writestr(
        "3D/3dmodel.model", HEADER.encode() + ET.tostring(root) + ET.tostring(build) + b"</model>"
    )
    archive.writestr("3D/_rels/3dmodel.model.rels", project._xml(links))
    archive.writestr("Metadata/model_settings.config", project._xml(config))
    archive.writestr(INDEX, json.dumps(objects, allow_nan=False, separators=(",", ":")))


class Writer:
    """Append immutable volumes to a replacement archive, never edit a live ZIP."""

    def __init__(self, archive, token, previous=None):
        self.archive = archive
        self.token = token
        self.objects = []
        self.sizes = {}
        project._paths(archive)
        if previous:
            with zipfile.ZipFile(previous) as old:
                self.objects = json.loads(old.read(INDEX))
                for obj in self.objects:
                    name = _member(obj["ref"])
                    with old.open(name) as src, archive.open(name, "w") as dst:
                        shutil.copyfileobj(src, dst, 1024**2)
        self.first = len(self.objects)
        self.start = max((obj["page"] for obj in self.objects), default=-1) + 1

    def add(self, key, path):
        # The worker verifies float32 output one part at a time. Release that
        # scratch file as soon as its indexed volume is in the package.
        if len(self.objects) >= 4088:
            raise geometry.ProjectError("Der er for mange dele i projektet.")
        mesh = slice_stl.mesh(path, geometry.MAX_FACES)
        ref = f"{self.token}.{key}"
        vid = 2 * (len(self.objects) + 1)
        name = label(key)
        with self.archive.open(_member(ref), "w") as stream:
            stream.write((HEADER + "<resources>" + MATERIALS).encode())
            project._write_mesh(stream, mesh, 0, vid, name, 1, {}, f' p:UUID="{uuid.uuid4()}"')
            stream.write(b"</resources><build/></model>")
        self.sizes[key] = 84 + 50 * len(mesh.faces)
        center = mesh.bounds.mean(axis=0)
        self.objects.append(
            {
                "ref": ref,
                "name": name,
                "faces": len(mesh.faces),
                "x": -float(center[0]),
                "y": -float(center[1]),
                "z": -float(mesh.bounds[0, 2]),
            }
        )
        path.unlink()

    def finish(self, result, bed):
        layout = (result.get("plan") or {}).get("layout")
        for i, obj in enumerate(self.objects[self.first :]):
            page, x, y = layout[i] if layout else (i, 0, 0)
            obj.update(
                page=self.start + page, x=obj["x"] + x, y=obj["y"] + y, bed=bed[:2] if layout else [256, 256]
            )
        _model(self.archive, self.objects)
        return self.sizes
