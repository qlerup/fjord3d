"""Translate a plate's filament assignments to Bambu Studio 2.9 CLI options."""
import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import slice_paint
import slice_nozzles
from bambu_report import DIRECT, H2C

ROLES = ("wall_filament", "sparse_infill_filament", "solid_infill_filament",
         "support_filament", "support_interface_filament")


def printable_mask(data):
    """Studio records printable sides as bits plus a per-side status field."""
    mask = int(data.get("filament_printable", ["3"])[0])
    levels = int(data.get("filament_extruder_compatibility", ["0"])[0])
    for side in range(2):
        if (levels >> (3 * side)) & 7 == 1:  # hard error
            mask &= ~(1 << side)
    return mask & 3


# Studio NozzleVolumeType numbers are persisted in filament_volume_map.
# 2 (Hybrid) is not a selectable physical nozzle.
FLOW_NAMES = {"standard": "Standard", "high_flow": "High Flow", "tpu_high_flow": "TPU High Flow",
              "tpu285": "TPU285", "e3d_high_flow": "E3D High Flow"}
VOLUME_IDS = {"Standard": 0, "High Flow": 1, "TPU High Flow": 3, "TPU285": 4, "E3D High Flow": 5}
FLOW_IDS = {str(VOLUME_IDS[v]): k for k, v in FLOW_NAMES.items()}


def variant_flows(variants):
    labels = {v.strip().removeprefix("Direct Drive ").removeprefix("Bowden ") for v in variants}
    return [k for k, v in FLOW_NAMES.items() if v in labels]


def machine_flows(machine):
    variants = machine.get("extruder_variant_list", [])
    return [variant_flows(g.split(",")) for g in variants] or [["standard"]]


def high_flow_support(machine):
    return ["high_flow" in group for group in machine_flows(machine)]


def flow_name(value):
    if value in ("", None):
        return "Standard"
    if not isinstance(value, str) or value not in FLOW_NAMES:
        raise ValueError("Ugyldig flowtype.")
    return FLOW_NAMES[value]


def has_special_flow(*values):
    return any(v and v != "standard" for v in values)


def require_variant(profile, flow):
    name = flow_name(flow)
    if profile.get("filament_extruder_variant") and (flow or "standard") not in variant_flows(
            profile["filament_extruder_variant"]):
        raise ValueError(f"Vælg en kompatibel dyse til filamentet. Profilen understøtter ikke {name}.")


def single_flow_args(machine, flows, side):
    """For a single filament, route the selected physical nozzle explicitly."""
    limits = list(map(int, machine.get("extruder_max_nozzle_count", ["1"])))
    volumes = [flow_name(f) for f in flows[:len(limits)]]
    supported = machine_flows(machine)
    for i, volume in enumerate(volumes):
        if volume != "Standard" and (i >= len(supported) or flows[i] not in supported[i]):
            raise ValueError(f"{volume} understøttes ikke på den valgte dyse.")
    args = ["--nozzle-volume-type=" + ",".join(volumes)]
    if not 1 <= side <= len(limits):
        raise ValueError("Ugyldig dyse til den valgte printer.")
    args += ["--filament-map-mode=" + ("Nozzle Manual" if max(limits) > 1 else "Manual"),
             "--filament-map=" + str(side), "--filament-nozzle-map=" + str(side - 1),
             "--filament-volume-map=" + str(VOLUME_IDS[volumes[side-1]]),
             "--extruder-nozzle-count=" + ",".join("1" for _ in limits),
             "--extruder-nozzle-volume-type=" + ",".join(volumes)]
    return args


def nozzle_margins(machine, width):
    """Widths reachable by just one nozzle on a dual-extruder bed."""
    areas = machine.get("extruder_printable_area")
    if not isinstance(areas, list) or len(areas) != 2 or re.search(
            r"\b[PH]3C\b", str(machine.get("printer_model") or machine.get("name")), re.I):
        return {}
    try:
        ranges = []
        for area in areas:
            points = [tuple(map(float, pair.split("x"))) for pair in area.split(",")]
            xs = sorted({x for x, y in points})
            ys = {y for x, y in points}
            if len(xs) != 2 or len(ys) != 2 or len(set(points)) != 4:
                return {}
            ranges.append(xs)
    except (ValueError, AttributeError):
        return {}
    (left, end), (start, right) = ranges
    if not (left == 0 <= start < end <= right == width):
        return {}
    return {"left_only_mm": start, "right_only_mm": width - end}


def machine_settings(path, read):
    """Resolve the same local machine inheritance for discovery and preview.

    Unlike the CLI export step, this needs no expanded G-code includes.
    """
    seen = set()

    def collect(current, depth):
        if current in seen or depth > 16:
            return {}
        seen.add(current)
        data = read(current)
        if not isinstance(data, dict):
            return {}
        names = data.get("inherits", [])
        if isinstance(names, str):
            names = [names]
        result = {}
        for name in names if isinstance(names, list) else ():
            if not isinstance(name, str) or not name or "/" in name or "\\" in name or ":" in name:
                continue
            result.update(collect(path.parent / (name + ".json"), depth + 1))
        result.update(data)
        return result

    return collect(path, 0)


def catalog(root, profiles, read, filament_info=None):
    """Use Studio's explicit compatibility lists, including shared presets."""
    rules = read(root.parent.parent / "info" / "multi_nozzle_rules.json") or {}
    models = rules.get("printer_models", {})
    machines = {}
    for name in profiles["printers"]:
        match = re.fullmatch(r"(.+) (\d+\.\d+) nozzle", name)
        if not match:
            continue
        model, size = match.groups()
        inherited = machine_settings(root / "machine" / (name + ".json"), read)
        limits = list(map(int, inherited.get("extruder_max_nozzle_count", ["1"])))
        machines[name] = dict(capacity=4 if limits == [1] else sum(limits), model=model,
                              diameter=size, mixed=size in models.get(model, {}), limits=limits,
                              high_flow=high_flow_support(inherited), flows=machine_flows(inherited),
                              process=inherited.get("default_print_profile", ""), filaments=[], processes=[],
                              filament_sides={}, filament_flows={})
        if model == slice_nozzles.H3C:
            machines[name]["layer_limits"] = slice_nozzles.profile_limits(inherited)
    # Resolve variant metadata once per catalog, including template presets
    # without a compatibility list. Never mix private records into this index.
    variants = {}
    for kind, field in (("process", "processes"), ("filament", "filaments")):
        for path in (root / kind).rglob("*.json"):
            data = read(path) or {}
            if kind == "filament" and data.get("type") == kind:
                variants[data["name"]] = data
            if (data.get("type") != kind or str(data.get("from", "")).lower() == "unsupported"
                    or str(data.get("instantiation", "")).lower() in {"false", "0", "no"}):
                continue
            name = data.get("name", path.stem)
            for printer in data.get("compatible_printers") or []:
                if printer in machines:
                    machines[printer][field].append(name)
                    if kind == "filament" and printable_mask(data) != 3:
                        machines[printer]["filament_sides"][name] = printable_mask(data)
    def filament_field(name, key, depth=0):
        if not name or depth > 16 or name not in variants:
            return None
        data = variants[name]
        if key in data:
            return data[key]
        for template in reversed(data.get("include", [])):
            if (found := filament_field(template, key, depth+1)) is not None:
                return found
        return filament_field(data.get("inherits"), key, depth+1)

    if filament_info is not None:
        # A preset can support many printers. Send its resolved metadata once.
        for name in profiles["filament_profiles"]:
            info = {}
            for key, field in (("material", "filament_type"), ("vendor", "filament_vendor"),
                               ("color", "default_filament_colour"), ("filament_id", "filament_id")):
                value = filament_field(name, field)
                if value:
                    info[key] = value[0] if isinstance(value, list) else value
            filament_info[name] = info

    for entry in machines.values():
        for name in entry["filaments"]:
            available = variant_flows(filament_field(name, "filament_extruder_variant") or [])
            if available:
                entry["filament_flows"][name] = available
        if entry["process"] not in entry["processes"]:
            entry["process"] = next((p for p in entry["processes"] if "Standard" in p), "")
        for field in ("processes", "filaments"):
            entry[field].sort()
    return machines


def prepare(request, machine, machines, primary, process, overrides):
    if not isinstance(request, dict) or machine not in machines:
        raise ValueError("Vælg en printerprofil til flerfarveprint.")
    rows = request.get("rows")
    info = machines[machine]
    slots = request.get("nozzle_slots")
    if "nozzle_regions" in request:
        if info["model"] != slice_nozzles.H3C or not slots:
            raise ValueError(slice_nozzles.NO_MATCH)
        if not request.get("roles") or any(k in request for k in ("layout", "paint", "part_paint")):
            raise ValueError(slice_nozzles.CONFLICT)
    if slots is not None:
        if (info["model"] not in DIRECT or not isinstance(slots, list) or not isinstance(rows, list)
                or len(slots) != len(rows) or any(type(n) is not int or not 1 <= n <= info["capacity"] for n in slots)
                or len(set(slots)) != len(slots)):
            raise ValueError("Vælg en unik dyse til hvert filament på magasinet.")
    minimum = 1 if "layout" in request or (slots and request.get("roles")) else 2
    if not isinstance(rows, list) or not minimum <= len(rows) <= 9:
        raise ValueError("Vælg mellem 2 og 9 filamenter.")
    sides = request.get("extruders")
    if sides is not None and (len(info["limits"]) != 2 or not isinstance(sides, list)
                              or len(sides) != len(rows) or any(type(v) is not int or v not in (1, 2) for v in sides)):
        raise ValueError("Vælg en gyldig ekstruder for hvert filament.")
    hotends = request.get("hotends")
    if hotends is not None and (info["model"] != H2C or not sides or not isinstance(hotends, list)
                                or len(hotends) != len(rows) or any(
                                    type(v) is not int or (v != 1 if ext == 1 else v != 0 and not 16 <= v <= 21)
                                    for v, ext in zip(hotends, sides))):
        raise ValueError("Ugyldig H2C-fordeling.")
    if process not in info["processes"]:
        raise ValueError("Vælg en kompatibel printprofil.")
    if set(overrides).intersection({"filament_map", "filament_map_mode", "filament_nozzle_map", "extruder_nozzle_slot",
                                    "extruder_nozzle_count", "filament_volume_map", "print_extruder_id"}):
        raise ValueError("Dyser styres af projektets filamenter.")
    variants = {v["diameter"]: k for k, v in machines.items() if v["model"] == info["model"]}
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Ugyldigt filament.")
        size = str(row.get("diameter"))
        variant = variants.get(size)
        if not variant or (size != info["diameter"] and not (info["mixed"] and machines[variant]["mixed"])):
            raise ValueError(f'{info["model"]} understøtter ikke denne kombination af dysestørrelser.')
        profile = row.get("profile")
        if profile not in machines[variant]["filaments"]:
            raise ValueError(f"Vælg et kompatibelt filament til {size} mm.")
        if len(info.get("limits", [])) == 2:
            right = (sides[len(selected)] == 2 if sides else
                     bool(selected) or (len(rows) == 1 and request.get("side") == "right"))
            allowed = machines[variant].get("filament_sides", {}).get(profile, 3)
            if not (allowed & (2 if right else 1)):
                label = "højre" if right else "venstre"
                raise ValueError(f"F{len(selected)+1} passer ikke til {label} ekstruder. Skift profil eller rækkefølge.")
        color = str(row.get("color", "")).upper()
        if not re.fullmatch("#[0-9A-F]{6}", color):
            raise ValueError("Vælg en farve for hvert filament.")
        flow = row.get("flow") or "standard"
        flow_name(flow)
        item = dict(machine=variant, diameter=size, profile=profile, color=color, flow=flow)
        if slots:
            item["slot"] = slots[len(selected)]
        if sides:
            item["extruder"] = sides[len(selected)]
        if hotends:
            item["hotend"] = hotends[len(selected)]
        selected.append(item)
    if selected[0]["machine"] != machine or selected[0]["profile"] != primary:
        raise ValueError("Første filament skal matche printerens valgte profil.")
    if "layout" in request:
        import slice_objects
        if "paint" in request or "part_paint" in request or request.get("roles"):
            raise ValueError("Vælg enten objekter, maling eller opgaver.")
        side = request.get("side", "left")
        if side not in ("left", "right"):
            raise ValueError("Vælg venstre eller højre dyse.")
        if sides:
            side = "left" if sides[0] == 1 else "right"
        return dict(rows=selected, roles=None, side=side, layout=slice_objects.prepare(request["layout"], len(rows)))
    paint = request.get("paint")
    if paint is not None or "part_paint" in request:
        others = request.get("part_paint", [])
        if not isinstance(others, list) or not (paint or any(others)) or request.get("roles") is not None:
            raise ValueError("Mal mindst én flade, eller vælg en anden fordeling.")
        slice_paint.validate([paint, *others], len(rows))
        return dict(rows=selected, paint=paint, part_paint=others, roles=None)
    roles = request.get("roles")
    if roles is not None:
        if not isinstance(roles, dict) or set(roles) != set(ROLES):
            raise ValueError("Vælg filament til hver del af printet.")
        if any(type(n) is not int or not 1 <= n <= len(rows) for n in roles.values()):
            raise ValueError("Ugyldigt filamentnummer.")
        if set(roles.values()) != set(range(1, len(rows) + 1)):
            raise ValueError("Tildel hvert filament en opgave eller fjern det.")
    plan = dict(rows=selected, roles=roles)
    if "nozzle_regions" in request:
        slice_nozzles.validate(plan, request["nozzle_regions"], machines, overrides)
    return plan


def routing(plan, machine):
    rows = plan["rows"]
    sizes = [r["diameter"] for r in rows]
    limits = [int(n) for n in machine.get("extruder_max_nozzle_count", ["1"])]
    count = len(rows)
    interchangeable = max(limits) > 1
    ams = limits == [1]
    explicit = "extruder" in rows[0]
    if count > (9 if explicit else 4 if ams else sum(limits)):
        raise ValueError("For mange filamenter til denne dysekonfiguration.")
    # Studio numbers extruders from one and physical nozzle groups from zero.
    installed = [1] if ams else ([1, count - 1] if len(limits) == 2 else [count])
    groups = [0] * count if ams else list(range(count))
    extruders = [1 if i < installed[0] else 2 for i in groups]
    if "slot" in rows[0]:
        if len(limits) != 1 or any(row["slot"] > limits[0] for row in rows):
            raise ValueError("Den valgte dyse findes ikke på printeren.")
        groups = [row["slot"] - 1 for row in rows]
    diameters = sizes[:sum(installed)]
    volumes = [flow_name(row.get("flow")) for row in rows]
    physical_volumes = volumes[:len(diameters)]
    if explicit and count > 1:
        # Filament indices belong to the model. Studio's physical nozzle
        # array is ordered by extruder, even when F1 uses the right nozzle.
        extruders = [r["extruder"] for r in rows]
        groups, right = [], {}
        for i, (row, ext) in enumerate(zip(rows, extruders)):
            if ext == 1:
                groups.append(0)
            else:
                key = row.get("hotend", i if interchangeable else 0)
                groups.append(right.setdefault(key, len(right) + 1))
        if len(right) > limits[1]:
            raise ValueError("Der er valgt for mange højre hotends.")
        installed = [1, max(1, len(right))]
        physical = {}
        for group, size, volume in zip(groups, sizes, volumes):
            if physical.setdefault(group, (size, volume)) != (size, volume):
                raise ValueError("Filamenter på samme dyse skal have samme diameter og flow.")
        # Keep a valid placeholder for an unused extruder. No filament maps to it.
        physical_rows = [physical.get(g, (sizes[0], "Standard")) for g in range(sum(installed))]
        diameters, physical_volumes = map(list, zip(*physical_rows))
    if any(v != "Standard" for v in volumes):
        supported = machine_flows(machine)
        for i, volume in enumerate(volumes):
            ext = 2 if count == 1 and len(limits) == 2 and plan.get("side") == "right" else extruders[i]
            options = rows[i].get("supported_flows", supported)
            if volume != "Standard" and (len(options) < ext or rows[i]["flow"] not in options[ext-1]):
                raise ValueError(f"{volume} understøttes ikke for F{i+1}.")
        if ams and len(set(volumes)) != 1:
            raise ValueError("Én fysisk dyse kræver samme flow til alle farver.")
    if ams and len(set(sizes)) != 1:
        raise ValueError("AMS på én dyse kræver samme diameter for alle farver.")
    def csv(items):
        return ",".join(map(str, items))

    args = [
        "--filament-colour=" + ";".join(r["color"] for r in rows),
        "--filament-map-mode=" + ("Nozzle Manual" if interchangeable else "Manual"),
        "--filament-map=" + csv(extruders),
        "--filament-nozzle-map=" + csv(groups),
        "--filament-volume-map=" + csv(VOLUME_IDS[v] for v in volumes),
        "--extruder-nozzle-count=" + csv(installed),
        "--extruder-nozzle-volume-type=" + csv(physical_volumes),
        "--extruder-nozzle-diameter=" + csv(diameters),
    ]
    if any(v != "Standard" for v in volumes):
        args.append("--nozzle-volume-type=" + csv(physical_volumes[:len(limits)]))
    if len(set(sizes)) > 1:
        args += ["--multi-nozzle-diameter-mode", "--filament-diameter-map=" + ";".join(sizes)]
    if plan.get("layout"):
        if count == 1:
            side = 2 if len(limits) == 2 and plan["side"] == "right" else 1
            groups, extruders = [side-1], [side]
            flows = ["standard", "standard"]
            flows[side-1] = rows[0].get("flow", "standard")
            args = args[:1] + single_flow_args(machine, flows, side)
        args.append("--allow-multicolor-oneplate")
    elif "paint" in plan:
        pass
    elif plan["roles"]:
        for key, number in plan["roles"].items():
            args.append("--" + key.replace("_", "-") + "=" + str(number))
    else:
        args += ["--allow-multicolor-oneplate", "--load-filament-ids=" + csv(range(1, count + 1))]
    if "slot" in rows[0]:
        groups = [row["slot"] - 1 for row in rows]
        args = [a for a in args if not a.startswith("--filament-nozzle-map=")]
        args += ["--extruder-nozzle-slot=" + csv(groups), "--filament-nozzle-map=" + csv(groups)]
    return args, groups, extruders


def verify(archive, plan, machine, *, positioned=False):
    """Never publish a plate silently downgraded by Studio."""
    _, groups, extruders = routing(plan, machine)
    with zipfile.ZipFile(archive) as z:
        info = ElementTree.fromstring(z.read("Metadata/slice_info.config"))
        config = json.loads(z.read("Metadata/project_settings.config"))
        if plan.get("printer") and config.get("printer_settings_id") != plan["printer"]:
            raise ValueError("Printfilen bruger en anden printerprofil.")
        if plan.get("process") and config.get("print_settings_id") != plan["process"]:
            raise ValueError("Printfilen bruger en anden procesprofil.")
        if len(info.findall("plate")) != 1 or "Metadata/plate_1.gcode" not in z.namelist():
            raise ValueError("Alle objekter skal kunne være på én plade.")
        objects = info.findall("plate/object")
        expected = len(plan["layout"]["objects"]) if plan.get("layout") else (
            1 if plan["roles"] or "paint" in plan else len(groups))
        # With --arrange 0 Studio can omit the slice_info object list for
        # an already positioned STL. Verify the actual 3MF build in that case.
        if (positioned and not objects and expected == 1 and not plan.get("layout")
                and info.find("plate/metadata[@key='outside'][@value='false']") is not None):
            build = ElementTree.fromstring(z.read("3D/3dmodel.model"))
            objects = build.findall("{*}build/{*}item")
            if any(obj.get("printable") != "1" for obj in objects):
                raise ValueError("Printfilen har en del, der ikke kan printes.")
        if len(objects) != expected or any(
                obj.get("skipped") == "true" for obj in objects):
            raise ValueError("Bambu Studio fik ikke alle objekter med på pladen.")
        parts = {int(f.get("id")): f for f in info.findall("plate/filament")}
        nozzles = {int(n.get("id")): n for n in info.findall("plate/nozzle")}
        if plan["roles"] and any(str(config.get(k)) != str(v) for k, v in plan["roles"].items()):
            raise ValueError("Bambu Studio ændrede filamentfordelingen.")
        if len({r["diameter"] for r in plan["rows"]}) > 1 and config.get("multi_nozzle_diameter_mode") != "1":
            raise ValueError("Bambu Studio aktiverede ikke blandede dysestørrelser.")
        for i in range(1, len(groups) + 1):
            if i not in parts or float(parts[i].get("used_m", 0)) <= 0:
                raise ValueError(f"Filament {i} blev ikke brugt. Kontrollér fyld og support.")
        if plan.get("nozzle_regions"):
            # Studio may sort equivalent hotends in slice_info even though
            # filament_nozzle_map preserves their requested physical slots.
            # Accept a permutation only within the same diameter/flow class.
            if ([int(v) for v in config.get("filament_nozzle_map", [])] != groups
                    or set(parts) != set(range(1, len(groups) + 1)) or set(nozzles) != set(groups)):
                raise ValueError("Bambu Studio ændrede den valgte dysefordeling.")
            actual = [int(parts[i + 1].get("group_id", -1)) for i in range(len(groups))]
            if sorted(actual) != sorted(groups):
                raise ValueError("Bambu Studio ændrede den valgte dysefordeling.")
            for requested, row in zip(groups, plan["rows"], strict=True):
                tool = nozzles[requested]
                if (float(tool.get("nozzle_diameter", 0)) != float(row["diameter"])
                        or tool.get("volume_type") != flow_name(row.get("flow"))):
                    raise ValueError("Dysernes diameter eller flow passer ikke til de valgte hotends.")
            groups = actual
        for i, row in enumerate(plan["rows"]):
            part, nozzle = parts[i + 1], nozzles.get(groups[i])
            if (nozzle is None or int(nozzle.get("extruder_id")) != extruders[i]
                    or int(part.get("group_id")) != groups[i]
                    or float(nozzle.get("nozzle_diameter")) != float(row["diameter"])
                    or float(part.get("nozzle_diameter")) != float(row["diameter"])
                    or nozzle.get("volume_type") != flow_name(row.get("flow"))
                    or part.get("volume_type") != flow_name(row.get("flow"))
                    or part.get("color", "").upper() != row["color"]
                    or config["filament_settings_id"][i] != row["profile"]):
                raise ValueError(f"Bambu Studio ændrede dyse, profil eller farve for filament {i+1}.")


def verify_single(archive, machine_name, process_name, filament_name, flows, side, color=""):
    """Check the actual job, even when the CLI succeeded after a fallback."""
    with zipfile.ZipFile(archive) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
        meta = ElementTree.fromstring(z.read("Metadata/slice_info.config"))
    if machine_name and cfg.get("printer_settings_id") != machine_name:
        raise ValueError("Printfilen bruger en anden printerprofil.")
    if process_name and cfg.get("print_settings_id") != process_name:
        raise ValueError("Printfilen bruger en anden procesprofil.")
    if filament_name and cfg.get("filament_settings_id") != [filament_name]:
        raise ValueError("Printfilen bruger en anden filamentprofil.")
    parts = meta.findall("plate/filament")
    nozzles = {n.get("id"): n for n in meta.findall("plate/nozzle")}
    if len(parts) != 1 or float(parts[0].get("used_m", 0)) <= 0:
        raise ValueError("Printfilen mangler det valgte filament.")
    part = parts[0]
    if color and part.get("color", "").upper() != color.upper():
        raise ValueError("Printfilen bruger en anden filamentfarve.")
    nozzle = nozzles.get(part.get("group_id"))
    if nozzle is None or (side and int(nozzle.get("extruder_id")) != side):
        raise ValueError("Bambu Studio valgte en anden dyse.")
    selected = int(nozzle.get("extruder_id"))
    size = re.search(r" (\d+\.\d+) nozzle$", machine_name)
    if size and (float(part.get("nozzle_diameter")) != float(size[1])
                 or float(nozzle.get("nozzle_diameter")) != float(size[1])):
        raise ValueError("Dysestørrelsen i printfilen svarer ikke til printerprofilen.")
    if selected in (1, 2) and flows[selected-1]:
        desired = flow_name(flows[selected-1])
        if part.get("volume_type") != desired or nozzle.get("volume_type") != desired:
            raise ValueError("Bambu Studio ændrede den valgte flowtype.")
