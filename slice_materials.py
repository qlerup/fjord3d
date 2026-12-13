"""Translate a plate's filament assignments to Bambu Studio 2.9 CLI options."""
import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

ROLES = ("wall_filament", "sparse_infill_filament", "solid_infill_filament",
         "support_filament", "support_interface_filament")


def catalog(root, profiles, read):
    """Use Studio's explicit compatibility lists, including shared presets."""
    rules = read(root.parent.parent / "info" / "multi_nozzle_rules.json") or {}
    models = rules.get("printer_models", {})
    machines = {}
    for name in profiles["printers"]:
        data = read(root / "machine" / (name + ".json")) or {}
        match = re.fullmatch(r"(.+) (\d+\.\d+) nozzle", name)
        if not match:
            continue
        model, size = match.groups()
        parent = data
        for _ in range(16):
            if parent.get("extruder_max_nozzle_count") or not parent.get("inherits"):
                break
            parent = read(root / "machine" / (parent["inherits"] + ".json")) or {}
        capacity = sum(map(int, parent.get("extruder_max_nozzle_count", ["1"])))
        machines[name] = dict(capacity=4 if capacity == 1 else capacity, model=model,
                              diameter=size, mixed=size in models.get(model, {}),
                              process=data.get("default_print_profile", ""), filaments=[], processes=[])
    for kind, field in (("process", "processes"), ("filament", "filaments")):
        for path in (root / kind).glob("*.json"):
            data = read(path) or {}
            name = data.get("name", path.stem)
            for printer in data.get("compatible_printers") or []:
                if printer in machines:
                    machines[printer][field].append(name)
    for entry in machines.values():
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
    if not isinstance(rows, list) or not (1 if "layout" in request else 2) <= len(rows) <= 9:
        raise ValueError("Vælg mellem 2 og 9 filamenter.")
    if process not in info["processes"]:
        raise ValueError("Vælg en kompatibel printprofil.")
    if set(overrides).intersection({"filament_map", "filament_map_mode", "filament_nozzle_map",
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
        color = str(row.get("color", "")).upper()
        if not re.fullmatch("#[0-9A-F]{6}", color):
            raise ValueError("Vælg en farve for hvert filament.")
        selected.append(dict(machine=variant, diameter=size, profile=profile, color=color))
    if selected[0]["machine"] != machine or selected[0]["profile"] != primary:
        raise ValueError("Første filament skal matche printerens valgte profil.")
    if "layout" in request:
        import slice_objects
        if request.get("paint") or request.get("roles"):
            raise ValueError("Vælg enten objekter, maling eller opgaver.")
        side = request.get("side", "left")
        if side not in ("left", "right"):
            raise ValueError("Vælg venstre eller højre dyse.")
        return dict(rows=selected, roles=None, side=side, layout=slice_objects.prepare(request["layout"], len(rows)))
    paint = request.get("paint")
    if paint is not None:
        if not isinstance(paint, dict) or not paint or len(paint) > 250000 or request.get("roles") is not None:
            raise ValueError("Mal mindst én flade. Grænsen er 250.000 trekanter.")
        return dict(rows=selected, paint=paint, roles=None)
    roles = request.get("roles")
    if roles is not None:
        if not isinstance(roles, dict) or set(roles) != set(ROLES):
            raise ValueError("Vælg filament til hver del af printet.")
        if any(type(n) is not int or not 1 <= n <= len(rows) for n in roles.values()):
            raise ValueError("Ugyldigt filamentnummer.")
        if set(roles.values()) != set(range(1, len(rows) + 1)):
            raise ValueError("Tildel hvert filament en opgave eller fjern det.")
    return dict(rows=selected, roles=roles)


def routing(plan, machine):
    rows = plan["rows"]
    sizes = [r["diameter"] for r in rows]
    limits = [int(n) for n in machine.get("extruder_max_nozzle_count", ["1"])]
    count = len(rows)
    interchangeable = max(limits) > 1
    ams = limits == [1]
    if count > (4 if ams else sum(limits)):
        raise ValueError("For mange filamenter til denne dysekonfiguration.")
    # Studio numbers extruders from one and physical nozzle groups from zero.
    installed = [1] if ams else ([1, count - 1] if len(limits) == 2 else [count])
    groups = [0] * count if ams else list(range(count))
    extruders = [1 if i < installed[0] else 2 for i in groups]
    diameters = sizes[:sum(installed)]
    if ams and len(set(sizes)) != 1:
        raise ValueError("AMS på én dyse kræver samme diameter for alle farver.")
    def csv(items):
        return ",".join(map(str, items))

    args = [
        "--filament-colour=" + ";".join(r["color"] for r in rows),
        "--filament-map-mode=" + ("Nozzle Manual" if interchangeable else "Manual"),
        "--filament-map=" + csv(extruders),
        "--filament-nozzle-map=" + csv(groups),
        "--filament-volume-map=" + csv([0] * count),
        "--extruder-nozzle-count=" + csv(installed),
        "--extruder-nozzle-volume-type=" + csv(["Standard"] * len(diameters)),
        "--extruder-nozzle-diameter=" + csv(diameters),
    ]
    if len(set(sizes)) > 1:
        args += ["--multi-nozzle-diameter-mode", "--filament-diameter-map=" + ";".join(sizes)]
    if plan.get("layout"):
        if count == 1:
            args = args[:1]
            if len(limits) == 2:
                side = 2 if plan["side"] == "right" else 1
                groups, extruders = [side-1], [side]
                args.extend(["--filament-map-mode=Manual", "--filament-map="+str(side)])
        args.append("--allow-multicolor-oneplate")
    elif plan.get("paint"):
        pass
    elif plan["roles"]:
        for key, number in plan["roles"].items():
            args.append("--" + key.replace("_", "-") + "=" + str(number))
    else:
        args += ["--allow-multicolor-oneplate", "--load-filament-ids=" + csv(range(1, count + 1))]
    return args, groups, extruders


def verify(archive, plan, machine):
    """Never publish a plate silently downgraded by Studio."""
    _, groups, extruders = routing(plan, machine)
    with zipfile.ZipFile(archive) as z:
        info = ElementTree.fromstring(z.read("Metadata/slice_info.config"))
        config = json.loads(z.read("Metadata/project_settings.config"))
        if len(info.findall("plate")) != 1 or "Metadata/plate_1.gcode" not in z.namelist():
            raise ValueError("Alle objekter skal kunne være på én plade.")
        objects = info.findall("plate/object")
        expected = len(plan["layout"]["objects"]) if plan.get("layout") else (
            1 if plan["roles"] or plan.get("paint") else len(groups))
        if len(objects) != expected or any(
                obj.get("skipped") == "true" for obj in objects):
            raise ValueError("Bambu Studio fik ikke alle objekter med på pladen.")
        parts = {int(f.get("id")): f for f in info.findall("plate/filament")}
        nozzles = {int(n.get("id")): n for n in info.findall("plate/nozzle")}
        if len({r["diameter"] for r in plan["rows"]}) > 1 and config.get("multi_nozzle_diameter_mode") != "1":
            raise ValueError("Bambu Studio aktiverede ikke blandede dysestørrelser.")
        for i, row in enumerate(plan["rows"]):
            part, nozzle = parts.get(i + 1), nozzles.get(groups[i])
            if part is None or float(part.get("used_m", 0)) <= 0:
                raise ValueError(f"Filament {i+1} blev ikke brugt. Kontrollér fyld og support.")
            if (nozzle is None or int(nozzle.get("extruder_id")) != extruders[i]
                    or int(part.get("group_id")) != groups[i]
                    or float(nozzle.get("nozzle_diameter")) != float(row["diameter"])
                    or float(part.get("nozzle_diameter")) != float(row["diameter"])
                    or part.get("color", "").upper() != row["color"]
                    or config["filament_settings_id"][i] != row["profile"]):
                raise ValueError(f"Bambu Studio ændrede dyse, profil eller farve for filament {i+1}.")
