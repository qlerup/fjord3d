"""Read the documented fields of a LAN report, never forward the raw payload.

Protocol reference: BambuStudio v02.09.02.65, DeviceCore DevNozzleSystem,
DevExtruderSystem, DevCalib and DeviceManager::command_get_pa_calibration_tab.
Studio's physical extruder IDs (0 right, 1 left) differ from slice_info.config.
"""
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re

H2D = "Bambu Lab H2D"
H3C = "Bambu Lab H3C"
MODELS = (H2D, H3C)
PRINTERS = Path("/opt/bambu-studio/appdir/resources/printers")
FLOW = {"S": "Standard", "A": "Standard", "X": "Standard", "H": "High Flow", "E": "High Flow", "U": "TPU High Flow",
        "T": "TPU285", "B": "E3D High Flow"}


@lru_cache(maxsize=1)
def studio_models():
    """Studio DevConfigUtil identifies known models by three serial characters.

    Only read the bundled device registry. A private profile must never
    change the transport's hardware checks.
    """
    prefixes = {"094": H2D, "32X": H3C}
    aliases = {"H2D": H2D, "O1D": H2D, "H3C": H3C, "N10": H3C}
    for path in PRINTERS.glob("*.json"):
        try:
            config = json.loads(path.read_bytes())["00.00.00.00"]
            prefix, code, name = config["sn_prefix"], config["printer_type"], config["display_name"]
            if all(isinstance(s, str) and s for s in (prefix, code, name)):
                prefixes.setdefault(prefix, name)
                aliases.setdefault(code, name)
        except (ValueError, KeyError, TypeError, OSError):
            continue
    return prefixes, aliases


def verify_model(serial, model):
    known = studio_models()[0].get(serial[:3])
    if model not in MODELS or (known and model != known):
        raise ValueError("Serienummer og valgt printermodel passer ikke sammen. Kontrollér begge på printeren.")


@lru_cache(maxsize=1)
def stock_names():
    """Translate a reported filament ID for display, outside snapshot comparisons."""
    names = {}
    folder = PRINTERS.parent / "profiles" / "BBL" / "filament"
    for path in folder.glob("* @base.json"):
        try:
            data = json.loads(path.read_bytes())
            code, name = text(data.get("filament_id")), text(data.get("name")).removesuffix(" @base")
            if code and name and data.get("type") == "filament":
                names.setdefault(code, set()).add(name)
        except (ValueError, AttributeError, OSError):
            continue
    return {code: next(iter(labels)) for code, labels in names.items() if len(labels) == 1}


def text(value, size=120):
    return " ".join(str(value).split())[:size] if type(value) in (str, float, int) else ""


def num(value, low=0, high=1_000_000):
    if type(value) not in (int, float, str):
        return None
    try:
        n = float(value)
        if math.isfinite(n) and low <= n <= high:
            return int(n) if n.is_integer() else n
    except (ValueError, OverflowError):
        pass
    return None


def index(value, high=254):
    n = num(value, 0, high)
    return n if isinstance(n, int) else None


def items(value):
    return [v for v in value[:256] if isinstance(v, dict)] if isinstance(value, list) else []


def obj(value):
    return value if isinstance(value, dict) else {}


def bitmask(value):
    try:
        return int(value, 16) if isinstance(value, str) else index(value, 2**53)
    except ValueError:
        return None


def packed(value):
    n = index(value, 0xffffffff)
    return num(n & 0xffff, high=600) if n is not None else None


def dimensions(record):
    typ = text(record.get("nozzle_id") or record.get("type")).upper()
    diameter = num(record.get("nozzle_diameter", record.get("diameter")), 0.1, 2)
    if not diameter and "-" in typ:
        diameter = num(typ.split("-")[-1], 0.1, 2)
    flow = FLOW.get(typ[1], "") if re.match(r"^H[A-Z]\d\d", typ) else ""
    return str(diameter) if diameter else "", flow or text(record.get("volume_type") or record.get("flow_type"), 40)


def side_label(model, pos, ext=None):
    if pos is not None and pos >= 16:
        return f"Hotend {pos - 15}"
    if model == H2D:
        return {0: "Højre", 1: "Venstre"}.get(pos if pos is not None else ext, "")
    if pos is not None:
        return f"Position {pos}"
    return ""


def nozzles(device, model):
    system = obj(device.get("nozzle"))
    present = index(system.get("exist"), 0xffffffff)
    extruders = {index(e.get("id")): e for e in items(obj(device.get("extruder")).get("info"))
                 if index(e.get("id")) is not None}
    result = []
    for row in items(system.get("info")):
        pos = index(row.get("id"), 31)
        if pos is None or (present is not None and not present & (1 << pos)):
            continue
        if text(row.get("type")).startswith(("C", "L", "F")):
            continue
        addr = index(row.get("addr_id"), 15)
        # A mounted SwapTek tool can change position while keeping its rack address.
        key = 16 + addr if model == H3C and addr is not None else pos
        ext = pos if pos < 16 else next((i for i, e in extruders.items() if index(e.get("hnow")) == pos), None)
        diameter, flow = dimensions(row)
        binding = row.get("bind_ams")
        snow = index(row.get("snow"), 65535)
        bound = [snow >> 8, snow & 255] if snow is not None and snow & 255 != 255 else None
        temp = packed(row.get("temp"))
        if temp is None and ext is not None:
            temp = packed(extruders.get(ext, {}).get("temp"))
        result.append(dict(position=key, physical=pos, extruder=ext, label=side_label(model, key),
                           diameter=diameter, flow=flow, temperature=temp, loaded=bound,
                           units=sorted({index(n) for n in binding if index(n) is not None})
                           if isinstance(binding, list) else []))
    if not result:
        for i, ext in extruders.items():
            if i is None:
                continue
            diameter, flow = dimensions(ext)
            result.append(dict(position=i, physical=i, extruder=i, label=side_label(model, i),
                               diameter=diameter, flow=flow, temperature=packed(ext.get("temp")),
                               units=[], loaded=None))
    return sorted(result, key=lambda n: n["position"])


def status(data, model=""):
    device = obj(data.get("device"))
    tools = nozzles(device, model)
    external = []
    virtual = items(data.get("vir_slot"))
    if not virtual and obj(data.get("vt_tray")):
        virtual = [dict(data["vt_tray"], id=255)]
    for tray in virtual:
        uid = index(tray.get("id"), 255)
        if uid is None or uid < (247 if model == H3C else 254):
            continue
        color = text(tray.get("tray_color")).upper().lstrip("#")[:6]
        external.append(dict(id=uid, material=text(tray.get("tray_type"), 48),
                             color="#" + color if re.fullmatch("[0-9A-F]{6}", color) else "",
                             code=text(tray.get("tray_info_idx"), 48)))
    ams = obj(data.get("ams"))
    slots, units = [], []
    bits = bitmask(ams.get("tray_exist_bits"))
    for unit in items(ams.get("ams")):
        uid = index(unit.get("id"))
        if uid is None:
            continue
        flags = bitmask(unit.get("info"))
        unit_type = flags & 15 if flags is not None else (6 if uid == 32 else 0)
        assigned = (flags >> 8) & 15 if flags is not None else None
        zones = [dict(id=index(z.get("zone_id")), humidity=num(z.get("humidity_raw"), high=100),
                      level=index(z.get("humidity"), 5)) for z in items(unit.get("zone_info"))]
        extruder = assigned if assigned in (0, 1) and unit_type else None
        units.append(dict(id=uid, extruder=extruder, humidity=num(unit.get("humidity_raw"), high=100),
                          level=index(unit.get("humidity"), 5), zones=zones))
        for tray in items(unit.get("tray")):
            slot = index(tray.get("id"), 15)
            material = text(tray.get("tray_type"), 48)
            if slot is None or not material:
                continue
            color = text(tray.get("tray_color")).upper().lstrip("#")[:6]
            # Studio DevFilaSystem::GetTrayIndexMap and DevAms::GetTrayId.
            # The presence bit and the command's tray number differ on AMS HT.
            if unit_type in (6, 7):
                if slot > 8:
                    continue
                global_id = bit = (28 if unit_type == 6 else 37) + slot
            elif unit_type == 4 or 128 <= uid <= 135:
                if not 128 <= uid <= 135 or slot:
                    continue
                global_id, bit = uid, 16 + uid - 128
            else:
                if slot > 3 or uid >= 16 and unit_type != 5:
                    continue
                global_id = bit = (24 if unit_type == 5 else uid * 4) + slot
            if bits is not None and not bits & (1 << bit):
                continue
            # An explicit feed from the printer overrides the standard 3H/3P
            # direct-rack routes. Ordinary AMS units can have different bindings.
            paths = [t for t in tools if t.get("loaded") == [uid, slot]]
            if not paths and model == H3C:
                if unit_type in (6, 7):
                    paths = [t for t in tools if t["position"] == 16 + slot and not t["loaded"]
                             and not (unit_type == 6 and t["flow"] == "TPU285")]
                else:
                    paths = [t for t in tools if uid in t["units"]]
            bound = paths[0] if len(paths) == 1 else None
            slots.append(dict(unit=uid, slot=slot, material=material, tray=global_id,
                              position=bound["position"] if bound else None, tool=bound["label"] if bound else "",
                              extruder=extruder,
                              color="#" + color if re.fullmatch("[0-9A-F]{6}", color) else "",
                              code=text(tray.get("tray_info_idx"), 48), k=num(tray.get("k"), high=10),
                              cali=index(tray.get("cali_idx"), 65535)))
    lights = {n.get("node"): n.get("mode") for n in items(data.get("lights_report"))
              if n.get("node") in ("chamber_light", "chamber_light2") and n.get("mode") in ("on", "off")}
    hms = []
    for entry in items(data.get("hms"))[:24]:
        attr = index(entry.get("attr"), 0xffffffff)
        code = index(entry.get("code"), 0xffffffff)
        if attr is not None and code is not None:
            hms.append(f"{attr:08X}-{code:08X}")
    def temperature(field, section):
        value = num(data.get(field), -40, 600)
        if value is not None:
            return value
        return packed(obj(obj(device.get(section)).get("info")).get("temp"))
    name = text(data.get("subtask_name") or data.get("gcode_file"), 180)
    task = [text(data.get(k), 200) for k in ("task_id", "subtask_id", "project_id", "gcode_start_time", "gcode_file")]
    identity = hashlib.sha256(json.dumps([name, *task]).encode()).hexdigest() if name or any(
        x not in ("", "0", "-1") for x in task) else ""
    reported_model = text(data.get("printer_model") or data.get("model"), 48)
    reported_model = studio_models()[1].get(reported_model, reported_model)
    if reported_model.startswith("Bambu Lab ") and model and reported_model != model:
        raise ValueError("Den rapporterede printermodel passer ikke til forbindelsen.")
    return dict(state=text(data.get("gcode_state"), 24).upper(), name=name, job=identity,
                progress=num(data.get("mc_percent"), high=100), minutes=index(data.get("mc_remaining_time"), 200000),
                layer=index(data.get("layer_num"), 1000000), layers=index(data.get("total_layer_num"), 1000000),
                bed=temperature("bed_temper", "bed"), chamber=temperature("chamber_temper", "ctc"),
                nozzle=num(data.get("nozzle_temper"), -40, 600), nozzles=tools,
                error=index(data.get("print_error", 0), 0xffffffff), hms=hms, lights=lights,
                bed_id=text(obj(device.get("plate")).get("cur_id"), 32),
                bed_type=text(data.get("bed_type") or obj(device.get("plate")).get("type"), 64),
                external=external, units=sorted(units, key=lambda u: u["id"]),
                slots=sorted(slots, key=lambda t: (t["unit"], t["slot"])),
                cali_version=text(index(data.get("cali_version"), 0xffffffff), 48))


def calibration_table(message, model, tools):
    """A missing/rejected report is never an empty history. No AMS heuristics."""
    raw = message.get("filaments")
    if (str(message.get("result", "success")).lower() not in ("success", "ok") or
            message.get("errno") not in (None, 0, "0") or not isinstance(raw, list)
            or len(raw) > 4096 or (not raw and not message.get("result"))):
        raise ValueError("Printeren udleverede ikke den gemte Flow Dynamics-tabel.")
    rows = []
    for row in raw:
        k = num(row.get("k_value"), high=10) if isinstance(row, dict) else None
        if k is None:
            raise ValueError("Tabellen indeholdt en ugyldig K-værdi. Ingen værdier er ændret.")
        pos = index(row.get("nozzle_pos", message.get("nozzle_pos")), 31)
        ext = index(row.get("extruder_id", message.get("extruder_id")), 15)
        if model == H3C and pos in (0, 1):
            pos = next((t["position"] for t in tools if t["physical"] == pos), pos)
        elif model == H2D and ext in (0, 1):
            pos = ext
        diameter, flow = dimensions({k: row.get(k, message.get(k)) for k in (
            "nozzle_id", "nozzle_diameter", "diameter", "volume_type", "flow_type")})
        rows.append(dict(name=text(row.get("name")), filament=text(row.get("filament_id")),
                         setting=text(row.get("setting_id")), value=k, diameter=diameter, flow=flow,
                         position=side_label(model, pos, ext), nozzle=pos, extruder=ext,
                         index=index(row.get("cali_idx"), 65535), serial=text(row.get("nozzle_sn"), 72)))
    return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))
