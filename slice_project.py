"""Write editable model projects, never machine jobs or an uploaded ZIP.

The 3MF core carries every solid, transform and basic material. Studio's native
metadata carries plates, presets and sub-triangle painting. A small optional
editor manifest preserves per-plate overrides and the original selection
boundaries, without paths, account data, LAN identifiers or machine commands.
"""
from collections import Counter
import io
import json
import math
from pathlib import Path
import re
import sys
import uuid
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

import numpy as np
import trimesh

import slice_geometry as geometry
import slice_materials as materials
import slice_paint as paint
import slice_objects
import slicer_options as options

MANIFEST = "Metadata/fjord3d.json"
SCHEMA = 1
MAX_META = 4_000_000
MAX_PLATES = geometry.MAX_PLATES
MAX_MODELS = geometry.MAX_MODELS
STUDIO = options.STUDIO["version"].lstrip("v")
IDENTITY = "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"
ERROR = geometry.ProjectError
INLINE_BYTES = 12 * 1024**2
MODEL_HEADER = ('<?xml version="1.0" encoding="UTF-8"?>'
                '<model unit="millimeter" xml:lang="da-DK" '
                'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
                'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021"')
PRODUCTION = ' xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p"'


def _text(value, maximum=150):
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or re.search(r"[\x00-\x1f\ufffe\uffff]", value):
        raise ERROR("Ugyldigt navn i projektet.")
    return value


def _model(model):
    if not isinstance(model, dict):
        raise ERROR("Ugyldig model i projektet.")
    angles = model.get("rotation", {})
    if not isinstance(angles, dict):
        raise ERROR("Ugyldig rotation.")
    rotation = {k: angles.get(k, 0) for k in "xyz"}
    if any(type(n) not in (int, float) or not -180 <= n <= 180 for n in rotation.values()):
        raise ERROR("Ugyldig rotation.")
    return dict(name=_text(model.get("name"), 240), geometry=geometry.transform(model.get("geometry", {})),
                rotation=rotation, lock=model.get("lock", True) is True)


def _preset(raw):
    """Allow-list manifest data on both save and import (including re-uploads)."""
    if not isinstance(raw, dict):
        raise ERROR("Ugyldig plade i projektet.")
    rows = raw.get("rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 9:
        raise ERROR("Vælg 1–9 filamenter pr. plade.")
    colors = []
    for row in rows:
        if not isinstance(row, dict):
            raise ERROR("Ugyldigt filament i projektet.")
        color = _text(row.get("color")).upper()
        size = _text(row.get("diameter"))
        flow = row.get("flow") or "standard"
        slot = row.get("slot")
        if (not re.fullmatch("#[0-9A-F]{6}", color) or not re.fullmatch(r"[01]\.\d{1,2}", size)
                or not isinstance(flow, str) or flow not in materials.FLOW_NAMES
                or (slot is not None and (type(slot) is not int or not 1 <= slot <= 9))):
            raise ERROR("Ugyldig farve, dyse eller flowtype.")
        clean = dict(profile=_text(row.get("profile"), 240), diameter=size, color=color, flow=flow)
        if slot is not None:
            clean["slot"] = slot
        if row.get("linked") is True:
            clean["linked"] = True
        colors.append(clean)
    mode = raw.get("mode", "roles")
    if mode not in ("roles", "paint"):
        raise ERROR("Vælg fordeling på modellen eller farvelægning for at gemme pladen.")
    roles = raw.get("roles", {})
    sizes = raw.get("sizes", {})
    if (not isinstance(roles, dict) or not isinstance(sizes, dict)
            or any(k not in materials.ROLES or type(n) is not int or not 1 <= n <= len(rows)
                   for k, n in roles.items())
            or any(k not in materials.ROLES or not isinstance(d, str) or not re.fullmatch(r"[01]\.\d{1,2}", d)
                   for k, d in sizes.items())):
        raise ERROR("Ugyldig filamentfordeling i projektet.")
    settings = raw.get("settings", {})
    if not isinstance(settings, dict):
        raise ERROR("Ugyldige procesindstillinger.")
    safe = {k: v for k, v in settings.items() if (k in options.OPTIONS or k in options.EDITABLE)
            and k not in {*materials.ROLES, "process_notes"} and k not in options.BLOCKED | options.INTERNAL}
    options.validate_overrides(safe)
    return dict(printer=_text(raw.get("printer"), 240), process=_text(raw.get("process"), 240),
                rows=colors, mode=mode, roles=roles, sizes=sizes, settings=safe)


def _layout(raw, count):
    """Keep the original assembly controls, replacing library IDs by 3MF object numbers."""
    if not isinstance(raw, dict) or not isinstance(raw.get("objects"), list) or not 1 <= len(raw["objects"]) <= 32:
        raise ERROR("Kontrollér projektets objektliste.")
    rows = raw["objects"]
    if not all(isinstance(row, dict) for row in rows):
        raise ERROR("Ugyldig objektliste.")
    plan = slice_objects.prepare(dict(manual=raw.get("manual"), objects=[dict(row, file_id=1) for row in rows]), count)
    result = []
    for row in plan["objects"]:
        values = {k: row[k] for k in ("filament", "x", "y", "scale", "rotation", "orient")}
        values.update({k: int(v.rstrip("%")) for k, v in row["params"].items()})
        result.append(values)
    return dict(manual=plan["manual"], objects=result)


def _expand_layout(item):
    if not isinstance(item, dict) or "layout" not in item:
        return item
    items = item.get("models")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ERROR("Objektlisten kræver én kildemodel på pladen.")
    primary = items[0]
    if not isinstance(item.get("rows"), list):
        raise ERROR("Vælg filamenter til objektlisten.")
    layout = _layout(item["layout"], len(item["rows"]))
    layout["primary"] = _model(primary)
    parts = []
    for i, (row, source) in enumerate(zip(layout["objects"], item["layout"]["objects"])):
        fid = source.get("file_id")
        if not i and fid != primary.get("file_id"):
            raise ERROR("Første objekt skal være den aktuelle model.")
        same = fid == primary.get("file_id")
        size = row["scale"]
        params = dict(sx=size, sy=size, sz=size, x=row["x"] if layout["manual"] else 0,
                      y=row["y"] if layout["manual"] else 0)
        if not i and primary.get("geometry", {}).get("edits"):
            params["edits"] = primary["geometry"]["edits"]
        parts.append(dict(file_id=fid, name=primary["name"] if not i else f"Objekt {i+1}",
                          source_plate=primary.get("source_plate", 1) if same else 1,
                          source_model=source.get("source_model") or (primary.get("source_model") if same else None),
                          geometry=params, rotation=dict(z=(row["rotation"]+180) % 360-180)))
        if same and "draft" in primary:
            parts[-1]["draft"] = primary["draft"]
    return {**item, "models": parts, "assembly": layout, "mode": "paint"}


def _plates(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PLATES:
        raise ERROR(f"Et projekt kan indeholde 1–{MAX_PLATES} plader.")
    plates, count = [], 0
    for item in raw:
        setup = _preset(item)
        if item.get("name", "") != "":
            name = _text(item["name"], 60).strip()
            if name:
                setup["name"] = name
        parts = item.get("models")
        if not isinstance(parts, list) or len(parts) > 32:
            raise ERROR("Der er plads til 32 modeller pr. plade.")
        count += len(parts)
        if count > MAX_MODELS:
            raise ERROR("Der er for mange modeller i projektet.")
        setup["models"] = [_model(p) for p in parts]
        if "supports" in item:
            setup.update(supports=paint.support_layers(item["supports"], len(parts)),
                         multi_support=item.get("multi_support") is True,
                         support_enabled=item.get("support_enabled") is True)
        if "assembly" in item:
            assembly = _layout(item["assembly"], len(setup["rows"]))
            assembly["primary"] = _model(item["assembly"].get("primary"))
            if len(assembly["objects"]) != len(parts):
                raise ERROR("Projektets objektliste passer ikke til pladen.")
            setup["assembly"] = assembly
        plates.append(setup)
    if not count:
        raise ERROR("Tilføj en model, før du gemmer projektet.")
    return plates


def prepare(raw, machines, beds, info):
    """Resolve all preset references against this account's installed profiles."""
    if not isinstance(raw, list) or len(raw) > MAX_PLATES:
        raise ERROR(f"Vælg højst {MAX_PLATES} plader.")
    raw = [_expand_layout(item) for item in raw]
    plates = _plates(raw)
    for plate, item in zip(plates, raw):
        machine = machines.get(plate["printer"])
        if not machine or plate["process"] not in machine["processes"]:
            raise ERROR("Vælg en tilgængelig printer- og procesprofil på hver plade.")
        if plate["rows"][0]["diameter"] != machine["diameter"]:
            raise ERROR("Første filament passer ikke til printerens dyse.")
        bed = beds.get(plate["printer"])
        if not bed:
            raise ERROR("Projektets pladestørrelse er ukendt.")
        plate["bed"] = [bed["width_mm"], bed["depth_mm"]]
        plate["limits"] = machine["limits"]
        variants = {m["diameter"]: m for m in machines.values() if m["model"] == machine["model"]}
        for row in plate["rows"]:
            variant = variants.get(row["diameter"])
            if not variant or row["profile"] not in variant["filaments"]:
                raise ERROR("Vælg et tilgængeligt filament til hver dyse.")
            material = info.get(row["profile"], {})
            row["type"] = material.get("material") or "PLA"
            row["code"] = material.get("filament_id") or ""
        layers = [p.get("paint", {}) for p in item["models"]]
        if layers:
            paint.validate(layers, len(plate["rows"]))
        for part, source, layer in zip(plate["models"], item["models"], layers):
            fid = source.get("file_id")
            page = source.get("source_plate", 1)
            model = source.get("source_model")
            if (type(fid) is not int or not 0 < fid < 2**63 or type(page) is not int or not 1 <= page <= 4096
                    or (model is not None and (type(model) is not int or not 1 <= model <= 32))):
                raise ERROR("Ugyldig kildefil, plade eller model.")
            part.update(file_id=fid, source_plate=page, source_model=model, paint=layer)
            if "draft" in source:
                ref = source["draft"]
                if page != 1 or model is not None or not isinstance(ref, str) or not 1 <= len(ref) <= 64:
                    raise ERROR("Ugyldig midlertidig del.")
                part["draft"] = ref
    return plates


def manifest(path):
    with zipfile.ZipFile(path) as archive:
        if MANIFEST not in archive.namelist():
            return None
        if archive.getinfo(MANIFEST).file_size > MAX_META:
            raise ERROR("For store projektoplysninger.")
        data = json.loads(archive.read(MANIFEST))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    plates = _plates(data.get("plates"))
    for plate, raw in zip(plates, data["plates"]):
        mapping = raw.get("palette")
        if (not isinstance(mapping, list) or len(mapping) != len(plate["rows"])
                or any(type(n) is not int or not 1 <= n <= 18 for n in mapping) or len(set(mapping)) != len(mapping)):
            raise ERROR("Ugyldig filamentliste i projektet.")
        plate["palette"] = mapping
    return plates


def local_paint(path, page, colors, size):
    """Reindex the global Studio palette to the original plate's F numbers."""
    plates = manifest(path)
    if not plates or not 1 <= page <= len(plates):
        raise ERROR("Projektets plade kunne ikke indlæses.")
    palette = {n: i for i, n in enumerate(plates[page-1]["palette"], 1)}
    if 1 not in palette and len(colors) < size:
        raise ERROR("Pladen refererer til en ukendt farve.")
    if palette.get(1) != 1 and 1 in palette:
        colors = {str(i): colors.get(str(i), 1) for i in range(size)}
    result = {key: value for key, raw in colors.items()
              if (value := paint.convert(raw, palette=palette)) != 1}
    paint.validate([result], len(palette))
    return result


def palette(plates):
    rows = []
    for plate in plates:
        mapping = []
        for row in plate["rows"]:
            # Equal spools on the same plate must stay separately addressable.
            found = next((i for i, r in enumerate(rows, 1) if r == row and i not in mapping), None)
            if not found:
                rows.append(row)
                found = len(rows)
            mapping.append(found)
        plate["palette"] = mapping
    if len(rows) > 18:
        raise ERROR("3MF-projektet har mere end 18 forskellige filamenter.")
    return rows


def _studio_settings(plate):
    result = {}
    for key, value in plate["settings"].items():
        if key in options.OPTIONS:
            key, value = options.studio_value(key, value)
        else:
            value = options.PROFILE_TOKENS.get(key, {}).get(str(value), value)
            if isinstance(value, bool):
                value = int(value)
        if key in options.EDITABLE and key not in materials.ROLES:
            result[key] = str(value)
    return result


def _studio_profile(plate, rows):
    """Studio has a single project default. Per-plate edits are also kept separately."""
    model, _, diameter = plate["printer"].removesuffix(" nozzle").rpartition(" ")
    limits = plate["limits"]
    width, depth = plate["bed"]
    dual, rack = len(limits) == 2, max(limits) > 1
    count = min(max(limits), max(1, len(rows) - int(dual))) if rack else 1
    slots = [1, count] if dual else [count]
    tools = [(min(i, count) if dual else min(i, count-1)) if rack else int(dual and i > 0)
             for i in range(len(rows))]
    extruders = ["2" if dual and n else "1" for n in tools]
    physical = (rows + [rows[0]])[:sum(slots)]
    volumes = [materials.flow_name(r["flow"]) for r in rows]
    stats = []
    pos = 0
    for n in slots:
        types = Counter(materials.flow_name(r["flow"]) for r in physical[pos:pos+n])
        stats.append("|".join(f"{key}#{value}" for key, value in types.items()))
        pos += n
    config = _studio_settings(plate)
    config.update(
        name="project_settings", version=STUDIO, printer_model=model, printer_variant=diameter,
        printable_area=["0x0", f"{width:g}x0", f"{width:g}x{depth:g}", f"0x{depth:g}"],
        printer_settings_id=plate["printer"], print_settings_id=plate["process"],
        filament_settings_id=[r["profile"] for r in rows], filament_colour=[r["color"] for r in rows],
        filament_type=[r["type"] for r in rows], filament_ids=[r["code"] for r in rows],
        filament_diameter=["1.75"] * len(rows), filament_diameter_map=[r["diameter"] for r in rows],
        filament_volume_map=[str(materials.VOLUME_IDS[v]) for v in volumes],
        filament_map=extruders, filament_nozzle_map=list(map(str, tools)), filament_map_mode="Auto For Flush",
        extruder_nozzle_stats=stats, extruder_nozzle_stats_new=stats, extruder_nozzle_slot=[], ams_nozzle_idx=["-1"],
        extruder_nozzle_count=list(map(str, slots)), extruder_nozzle_diameter=[r["diameter"] for r in physical],
        extruder_nozzle_volume_type=[materials.flow_name(r["flow"]) for r in physical],
        nozzle_diameter=[physical[0]["diameter"]] + ([physical[1]["diameter"]] if dual else []),
        multi_nozzle_diameter_mode=str(int(len({r["diameter"] for r in rows}) > 1)))
    return config


def _matrix(value):
    return " ".join(f"{n:.12g}" for n in value[:3].T.ravel())


def _metadata(node, key, value):
    ET.SubElement(node, "metadata", key=key, value=str(value))


def _xml(el):
    return ET.tostring(el, encoding="utf-8", xml_declaration=True)


def _paths(archive):
    archive.writestr("[Content_Types].xml",
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
        '<Default Extension="config" ContentType="application/octet-stream"/>'
        '<Default Extension="json" ContentType="application/json"/></Types>')
    archive.writestr("_rels/.rels",
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')


def _volume(stream, mesh, first, count, oid, name, default, colors, identity="", markings=None):
    # Weld the STL's independent corner vertices within this volume only.
    indices = mesh.faces[first:first+count]
    used, remap = np.unique(indices.ravel(), return_inverse=True)
    part = trimesh.Trimesh(mesh.vertices[used], remap.reshape((-1, 3)), process=False)
    part.merge_vertices()
    _write_mesh(stream, part, first, oid, name, default, colors, identity, markings)


def _write_mesh(stream, part, first, oid, name, default, colors, identity, markings=None):
    """Write an indexed mesh in its original face order, including any detail paint."""
    stream.write((f'<object id="{oid}"{identity} name={quoteattr(name)} type="model" pid="1" pindex="{default-1}">'
                  '<mesh><vertices>').encode())
    # Avoid a zlib call per vertex/face. Unpainted triangles inherit the
    # object's base material, including its palette index.
    for offset in range(0, len(part.vertices), 4096):
        stream.write("".join(f'<vertex x="{x:.12g}" y="{y:.12g}" z="{z:.12g}"/>'
                             for x,y,z in part.vertices[offset:offset+4096].tolist()).encode())
    stream.write(b'</vertices><triangles>')
    for offset in range(0, len(part.faces), 4096):
        block = []
        for i, (a, b, c) in enumerate(part.faces[offset:offset+4096].tolist(), first + offset):
            detail = ""
            if i in colors:
                color = colors[i]
                code = paint.code(color) if type(color) is int else color
                base = color if type(color) is int else default
                detail = f' pid="1" p1="{base-1}" paint_color="{code}"'
            if markings and i in markings:
                detail += f' paint_supports="{paint.support_code(markings[i])}"'
            block.append(f'<triangle v1="{a}" v2="{b}" v3="{c}"{detail}/>')
        stream.write("".join(block).encode())
    stream.write(b'</triangles></mesh></object>')


class _Volumes:
    """Keep small projects in core 3MF. Large projects use the 3MF Production
    extension so one object can be read without inflating every other plate."""

    def __init__(self, archive, plates, rows):
        self.archive = archive
        models = [m["path"] for plate in plates for m in plate["models"]]
        self.external = len(models) > 1 and sum(
            p["size"] if isinstance(p, dict) else Path(p).stat().st_size for p in models
        ) > INLINE_BYTES
        self.header = MODEL_HEADER + (PRODUCTION if self.external else "") + ">"
        base = ET.Element("basematerials", id="1")
        for row in rows:
            ET.SubElement(base, "base", name=row["profile"], displaycolor=row["color"])
        self.materials = ET.tostring(base, encoding="utf-8")
        self.links = ET.Element("Relationships", xmlns="http://schemas.openxmlformats.org/package/2006/relationships")
        self.model_sizes = Counter()
        self.plate_sizes = Counter()

    def identify(self, element):
        if self.external:
            element.set("p:UUID", str(uuid.uuid4()))

    def write(self, stream, page, number, mesh, first, count, vid, name, default, colors, markings):
        if not self.external:
            _volume(stream, mesh, first, count, vid, name, default, colors, markings=markings)
            return None
        if len(self.links) >= 4088:
            raise ERROR("Der er for mange dele i projektet.")
        member = f"3D/Objects/object_{vid}.model"
        with self.archive.open(member, "w") as child:
            child.write((self.header + "<resources>").encode())
            child.write(self.materials)
            _volume(child, mesh, first, count, vid, name, default, colors, f' p:UUID="{uuid.uuid4()}"', markings)
            child.write(b"</resources><build/></model>")
        size = self.archive.getinfo(member).file_size
        self.model_sizes[page, number] += size
        self.plate_sizes[page] += size
        if (self.model_sizes[page, number] > geometry.MAX_MODEL_BYTES
                or self.plate_sizes[page] > geometry.MAX_PLATE_MODEL_BYTES
                or sum(self.plate_sizes.values()) > geometry.MAX_PROJECT_MODEL_BYTES):
            raise ERROR("Der er for meget geometri på pladen eller i projektet.")
        ET.SubElement(self.links, "Relationship", Target="/" + member, Id="rel" + vid,
                      Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel")
        return "/" + member

    def finish(self):
        if self.external:
            self.archive.writestr("3D/_rels/3dmodel.model.rels", _xml(self.links))
        main_size = self.archive.getinfo("3D/3dmodel.model").file_size
        if (max(self.model_sizes.values(), default=0) + main_size > geometry.MAX_MODEL_BYTES
                or max(self.plate_sizes.values(), default=0) + main_size > geometry.MAX_PLATE_MODEL_BYTES
                or sum(self.plate_sizes.values()) + main_size > geometry.MAX_PROJECT_MODEL_BYTES):
            raise ERROR("Der er for meget geometri på pladen eller i projektet.")


def _model_resources(stream, config, build, sheet, plate, model, number, serial, origin, budget, volumes):
    source = model["path"] if isinstance(model["path"], dict) else Path(model["path"])
    structure = []
    if isinstance(source, Path) and source.suffix.lower() == ".3mf":
        mesh = geometry.project_mesh(source, plate=model["source_plate"], structure=structure,
                                     source_model=model.get("source_model"), compact=True)
    else:
        mesh = geometry.draft_mesh(source) if isinstance(source, dict) else geometry.load(source)
        structure.append(dict(name=model["name"], parts=[model["name"]], ranges=[[0, 0, len(mesh.faces)]]))
    budget["faces"] -= len(mesh.faces)
    budget["parts"] -= len(structure) + sum(len(obj["parts"]) for obj in structure)
    if (budget["faces"] < 0 or budget["parts"] < 0 or not len(mesh.faces)
            or not np.isfinite(mesh.vertices).all() or np.max(np.abs(mesh.vertices)) > 1e6):
        raise ERROR("3MF-projektet indeholder for meget eller ugyldig geometri.")
    assembly = plate.get("assembly")
    row = assembly["objects"][number-1] if assembly else None
    rotation = None
    if row and row["orient"]:
        mesh.apply_translation(-mesh.bounds.mean(axis=0))
        rotation = slice_objects.orientation(mesh)
        posed = mesh.copy()
        posed.apply_transform(rotation)
        pivot = posed.bounds.mean(axis=0)
        basis, offset = geometry.placement(posed, model["geometry"], list(model["rotation"].values()), None)
        offset -= basis[:3, :3] @ pivot
        basis = basis @ rotation
    else:
        basis, offset = geometry.placement(mesh, model["geometry"], list(model["rotation"].values()), None)
    basis[:3, 3] = np.asarray(offset) + origin
    points = trimesh.transform_points(mesh.vertices, basis)[:, :2] - origin[:2]
    edits = {item["part"]: item["matrix"] for item in model["geometry"].get("edits", [])}
    mapping = dict(enumerate(plate["palette"], 1))
    colors = paint.merge(mesh, [model["paint"]], len(mapping), palette=mapping)
    support = plate["supports"][number-1] if plate.get("supports") else None
    # The Fjord3D manifest retains typed strokes. A standalone Studio project
    # accepts just one enforcer state in its standard triangle attributes.
    markings = paint.merge(mesh, [support["faces"]], 5, palette={1:1, 2:2, 3:3, 4:2, 5:1}) if support else {}
    default = mapping[row["filament"]] if row else mapping[1]
    for obj in structure:
        parts = []
        for label, (index, first, size) in zip(obj["parts"], obj["ranges"]):
            local = np.eye(4)
            if index in edits:
                local[:3, :] = np.array(edits.pop(index)).reshape(3, 4)
                # The tower and automatic arrangement must see the same
                # component placement as the 3MF reader, including child edits.
                vertices = np.unique(mesh.faces[first:first+size].ravel())
                moved = trimesh.transform_points(mesh.vertices[vertices], basis @ local)
                points[vertices] = moved[:, :2] - origin[:2]
            vid = str(next(serial))
            link = volumes.write(stream, sheet, number, mesh, first, size, vid, _text(label, 240), default, colors, markings)
            parts.append((vid, label, local, size, link))
        if not parts:
            continue
        oid = str(next(serial))
        name = model["name"] if len(structure) == 1 else _text(obj["name"], 240)
        obj_config = ET.SubElement(config, "object", id=oid)
        _metadata(obj_config, "name", name)
        _metadata(obj_config, "extruder", default)
        if support:
            _metadata(obj_config, "enable_support", int(plate["support_enabled"]))
            _metadata(obj_config, "support_type", support["type"])
            _metadata(obj_config, "support_style", "default")
        if row:
            for field in ("wall_loops", "sparse_infill_density", "top_shell_layers", "bottom_shell_layers"):
                if field in row:
                    _metadata(obj_config, field, str(row[field]) + ("%" if field.endswith("density") else ""))
        _metadata(obj_config, "fjord3d_model", number)
        if plate["mode"] == "roles":
            for key, value in plate["roles"].items():
                _metadata(obj_config, key, mapping[value])
        components = ET.Element("object", id=oid, type="model", name=name)
        volumes.identify(components)
        children = ET.SubElement(components, "components")
        for vid, label, local, size, link in parts:
            component = ET.SubElement(children, "component", objectid=vid, transform=_matrix(local))
            if link:
                volumes.identify(component)
                component.set("p:path", link)
            sub = ET.SubElement(obj_config, "part", id=vid, subtype="normal_part")
            _metadata(sub, "name", label)
            _metadata(sub, "matrix", IDENTITY)
            ET.SubElement(sub, "mesh_stat", face_count=str(size))
        stream.write(ET.tostring(components, encoding="utf-8"))
        # Studio treats missing printable as true. The core schema has no such attribute.
        volumes.identify(ET.SubElement(build, "item", objectid=oid, transform=_matrix(basis)))
        item = ET.SubElement(sheet, "model_instance")
        _metadata(item, "object_id", oid)
        _metadata(item, "instance_id", 0)
        _metadata(item, "identify_id", oid)
    if edits:
        raise ERROR("En ændret del findes ikke længere på pladen.")
    low, high = points.min(axis=0), points.max(axis=0)
    w, d = budget["bed"]
    budget["boxes"].append((low[0]+w/2, high[0]+w/2, low[1]+d/2, high[1]+d/2))


def _arrange_assembly(groups, boxes, bed):
    """Make unsliced, automatically arranged copies visible in other 3MF readers."""
    width, depth = bed
    rows, gap = [], 5
    for i, (x0, x1, y0, y1) in sorted(enumerate(boxes), key=lambda p: p[1][2]-p[1][3]):
        w, h = x1-x0, y1-y0
        row = next((r for r in rows if r["width"]+gap+w <= width), None)
        if row is None:
            row = dict(height=h, width=0, items=[])
            rows.append(row)
        row["width"] += gap if row["items"] else 0
        row["items"].append((i, row["width"], w, h))
        row["width"] += w
    y = (depth-sum(r["height"]+gap for r in rows)+gap)/2
    for row in rows:
        for i, start, w, h in row["items"]:
            left = (width-row["width"])/2+start
            low = y+(row["height"]-h)/2
            for node in groups[i]:
                matrix = geometry._matrix(node)
                matrix[0, 3] += left-boxes[i][0]
                matrix[1, 3] += low-boxes[i][2]
                node.set("transform", _matrix(matrix))
            boxes[i] = (left, left+w, low, low+h)
        y += row["height"]+gap


def tower_position(bed, config, boxes):
    """Keep the prime tower in reach of every extruder on pre-positioned plates.

    Studio's CLI fallback at (15, 220) is outside the H2D/H2C shared area.
    Start at the installed preset's preferred corner and try clear edges around
    every object. Studio still checks the final toolpaths, brim and tower size.
    """
    width, depth = bed
    left, right, bottom, top = 0, width, 0, depth
    for area in config.get("extruder_printable_area", []):
        if not area:
            continue
        try:
            xs, ys = zip(*(map(float, pair.split("x")) for pair in area.split(",")))
        except (ValueError, AttributeError):
            continue
        left, right = max(left, min(xs)), min(right, max(xs))
        bottom, top = max(bottom, min(ys)), min(top, max(ys))
    try:
        dx, dy = map(float, config.get("default_wipe_tower_pos", "").replace("x", ",").split(","))
    except (ValueError, AttributeError):
        dx, dy = .6, .96
    tower = min(float(config.get("prime_tower_width", 60)), width*.6)
    x0, x1 = left+10, right-10-tower
    y0, y1 = bottom+10, top-65
    start = (max(x0, min(left+dx*(right-left), x1)), max(y0, min(bottom+dy*(top-bottom)-48, y1)))
    xs, ys = {x0, x1, (x0+x1)/2, start[0]}, {y0, y1, (y0+y1)/2, start[1]}
    for a,b,c,d in boxes:
        xs.update((a-tower-9, b+9))
        ys.update((c-61, d+9))
    spots = [(x,y) for x in xs if x0 <= x <= x1 for y in ys if y0 <= y <= y1]
    spots.sort(key=lambda p: (math.dist(start, p), p))
    return next(((x, y) for x,y in spots if all(x+tower+8 < a or b+8 < x or y+60 < c or d+8 < y
                                               for a,b,c,d in boxes)), start)


def export(plates, path, studio=None):
    rows = palette(plates)
    clean = _plates(plates)
    for plate, raw in zip(clean, plates):
        plate["palette"] = raw["palette"]
    manifest_data = json.dumps(dict(schema=SCHEMA, plates=clean), separators=(",", ":"), allow_nan=False).encode()
    if len(manifest_data) > MAX_META:
        raise ERROR("For store projektoplysninger.")
    profile = {**(studio or {}), **_studio_profile(plates[0], rows)}
    application = f"BambuStudio-{STUDIO}" if studio else "Fjord3D"
    bounds = []
    config, build = ET.Element("config"), ET.Element("build")
    sheets = []
    cols = math.ceil(math.sqrt(len(plates)))
    serial = iter(range(2, 100000))
    width, depth = plates[0]["bed"]
    # Use Studio's 20% gap and square grid, even for empty intermediate plates.
    budget = dict(faces=geometry.MAX_FACES, parts=4096)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=4) as archive:
        _paths(archive)
        volumes = _Volumes(archive, plates, rows)
        volumes.identify(build)
        # With external volumes the root contains only light object references.
        with (io.BytesIO() if volumes.external else archive.open("3D/3dmodel.model", "w")) as stream:
            stream.write((volumes.header +
                          f'<metadata name="Application">{application}</metadata>'
                          '<metadata name="BambuStudio:3mfVersion">1</metadata>'
                          '<metadata name="Description">Fjord3D</metadata><resources>').encode())
            stream.write(volumes.materials)
            for i, plate in enumerate(plates):
                if volumes.external:
                    budget["faces"] = geometry.MAX_PLATE_FACES
                sheet = ET.Element("plate")
                sheets.append(sheet)
                _metadata(sheet, "plater_id", i+1)
                _metadata(sheet, "plater_name", clean[i].get("name", f"Plade {i+1}"))
                _metadata(sheet, "locked", "false")
                _metadata(sheet, "filament_map_mode", "Auto For Flush")
                _metadata(sheet, "filament_maps", " ".join(profile["filament_map"]))
                origin = [width*(.5+1.2*(i % cols)), depth*(.5-1.2*(i // cols)), 0.]
                bounds.append([])
                budget.update(boxes=bounds[-1], bed=[width, depth])
                groups = []
                for number, model in enumerate(plate["models"], 1):
                    first = len(build)
                    _model_resources(stream, config, build, sheet, plate, model, number, serial, origin, budget, volumes)
                    groups.append(build[first:])
                if plate.get("assembly") and not plate["assembly"]["manual"]:
                    _arrange_assembly(groups, bounds[-1], [width, depth])
            stream.write(b"</resources>")
            stream.write(ET.tostring(build, encoding="utf-8"))
            stream.write(b"</model>")
            if volumes.external:
                archive.writestr("3D/3dmodel.model", stream.getvalue())
        volumes.finish()
        config.extend(sheets)
        positions = [tower_position(plates[0]["bed"], profile, boxes) for boxes in bounds]
        profile["wipe_tower_x"] = [f"{x:.3f}" for x,_ in positions]
        profile["wipe_tower_y"] = [f"{y:.3f}" for _,y in positions]
        archive.writestr("Metadata/model_settings.config", _xml(config))
        archive.writestr("Metadata/project_settings.config", json.dumps(profile, allow_nan=False))
        archive.writestr(MANIFEST, manifest_data)


def main():
    # Keep untrusted mesh parsing out of the web worker.
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (1800*1024**2, 1800*1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (100, 105))
    try:
        export(path=Path(sys.argv[1]), **json.load(sys.stdin))
    except (ERROR, ValueError) as exc:
        # Only send intentional Danish validation messages to the browser.
        print(json.dumps({"error": str(exc) if isinstance(exc, ERROR)
                          else "Kontrollér modellernes geometri, farver og placeringer."}))
    except Exception:
        print(json.dumps({"error": "Projektet kunne ikke skrives. Kontrollér filerne og projektets størrelse."}))
    else:
        print(json.dumps({"ok": True}))


if __name__ == "__main__":
    main()
