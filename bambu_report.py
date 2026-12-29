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
H2C = "Bambu Lab H2C"
P3C = "Bambu Lab P3C"
DUAL = (H2D, H2C, "Bambu Lab H2D Pro", "Bambu Lab X2D")
DIRECT = {H3C: 9, P3C: 7}
# Intersection of the pinned Studio printer registry and the slicer catalog.
# These codes are device identities, never derived from an uploaded profile.
DEVICES = {
    H2D: ("094", "O1D"), H3C: ("32X", "N10"), H2C: ("31B", "O1C", "O1C2"),
    "Bambu Lab H2D Pro": ("239", "O1E"), "Bambu Lab H2S": ("093", "O1S"),
    P3C: ("331", "N11"), "Bambu Lab P2S": ("22E", "N7"),
    "Bambu Lab P1P": ("01S", "C11"), "Bambu Lab P1S": ("01P", "C12"),
    "Bambu Lab X2D": ("20P", "N6"), "Bambu Lab X1": ("00W", "3DPrinter-X1"),
    "Bambu Lab X1 Carbon": ("00M", "3DPrinter-X1-Carbon", "X1C"),
    "Bambu Lab X1E": ("03W", "C13"), "Bambu Lab A2L": ("26A", "N9"),
    "Bambu Lab A1": ("039", "N2S"), "Bambu Lab A1 mini": ("030", "N1"),
}
MODELS = tuple(DEVICES)
PRINTERS = Path("/opt/bambu-studio/appdir/resources/printers")
FLOW = {"S": "Standard", "A": "Standard", "X": "Standard", "H": "High Flow", "E": "High Flow", "U": "TPU High Flow",
        "T": "TPU285", "B": "E3D High Flow"}


@lru_cache(maxsize=1)
def studio_models():
    """Studio DevConfigUtil identifies known models by three serial characters.

    Only read the bundled device registry. A private profile must never
    change the transport's hardware checks.
    """
    prefixes = {spec[0]: name for name, spec in DEVICES.items()}
    aliases = {code: name for name, spec in DEVICES.items()
               for code in (name.removeprefix("Bambu Lab "), *spec[1:])}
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


def packed(value, *, target=False):
    """Studio V2 reports the measured temperature below the 16-bit setpoint."""
    n = index(value, 0xffffffff)
    return num(n >> 16 if target else n & 0xffff, high=600) if n is not None else None


def dimensions(record):
    typ = text(record.get("nozzle_id") or record.get("type")).upper()
    diameter = num(record.get("nozzle_diameter", record.get("diameter")), 0.1, 2)
    if not diameter and "-" in typ:
        diameter = num(typ.split("-")[-1], 0.1, 2)
    flow = FLOW.get(typ[1], "") if re.match(r"^H[A-Z]\d\d", typ) else ""
    return str(diameter) if diameter else "", flow or text(record.get("volume_type") or record.get("flow_type"), 40)


def side_label(model, pos, ext=None):
    if pos is not None and pos >= 16:
        return ("Højre · " if model == H2C else "") + f"Hotend {pos - 15}"
    if model in DUAL:
        return {0: "Højre", 1: "Venstre"}.get(pos if pos is not None else ext, "")
    if model in MODELS and model not in DIRECT and pos == 0:
        return "Dyse"
    if pos is not None:
        return f"Position {pos}"
    return ""


def current_slot(value):
    pair = index(value, 65535)
    if pair is not None and pair & 255 != 255:
        return [pair >> 8, pair & 255]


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
        key = 16 + addr if model in DIRECT and addr is not None else pos
        ext = pos if pos < 16 else next((i for i, e in extruders.items() if index(e.get("hnow")) == pos), None)
        diameter, flow = dimensions(row)
        binding = row.get("bind_ams")
        bound = current_slot(row.get("snow", extruders.get(ext, {}).get("snow")))
        raw_temp = row.get("temp")
        if packed(raw_temp) is None and ext is not None:
            raw_temp = extruders.get(ext, {}).get("temp")
        result.append(dict(position=key, physical=pos, extruder=ext, label=side_label(model, key),
                           diameter=diameter, flow=flow, temperature=packed(raw_temp),
                           target=packed(raw_temp, target=True), loaded=bound,
                           units=sorted({index(n) for n in binding if index(n) is not None})
                           if isinstance(binding, list) else []))
    if not result:
        for i, ext in extruders.items():
            if i is None:
                continue
            diameter, flow = dimensions(ext)
            result.append(dict(position=i, physical=i, extruder=i, label=side_label(model, i),
                               diameter=diameter, flow=flow, temperature=packed(ext.get("temp")),
                               target=packed(ext.get("temp"), target=True),
                               units=[], loaded=current_slot(ext.get("snow"))))
    return sorted(result, key=lambda n: n["position"])


def spool_data(tray):
    color = text(tray.get("tray_color")).upper().lstrip("#")[:6]
    return dict(material=text(tray.get("tray_type"), 48),
                color="#" + color if re.fullmatch("[0-9A-F]{6}", color) else "",
                code=text(tray.get("tray_info_idx"), 48),
                variant=text(tray.get("tray_sub_brands"), 64),
                remaining=index(tray.get("remain"), 100))


def _tray_layout(uid, kind, model):
    """(tray number base, presence bit base, size) in Studio's two address spaces."""
    if kind in (6, 7):
        start = 28 if kind == 6 else 37
        return start, start, DIRECT.get(model, 9)
    if 128 <= uid <= 135:
        return uid, 16 + uid - 128, 1
    if kind == 4 or (uid >= 16 and kind != 5):
        return 0, 0, 0
    start = 24 if kind == 5 else uid * 4
    return start, start, 4


def status(data, model=""):
    device = obj(data.get("device"))
    reported_model = text(data.get("printer_model") or data.get("model"), 48)
    reported_model = studio_models()[1].get(reported_model, reported_model)
    if reported_model.startswith("Bambu Lab ") and model and reported_model != model:
        raise ValueError("Den rapporterede printermodel passer ikke til forbindelsen.")
    if not model and reported_model in MODELS:
        model = reported_model
    # The job name is unrelated to the printer's display name.
    printer_name = ""
    for source in (data, device):
        for key in ("printer_name", "dev_name", "device_name"):
            value = source.get(key)
            if isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= 60:
                printer_name = value.strip()
                break
        if printer_name:
            break
    tools = nozzles(device, model)
    if model in MODELS and model not in DUAL and model not in DIRECT:
        # Older single-nozzle printers report the diameter at the top level.
        diameter, flow = dimensions(data)
        if not tools and diameter:
            tools = [dict(position=0, physical=0, extruder=0, label="Dyse", diameter=diameter,
                          flow=flow, units=[], loaded=None, temperature=num(data.get("nozzle_temper"), -40, 600))]
        elif len(tools) == 1 and not tools[0]["diameter"]:
            tools[0]["diameter"] = diameter
    nozzle_target = num(data.get("nozzle_target_temper"), high=600)
    if len(tools) == 1 and tools[0]["physical"] == 0:
        if tools[0].get("target") is None:
            tools[0]["target"] = nozzle_target
        if tools[0].get("temperature") is None:
            tools[0]["temperature"] = num(data.get("nozzle_temper"), -40, 600)
    external = []
    virtual = items(data.get("vir_slot"))
    if not virtual and obj(data.get("vt_tray")):
        virtual = [dict(data["vt_tray"], id=255)]
    for tray in virtual:
        uid = index(tray.get("id"), 255)
        if uid is None or uid < 256 - DIRECT.get(model, 2 if model in DUAL else 1):
            continue
        external.append(dict(id=uid, **spool_data(tray)))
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
        base, offset, count = _tray_layout(uid, unit_type, model)
        # An empty slot and a spool with no material ID are different. Keep
        # the display map separate from the list of routable print materials.
        presence = [bool(bits & (1 << (offset + i))) if bits is not None and bits >= 0 else None
                    for i in range(count)]
        units.append(dict(id=uid, kind=unit_type, presence=presence,
                          extruder=extruder, humidity=num(unit.get("humidity_raw"), high=100),
                          level=index(unit.get("humidity"), 5), zones=zones))
        for tray in items(unit.get("tray")):
            slot = index(tray.get("id"), 15)
            material = text(tray.get("tray_type"), 48)
            if slot is None or slot >= count or presence[slot] is False or not material:
                continue
            presence[slot] = True
            global_id = base + slot
            # An explicit feed from the printer overrides the standard 3H/3P
            # direct-rack routes. Ordinary AMS units can have different bindings.
            paths = [t for t in tools if t.get("loaded") == [uid, slot]]
            conflict = len(paths) > 1
            if not paths and model in DIRECT:
                if unit_type in (6, 7):
                    paths = [t for t in tools if t["position"] == 16 + slot and not t["loaded"]
                             and not (unit_type == 6 and t["flow"] == "TPU285")]
                else:
                    paths = [t for t in tools if uid in t["units"]]
            if not paths and model in DUAL:
                # The unit binding can be missing on older firmware. Retain
                # all candidates on the assigned side for a Vortek rack.
                paths = [t for t in tools if uid in t["units"] and
                         (extruder is None or extruder == int(t["position"] == 1))]
            bound = paths[0] if len(paths) == 1 else None
            slots.append(dict(unit=uid, slot=slot, tray=global_id, **spool_data(tray),
                              position=bound["position"] if bound else None, tool=bound["label"] if bound else "",
                              extruder=extruder, conflict=conflict,
                              k=num(tray.get("k"), high=10),
                              cali=index(tray.get("cali_idx"), 65535)))
    lights = {n.get("node"): n.get("mode") for n in items(data.get("lights_report"))
              if n.get("node") in ("chamber_light", "chamber_light2") and n.get("mode") in ("on", "off")}
    hms = []
    for entry in items(data.get("hms"))[:24]:
        attr = index(entry.get("attr"), 0xffffffff)
        code = index(entry.get("code"), 0xffffffff)
        if attr is not None and code is not None:
            hms.append(f"{attr:08X}-{code:08X}")
    def temperature(field, section, *, target=False):
        value = num(data.get(field), 0 if target else -40, 600)
        if value is not None:
            return value
        raw = data.get("bed_temp") if section == "bed" else None
        if raw is None:
            raw = obj(obj(device.get(section)).get("info")).get("temp")
        return packed(raw, target=target)
    name = text(data.get("subtask_name") or data.get("gcode_file"), 180)
    # Keep only our random upload basename for linking a local job preview.
    # Never use a device-supplied path or URL for reading an image.
    archive = re.search(r"(?:^|/)(fjord-[0-9a-f]{16}\.gcode\.3mf)$", text(data.get("gcode_file"), 260))
    task = [text(data.get(k), 200) for k in ("task_id", "subtask_id", "project_id", "gcode_start_time", "gcode_file")]
    identity = hashlib.sha256(json.dumps([name, *task]).encode()).hexdigest() if name or any(
        x not in ("", "0", "-1") for x in task) else ""
    return dict(printer_model=reported_model, printer_name=printer_name,
                storage_present=data.get("sdcard") if type(data.get("sdcard")) is bool else None,
                state=text(data.get("gcode_state"), 24).upper(), name=name, job=identity,
                archive=archive.group(1) if archive else "",
                progress=num(data.get("mc_percent"), high=100), minutes=index(data.get("mc_remaining_time"), 200000),
                layer=index(data.get("layer_num"), 1000000), layers=index(data.get("total_layer_num"), 1000000),
                bed=temperature("bed_temper", "bed"), chamber=temperature("chamber_temper", "ctc"),
                bed_target=temperature("bed_target_temper", "bed", target=True),
                chamber_target=temperature("ctt", "ctc", target=True),
                nozzle=num(data.get("nozzle_temper"), -40, 600), nozzle_target=nozzle_target, nozzles=tools,
                error=index(data.get("print_error", 0), 0xffffffff), hms=hms, lights=lights,
                bed_id=text(obj(device.get("plate")).get("cur_id"), 32),
                bed_type=text(data.get("bed_type") or obj(device.get("plate")).get("type"), 64),
                replacement=index(obj(device.get("nozzle")).get("tar_id"), 31),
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
        if model in DIRECT and pos in (0, 1):
            pos = next((t["position"] for t in tools if t["physical"] == pos), pos)
        elif model in DUAL and ext in (0, 1) and (model != H2C or pos is None):
            pos = ext
        diameter, flow = dimensions({k: row.get(k, message.get(k)) for k in (
            "nozzle_id", "nozzle_diameter", "diameter", "volume_type", "flow_type")})
        rows.append(dict(name=text(row.get("name")), filament=text(row.get("filament_id")),
                         setting=text(row.get("setting_id")), value=k, diameter=diameter, flow=flow,
                         position=side_label(model, pos, ext), nozzle=pos, extruder=ext,
                         index=index(row.get("cali_idx"), 65535), serial=text(row.get("nozzle_sn"), 72)))
    return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))
