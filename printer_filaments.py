"""Live, account-scoped spool inventory and checked slice-to-print assignments."""
from collections import Counter
import hashlib
import json
import re

from bambu_report import DIRECT, DUAL, H2C, MODELS, stock_names
import slice_materials


class Changed(ValueError):
    """The user must see the new material/route before queueing this slice."""


def side(model, position):
    if model in DUAL:
        return "left" if position == 1 else "right"
    return ""


def feeds(model, tool, spool, *, external=False):
    """Match only the printer's physical feed paths. Never infer a side from F1/F2."""
    if spool.get("conflict"):
        return False
    pos = tool["position"]
    uid = spool["id"] if external else spool["unit"]
    if external:
        if model in DIRECT:
            return (pos in range(16, 16 + DIRECT[model]) and 255 - (pos - 16) == uid
                    and tool.get("loaded") in (None, [uid, 0]))
        return uid == (254 if model in DUAL and pos == 1 else 255)
    if tool.get("units") and uid not in tool["units"] and tool.get("loaded") != [uid, spool["slot"]]:
        return False
    if model in DIRECT:
        return spool.get("position") == pos
    if model in DUAL:
        bound = spool.get("position")
        assigned = spool.get("extruder")
        endpoint = int(pos == 1)  # physical 1=left, 0=right including Vortek
        if assigned is not None and endpoint != assigned:
            return False
        if bound is not None:
            return pos == bound
        return assigned == endpoint or uid in tool.get("units", [])
    return model in MODELS and pos == 0


def describe_routes(model, report):
    """For the dashboard only, label unambiguous feeds using the slicer's rules."""
    for external, slots in ((False, report["slots"]), (True, report["external"])):
        for slot in slots:
            if not slot.get("material") or slot.get("position") is not None:
                continue
            paths = [t for t in report["nozzles"] if feeds(model, t, slot, external=external)]
            if len(paths) == 1:
                slot.update(position=paths[0]["position"], tool=paths[0]["label"])


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def stable(slot):
    # Temperature, K, remaining percentage and humidity can change while a
    # dialog is open. None of those identifies the spool or its feed path.
    return {k: slot.get(k) for k in ("unit", "slot", "external", "material", "color", "code", "variant")}


def inventory(printer, report):
    model = printer["model"]
    names = stock_names()
    tools = report.get("nozzles", [])
    positions = [t["position"] for t in tools]
    spools = []
    for ext, group in ((False, report.get("slots", [])), (True, report.get("external", []))):
        for slot in group:
            if not slot.get("material"):
                continue
            uid, n = (slot["id"], 0) if ext else (slot["unit"], slot["slot"])
            s = dict(stable(slot), unit=uid, slot=n, external=ext)
            s["name"] = names.get(s["code"], "") or s["variant"] or s["material"]
            s["remaining"] = slot.get("remaining")
            s["key"] = f"{uid}/{n}"
            paths = []
            for t in tools:
                pos = t["position"]
                if positions.count(pos) != 1 or not t["diameter"]:
                    continue
                if model in DIRECT and pos not in range(16, 16 + DIRECT[model]):
                    continue
                if model in DUAL and pos not in (0, 1) and not (model == H2C and 16 <= pos <= 21):
                    continue
                if not feeds(model, t, slot, external=ext):
                    continue
                flow = t["flow"]
                supported = next((k for k, v in slice_materials.FLOW_NAMES.items() if v == flow), "")
                if flow and not supported:
                    continue
                paths.append(dict(position=pos, side=side(model, pos), label=t["label"],
                                  diameter=t["diameter"], flow=supported,
                                  loaded=t.get("loaded") == [uid, n]))
            s["paths"] = paths
            spools.append(s)
    keys = Counter(s["key"] for s in spools)
    for s in spools:
        if keys[s["key"]] != 1:
            s["paths"] = []
    revision = _fingerprint([printer["serial"], model, [
        (stable(s), s["paths"]) for s in sorted(spools, key=lambda x: x["key"])]])
    return dict(model=model, serial=printer["serial"], spools=spools, revision=revision)


def choice(spool, position):
    tool = next((t for t in spool["paths"] if t["position"] == position), None)
    if tool:
        return dict(stable(spool), tool={k: v for k, v in tool.items() if k != "loaded"})


def verify_match(printer, report, data, materials, model):
    """Validate again against a fresh report, using server-resolved profiles."""
    if printer["model"] != model or printer["serial"] != data.get("serial"):
        raise ValueError("Vælg en forbindelse til den valgte printermodel.")
    live = inventory(printer, report)
    if live["revision"] != data.get("revision"):
        raise Changed("Filament eller dyse er ændret på printeren. Kontrollér fordelingen igen.")
    requests = data.get("choices")
    if not isinstance(requests, list) or not 1 <= len(requests) == len(materials) <= 9:
        raise ValueError("Vælg en spole til hvert filament på pladen.")
    chosen, used = [], set()
    for i, (row, assignment) in enumerate(zip(materials, requests), 1):
        if not isinstance(assignment, dict) or type(assignment.get("position")) is not int:
            raise ValueError(f"Vælg en dyse til F{i}.")
        spools = [s for s in live["spools"] if s["key"] == assignment.get("key")]
        if len(spools) != 1 or spools[0]["key"] in used:
            raise ValueError(f"Vælg en ledig spole til F{i}.")
        spool = spools[0]
        used.add(spool["key"])
        selected = choice(spool, assignment["position"])
        if not selected:
            raise ValueError(f"Spolen er ikke forbundet med den valgte dyse til F{i}.")
        tool = selected["tool"]
        if len(materials) > 1 and model in DUAL and (
                row.get("extruder") != (1 if tool["side"] == "left" else 2)
                or model == H2C and row.get("hotend") != tool["position"]):
            raise ValueError(f"Vælg en dyse til F{i} igen.")
        if (not row["material"] or row["material"].casefold() != spool["material"].casefold()
                or (spool["color"] and row["color"].upper() != spool["color"])):
            raise ValueError(f"Materiale eller farve passer ikke til F{i}.")
        if (tool["diameter"] != row["diameter"] or tool["side"] != row["side"]
                or (tool["flow"] and tool["flow"] != row["flow"])
                or (model == H2C and row.get("hotend", tool["position"]) != tool["position"])
                or (model in DIRECT and row.get("slot") != tool["position"] - 15)):
            raise ValueError(f"Dyse, diameter eller flow passer ikke til F{i}.")
        if spool["external"] and len(requests) > 1:
            raise ValueError("Brug en ekstern spole alene, eller vælg AMS til alle filamenter.")
        chosen.append(selected)
    return chosen


def save(db, fid, assignment):
    if not assignment:
        return
    db.execute("INSERT OR REPLACE INTO lan_slice_assignments(file_id,owner,serial,choices) VALUES(?,?,?,?)",
               (fid, assignment["owner"], assignment["serial"], json.dumps(assignment["choices"])))


def saved_choices(db, fid, owner, printer):
    row = db.execute("SELECT choices FROM lan_slice_assignments WHERE file_id=? AND owner=? AND serial=?",
                     (fid, owner, printer["serial"])).fetchone()
    return json.loads(row[0]) if row else None


def save_project_spools(db, file, owner, plates):
    """Keep the editor's preferred slots private, separate from the portable 3MF."""
    devices = {r[0] for r in db.execute("SELECT serial FROM lan_connections WHERE owner=?", (owner,))}
    for page, plate in enumerate(plates):
        for index, row in enumerate(plate["rows"]):
            hint = row.get("source")
            if not isinstance(hint, dict):
                continue
            serial, key, position = hint.get("serial"), hint.get("key"), hint.get("position")
            if (not isinstance(serial, str) or serial not in devices
                    or not isinstance(key, str) or not re.fullmatch(r"[0-9]{1,3}/[0-9]{1,2}", key)
                    or type(position) is not int or not 0 <= position < 32
                    or hint.get("profile") != row["profile"] or hint.get("color") != row["color"].upper()):
                continue
            db.execute("INSERT INTO lan_project_spools VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (file["id"], str(file["uploaded_at"]), owner, serial, page, index,
                        row["profile"], row["color"].upper(), key, position))


def load_project_spools(db, file, owner, plates):
    # A preference only affects tie-breaking. All candidates still need a live
    # material/colour/route match and a second check immediately before enqueue.
    for serial, page, index, profile, color, key, position in db.execute(
            "SELECT serial,plate,filament,profile,color,address,position FROM lan_project_spools "
            "WHERE file_id=? AND stamp=? AND owner=?", (file["id"], str(file["uploaded_at"]), owner)):
        if 0 <= page < len(plates) and 0 <= index < len(plates[page]["rows"]):
            row = plates[page]["rows"][index]
            if row["profile"] == profile and row["color"].upper() == color:
                row["source"] = dict(serial=serial, key=key, position=position, profile=profile, color=color)


def restore(selected, printer, report, plate, defaults):
    """Suggest the approved slots only while both spool and physical path still match."""
    if not selected:
        return dict(choices=defaults)
    spools = inventory(printer, report)["spools"]
    choices = [None] * len(plate["materials"])
    changed, external = False, False
    for i, m in enumerate(plate["materials"]):
        if not m:
            continue
        saved = selected[i] if i < len(selected) else None
        found = [s for s in spools if saved and stable(s) == stable(saved)
                 and choice(s, saved["tool"]["position"]) == saved]
        if len(found) != 1:
            changed = True
            continue
        pair = [saved["unit"], saved["slot"]]
        if saved["external"] and plate.get("external", None) and plate["external"]["id"] == pair[0]:
            external = True
        elif pair in m["compatible"]:
            choices[i] = pair
        else:
            changed = True
    return dict(choices=choices, matched=True, changed=changed, use_external=external)
