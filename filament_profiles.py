"""Per-account Studio filament presets. No user files enter the system profile path."""
import hashlib
import json
import re
import secrets
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from flask import jsonify, request
from flask_login import current_user, login_required

from slice_materials import printable_mask, variant_flows


SCHEMA = json.loads(Path(__file__).with_name("studio-filament.json").read_text(encoding="utf-8"))["filament"]
SCRIPTS = {"filament_start_gcode", "filament_end_gcode"}
META = {"name", "from", "version", "type", "instantiation", "filament_settings_id", "filament_id"}
COMPATIBILITY = {"compatible_printers", "compatible_prints", "compatible_prints_condition",
                 "compatible_printers_condition", "filament_extruder_variant", "inherits"}
IMPORTABLE = set(SCHEMA) - SCRIPTS - COMPATIBILITY
TUNABLE = IMPORTABLE - {"filament_printable", "filament_extruder_compatibility"}
VARIANTS = {f"{drive} {volume}" for drive in ("Direct Drive", "Bowden")
            for volume in ("Standard", "High Flow", "E3D High Flow")} | {
                "Direct Drive TPU High Flow", "Direct Drive TPU285"}
LIMITS = {"filament_printable": (1, 3), "filament_extruder_compatibility": (0, 63),
          "nozzle_temperature": (1, 350), "nozzle_temperature_initial_layer": (1, 350),
          "nozzle_temperature_range_low": (0, 350), "nozzle_temperature_range_high": (0, 350),
          "filament_flow_ratio": (0.01, 2), "filament_density": (0.01, 50),
          "filament_diameter": (0.1, 5), "filament_max_volumetric_speed": (0, 500),
          "filament_flush_temp": (0, 350), "filament_flush_temp_fast": (0, 350)}
MAX_BATCH = 512
MAX_BYTES = 8 * 1024 * 1024


def name_of(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[\w .+@#&()'%,~/·\-]{1,160}", value)
            or not value.strip() or value != value.strip() or any(v in {"", ".", ".."} for v in value.split("/"))):
        raise ValueError("Brug et profilnavn på 1–160 tegn uden stier eller kontroltegn.")
    return value


def script_id(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@lru_cache(maxsize=3)
def system_scripts(root):
    # A stock startup/shutdown template can be referenced by hash. Custom code
    # cannot be inserted via profile import, the editor, or future database reads.
    scripts = {k: {} for k in SCRIPTS}
    for path in (Path(root) / "filament").rglob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if data.get("type") == "filament":
            for k in SCRIPTS & data.keys():
                scripts[k][script_id(data[k])] = data[k]
    return scripts


def validate_setting(key, values, nvariants):
    option = SCHEMA[key]
    kind = option["kind"]
    if key == "filament_notes":
        if not isinstance(values, str) or len(values) > 1024 or any(ord(v) < 32 for v in values):
            raise ValueError("Ugyldige filamentnoter.")
        return
    lengths = {1, nvariants} if option["variant"] else {1}
    if key.startswith("filament_dev_"):
        lengths |= {2, 3, 4, 8}
    if key in {"nozzle_temperature_range_low", "nozzle_temperature_range_high"}:
        lengths.add(2)
    if not isinstance(values, list) or len(values) not in lengths:
        raise ValueError(f"{key} har forkert antal værdier.")
    for value in values:
        if not isinstance(value, str) or len(value) > 512:
            raise ValueError(f"Ugyldig værdi for {key}.")
        if key == "filament_retraction_distances_when_cut" and value == "0":
            continue  # Disabled per-variant override in P2S system profiles.
        if value == "nil" and option.get("nullable"):
            continue
        if kind == "Strings":
            pattern = {
                "default_filament_colour": r"(?:#[a-fA-F0-9]{6})?",
                "filament_vendor": r"[\w .+@#&()'%,\-]{1,80}",
                "filament_type": r"[\w .+()\-]{1,40}",
                "filament_dev_ams_drying_ams_limitations": r"[\w ,.\-]*",
                "filament_prime_tower_speed_factor_curve": r"[0-9 ,.\-]*",
                "volumetric_speed_coefficients": r"[0-9 ,.\-]*",
            }.get(key)
            valid = pattern and re.fullmatch(pattern, value)
        elif kind == "Enums":
            valid = value in option["choices"]
        elif kind == "Bools":
            valid = value in ("0", "1")
        else:
            pattern = r"-?\d{1,8}" if kind == "Ints" else r"-?\d{1,8}(?:\.\d{1,12})?"
            if kind in {"Percents", "FloatsOrPercents"}:
                pattern += "%?"
            valid = re.fullmatch(pattern, value)
            if valid:
                num = float(value.rstrip("%"))
                low, high = LIMITS.get(key, (-100000, 100000))
                if "_plate_temp" in key:
                    low, high = 0, 150
                valid = max(low, option.get("min", low)) <= num <= min(high, option.get("max", high))
        if not valid:
            raise ValueError(f"Ugyldig værdi for {key}.")


def resolve(raw, base, machines, scripts):
    """Apply a Studio delta to its parent, or accept a complete user preset."""
    if not isinstance(raw, dict) or len(json.dumps(raw)) > 65536:
        raise ValueError("Ugyldig filamentprofil.")
    name = name_of(raw.get("name"))
    if raw.get("type", "filament") != "filament" or str(raw.get("from", "user")).lower() != "user":
        raise ValueError("Vælg en brugeroprettet filamentprofil.")
    unknown = raw.keys() - SCHEMA.keys() - META
    if unknown:
        raise ValueError(f"Indstillingen {min(unknown)[:65]} understøttes ikke.")
    result = dict(base)
    for k in ("compatible_prints", "compatible_prints_condition", "compatible_printers_condition"):
        if k in raw:
            if raw[k] != ([] if k == "compatible_prints" else ""):
                raise ValueError("Betingede kompatibilitetsregler kan ikke importeres.")
            result[k] = raw[k]
    printers = raw.get("compatible_printers", base.get("compatible_printers"))
    if (not isinstance(printers, list) or not printers or len(printers) > len(machines)
            or any(not isinstance(p, str) or p not in machines for p in printers)
            or len(printers) != len(set(printers))):
        raise ValueError("Profilen skal passe til mindst én kendt printer og dysestørrelse.")
    variants = raw.get("filament_extruder_variant", base.get("filament_extruder_variant"))
    if (not isinstance(variants, list) or not variants
            or not all(isinstance(s, str) and s in VARIANTS for s in variants)
            or len(variants) != len(set(variants))):
        raise ValueError("Ugyldige flowvarianter.")
    for key in raw.keys() & IMPORTABLE:
        validate_setting(key, raw[key], len(variants))
        result[key] = raw[key]
    for key in raw.keys() & SCRIPTS:
        ref = raw[key]
        digest = ref.get("studio_sha256") if isinstance(ref, dict) else script_id(ref)
        if not isinstance(digest, str) or digest not in scripts[key]:
            raise ValueError("Kun Bambu Studios indbyggede start- og slutkode kan importeres.")
        result[key] = scripts[key][digest]
    missing = ({"filament_type", "filament_diameter", "filament_flow_ratio", "filament_max_volumetric_speed",
                "nozzle_temperature", "nozzle_temperature_initial_layer"} | SCRIPTS) - result.keys()
    if missing:
        raise ValueError(f"Profilen mangler {min(missing)} eller dens grundprofil.")
    fid = raw.get("filament_id", result.get("filament_id", ""))
    if not isinstance(fid, str) or not re.fullmatch(r"[\w\-]{1,40}", fid):
        raise ValueError("Ugyldigt materiale-id.")
    if float(result.get("nozzle_temperature_range_low", [0])[0]) > float(result.get("nozzle_temperature_range_high", [350])[0]):
        raise ValueError("Minimumstemperaturen er højere end maksimum.")
    # Never carry a system preset's setting ID into the user's independent copy.
    for key in ("setting_id", "inherits", "include", "description"):
        result.pop(key, None)
    result.update(name=name, type="filament", instantiation="true", filament_id=fid,
                  filament_settings_id=[name], compatible_printers=printers,
                  filament_extruder_variant=variants)
    result["from"] = "User"
    return result


def warnings_for(data):
    low = float(data.get("nozzle_temperature_range_low", ["0"])[0])
    high = float(data.get("nozzle_temperature_range_high", ["350"])[0])
    warnings = {}
    for i, variant in enumerate(data["filament_extruder_variant"]):
        for key in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
            values = data[key]
            temp = float(values[i] if i < len(values) else values[0])
            if not low <= temp <= high:
                warnings[variant] = f"{variant} · {temp:g} °C ligger uden for profilens interval på {low:g}–{high:g} °C."
                break
    return warnings


def describe(data):
    return dict(name=data["name"], printers=data["compatible_printers"], material=data["filament_type"][0],
                filament_id=data.get("filament_id", ""),
                vendor=data.get("filament_vendor", [""])[0], color=data.get("default_filament_colour", [""])[0],
                sides=printable_mask(data), variants=data["filament_extruder_variant"], warnings=warnings_for(data))


def list_profiles(db, uid):
    return [dict(describe(json.loads(record[0])), revision=record[1]) for record in
            db.execute("SELECT payload,revision FROM user_filaments WHERE user_id=? ORDER BY name COLLATE NOCASE", (uid,))]


def extend(machines, entries):
    for entry in entries:
        for printer in entry["printers"]:
            if printer in machines:
                machines[printer]["filaments"].append(entry["name"])
                machines[printer].setdefault("filament_flows", {})[entry["name"]] = variant_flows(entry["variants"])
                if entry["sides"] != 3:
                    machines[printer].setdefault("filament_sides", {})[entry["name"]] = entry["sides"]
    return machines


def snapshot(db, uid, primary, plate):
    """Only copy the selected owner's presets into the immutable in-memory job."""
    requested = {primary}
    if isinstance(plate, dict) and isinstance(plate.get("rows"), list):
        for row in plate["rows"][:9]:
            if isinstance(row, dict) and isinstance(row.get("profile"), str):
                requested.add(row["profile"])
    results = {}
    for name in requested:
        found = db.execute("SELECT payload FROM user_filaments WHERE user_id=? AND name=?", (uid, name)).fetchone()
        if found:
            results[name] = json.loads(found[0])
    return results


def materialize(directory, records, root):
    files = {}
    for index, (name, data) in enumerate(records.items()):
        for k in SCRIPTS:
            if script_id(data[k]) not in system_scripts(root)[k]:
                raise ValueError("Filamentets indbyggede G-kode findes ikke i denne version af Studio.")
        path = directory / f"material-{index}.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        files[name] = str(path)
    return files


class Library:
    def __init__(self, app, db, uid):
        self.app, self.db, self.uid = app, db, uid
        data = app._read_bambustudio_profiles()
        if not data.get("profile_root"):
            raise ValueError("Bambu Studios profilmappe mangler.")
        self.root = Path(data["profile_root"])
        self.stock = set(data["filament_profiles"])
        self.machines = app._slice_machine_catalog(data)

    def stock_preset(self, name):
        if name not in self.stock:
            raise ValueError("Grundprofilen blev ikke fundet.")
        path = self.app._pick_profile_json(self.root / "filament", name, fallback_first=False)
        profile, _ = self.app._resolve_effective_slicer_profile_payload(
            self.app._resolve_bambustudio_executable(), path, "filament")
        if profile.get("name") != name:
            raise ValueError("Grundprofilen kunne ikke læses.")
        # A few bundled presets store a scalar for a list-valued option.
        data = {k: [v] if k in TUNABLE and SCHEMA[k]["kind"] != "String" and isinstance(v, str) else v
                for k, v in profile.items()}
        # Base presets may provide more variants than a printer can use.
        # The CLI consumes the leading slots and repeats the first when needed.
        count = len(data["filament_extruder_variant"])
        for k in data.keys() & TUNABLE:
            if SCHEMA[k]["variant"] and len(data[k]) not in (1, count):
                data[k] = (data[k] + data[k][:1] * count)[:count]
        return data

    def lookup(self, name):
        if not isinstance(name, str) or not name:
            raise ValueError("Vælg en profil.")
        if name in self.stock:
            return self.stock_preset(name), None
        row = self.db.execute("SELECT payload,revision FROM user_filaments WHERE user_id=? AND name=?",
                              (self.uid, name)).fetchone()
        if not row:
            raise ValueError("Profilen blev ikke fundet på denne konto.")
        return json.loads(row[0]), row[1]

    def store(self, profile):
        self.db.execute(
            "INSERT INTO user_filaments(user_id,name,payload,revision) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id,name) DO UPDATE SET payload=excluded.payload,revision=excluded.revision",
            (self.uid, profile["name"], json.dumps(profile, ensure_ascii=False), secrets.token_hex(12)))

    def import_batch(self, body):
        batch = body.get("profiles")
        if not isinstance(batch, list) or not 1 <= len(batch) <= MAX_BATCH:
            raise ValueError(f"Vælg mellem 1 og {MAX_BATCH} filamentprofiler.")
        by_name = {}
        for raw in batch:
            name = name_of(raw.get("name") if isinstance(raw, dict) else None)
            if name in self.stock or name in by_name:
                raise ValueError("Flere profiler har samme navn, eller navnet findes i standardbiblioteket.")
            by_name[name] = raw
        resolved = {}
        scripts = system_scripts(self.root)

        def visit(name, chain=()):
            if name in resolved:
                return resolved[name]
            if name in chain or len(chain) > 16:
                raise ValueError("Cirkulær eller for lang kæde af grundprofiler.")
            raw = by_name[name]
            parent = raw.get("inherits", "")
            if not isinstance(parent, str):
                raise ValueError("Ugyldig grundprofil.")
            base = {}
            if parent:
                base = visit(parent, chain + (name,)) if parent in by_name else self.lookup(parent)[0]
            resolved[name] = resolve(raw, base, self.machines, scripts)
            return resolved[name]

        counts = dict(created=0, updated=0, unchanged=0, conflicts=0)
        for i, name in enumerate(by_name, 1):
            try:
                profile = visit(name)
            except ValueError as exc:
                raise ValueError(f"Profil {i} · {exc}") from exc
            row = self.db.execute("SELECT payload FROM user_filaments WHERE user_id=? AND name=?",
                                  (self.uid, name)).fetchone()
            if row and json.loads(row[0]) == profile:
                counts["unchanged"] += 1
            elif row and body.get("replace") is not True:
                counts["conflicts"] += 1
            else:
                counts["updated" if row else "created"] += 1
                if body.get("preview") is not True:
                    self.store(profile)
        return dict(**counts, warnings=sum(bool(warnings_for(p)) for p in resolved.values()))

    def handle(self, body):
        action = body.get("action")
        if action == "import":
            return self.import_batch(body)
        source = body.get("source")
        parent, revision = self.lookup(source)
        if action == "get":
            return dict(revision=revision, profile=describe(parent),
                        values={k: v for k, v in parent.items() if k in TUNABLE},
                        schema={k: SCHEMA[k] for k in sorted(TUNABLE)})
        if revision != body.get("revision"):
            raise ValueError("Profilen er ændret. Åbn den igen, så du ikke overskriver nyere ændringer.")
        if action == "delete":
            if not revision:
                raise ValueError("Standardprofiler kan ikke slettes.")
            self.db.execute("DELETE FROM user_filaments WHERE user_id=? AND name=?", (self.uid, source))
            return {}
        if action != "save":
            raise ValueError("Ukendt handling.")
        edits = body.get("values")
        if not isinstance(edits, dict) or edits.keys() - TUNABLE:
            raise ValueError("Ugyldige profilændringer.")
        name = name_of(body.get("name"))
        if name in self.stock:
            raise ValueError("Giv din kopi et andet navn end standardprofilen.")
        if name != source and self.db.execute("SELECT 1 FROM user_filaments WHERE user_id=? AND name=?",
                                              (self.uid, name)).fetchone():
            raise ValueError("Dette navn er allerede i brug. Vælg et nyt navn.")
        printers = body.get("printers", parent["compatible_printers"])
        if not isinstance(printers, list) or not all(p in parent["compatible_printers"] for p in printers):
            raise ValueError("Brug en grundprofil for den ønskede printer og dyse.")
        profile = resolve(dict(edits, name=name, compatible_printers=printers), parent,
                          self.machines, system_scripts(self.root))
        self.store(profile)
        return dict(profile=describe(profile))


def register(app):
    @app.app.post("/api/slice/filaments")
    @login_required
    def user_filaments():
        if not current_user.is_admin:
            return jsonify(ok=False, error="Ingen adgang."), 403
        if not request.is_json or not request.content_length or request.content_length > MAX_BYTES:
            return jsonify(ok=False, error="Vælg JSON-filer på tilsammen højst 8 MB."), 400
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(ok=False, error="Ugyldig forespørgsel."), 400
        try:
            with closing(app.get_conn()) as db:
                library = Library(app, db, int(current_user.id))
                if body.get("action") != "get":
                    db.execute("BEGIN IMMEDIATE")
                result = library.handle(body)
                db.commit()
                response = jsonify(ok=True, **result)
                response.headers["Cache-Control"] = "private, no-store"
                return response
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
