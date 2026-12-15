"""Short authenticated LAN sessions for status, AMS and one-shot print requests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
import select
import ftplib
import hashlib
import ipaddress
import json
import re
import secrets
import socket
import ssl
import time
import zipfile
from xml.etree import ElementTree

from bambu_report import DIRECT, DUAL, H2C, MODELS, calibration_table, status
from printer_filaments import feeds


def address(host):
    try:
        ip = ipaddress.IPv4Address(str(host))
    except ValueError:
        raise ValueError("Angiv en lokal IPv4-adresse uden port eller sti.") from None
    if not any(ip in ipaddress.ip_network(net) for net in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")):
        raise ValueError("Vælg printerens private IPv4-adresse.")
    return str(ip)


_GROUP = "239.255.255.250"
_SERVICE = "urn:bambulab-com:device:3dprinter:1"
_SEARCH = (f"M-SEARCH * HTTP/1.1\r\nHOST: {_GROUP}:1990\r\n"
           f'MAN: "ssdp:discover"\r\nMX: 3\r\nST: {_SERVICE}\r\n\r\n').encode("ascii")


def _announcement(packet, peer):
    """Use only the datagram source. LOCATION and device names are untrusted."""
    if len(packet) > 8192:
        return
    lines = packet.decode("utf-8", "replace").splitlines()
    if not lines or len(lines) > 64 or lines[0] not in (
            "NOTIFY * HTTP/1.1", "HTTP/1.1 200 OK", "HTTP/1.1 200"):
        return
    headers = {}
    for line in lines[1:]:
        if not line:
            break
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if headers.setdefault(key, value) != value:
            return
    serial = headers.get("usn", "")
    if _SERVICE not in (headers.get("nt"), headers.get("st")) or not re.fullmatch("[a-zA-Z0-9]{8,32}", serial):
        return
    try:
        return dict(host=address(peer), serial=serial.upper())
    except ValueError:
        return


def discover():
    found = {}
    with ExitStack() as stack:
        listeners = []
        for port in (2021, 1990, 0):
            if port == 0 and listeners:
                break
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("", port))
            except OSError:
                continue
            sock.setblocking(False)
            with suppress(OSError):
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                socket.inet_aton(_GROUP) + socket.inet_aton("0.0.0.0"))
            listeners.append(sock)
        if not listeners:
            raise OSError("No UDP listener")
        sender = listeners[0]
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for target in ((_GROUP, 1990), (_GROUP, 2021), ("255.255.255.255", 2021)):
            with suppress(OSError):
                sender.sendto(_SEARCH, target)
        end = time.monotonic() + 8
        while len(found) < 32 and (remaining := end - time.monotonic()) > 0:
            ready, _, _ = select.select(listeners, [], [], remaining)
            if not ready:
                break
            for sock in ready:
                try:
                    packet, (peer, _) = sock.recvfrom(8193)
                except OSError:
                    continue
                printer = _announcement(packet, peer)
                if printer:
                    found[printer["serial"]] = printer
                    if len(found) == 32:
                        break
    return list(found.values())


def connect(host, port, pin=None):
    host = address(host)
    if port not in (8883, 990, 322):
        raise ValueError("Ugyldig printertjeneste.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Bambu LAN certificates are self-signed. Authenticate the exact paired
    # certificate on every channel before sending any credentials.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((host, port), timeout=5)
    try:
        stream = context.wrap_socket(raw, server_hostname=host)
        raw = stream
        fingerprint = hashlib.sha256(stream.getpeercert(binary_form=True)).hexdigest()
        if pin is not None and not secrets.compare_digest(pin, fingerprint):
            stream.close()
            raise ValueError("Printerens certifikat er ændret. Kontrollér printeren før ny parring.")
        return stream, fingerprint
    except Exception:
        raw.close()
        raise


def certificates(host):
    """No credentials are sent at discovery. Optional channels may be disabled."""
    def read(port):
        try:
            stream, pin = connect(host, port)
            stream.close()
            return pin
        except OSError:
            return None
    ports = (8883, 990, 322)
    with ThreadPoolExecutor(max_workers=3) as pool:
        return {str(port): pin for port, pin in zip(ports, pool.map(read, ports)) if pin}


class Uncertain(Exception):
    """The printer might have processed the command. Do not retry."""


class Refused(ValueError):
    """An explicit refusal, distinct from a missing response."""


class LoginError(ValueError):
    """The broker rejected the LAN credentials."""


class MissingStatus(ValueError):
    """Login succeeded, but the printer did not provide its status."""


def _string(s):
    data = s.encode()
    return len(data).to_bytes(2, "big") + data


def _send(stream, kind, body):
    size = len(body)
    header = bytearray([kind])
    while True:
        size, digit = divmod(size, 128)
        header.append(digit | (128 if size else 0))
        if not size:
            break
    stream.sendall(header + body)


def _receive(stream, deadline):
    def read(n):
        buf = bytearray()
        while len(buf) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError()
            stream.settimeout(left)
            part = stream.recv(n - len(buf))
            if not part:
                raise ConnectionError()
            buf.extend(part)
        return bytes(buf)
    kind = read(1)[0]
    length = 0
    for shift in range(0, 28, 7):
        digit = read(1)[0]
        length |= (digit & 127) << shift
        if not digit & 128:
            if length > 2_000_000:
                break
            return kind, read(length)
    raise ValueError("Ugyldigt printersvar.")


def exchange(printer, command=None):
    """One bounded session, one publication. Never retry a mutation."""
    action = command and command["command"]
    channel = "system" if action == "ledctrl" else "print"
    read_only = action in (None, "extrusion_cali_get", "get_auto_nozzle_mapping")
    sent = False
    try:
        def mark():
            nonlocal sent
            sent = True
        return _request(printer, command, channel, mark)
    except Refused:
        raise
    except Exception as exc:
        if sent and not read_only:
            raise Uncertain("Ukendt svar. Kontrollér printerens display, før du gør mere.") from exc
        raise


def _request(printer, command, channel, mark):
    serial = printer["serial"]
    base = "device/" + serial
    report = base + "/report"
    sequence = str(secrets.randbelow(900000) + 100000)
    stream, _ = connect(printer["host"], 8883, printer["pins"]["8883"])
    with stream:
        deadline = time.monotonic() + 10
        _send(stream, 0x10, _string("MQTT") + b"\x04\xc2\x00\x1e" +
              _string("fjord-" + secrets.token_hex(6)) + _string("bblp") + _string(printer["code"]))
        if _receive(stream, deadline) != (0x20, b"\x00\x00"):
            raise LoginError("Printeren afviste LAN-login.")
        _send(stream, 0x82, b"\x00\x01" + _string(report) + b"\x00")
        subscribed = False
        state = {}
        until = deadline
        while True:
            try:
                kind, body = _receive(stream, until)
            except (TimeoutError, ConnectionError):
                if not command and state.get("gcode_state"):
                    return status(state, printer["model"])
                if not command:
                    raise MissingStatus("Login lykkedes. Tjek serienummer og Developer Mode på printeren.") from None
                raise
            if kind == 0x90 and not subscribed:
                if body[:2] != b"\x00\x01" or body[2:] not in (b"\x00", b"\x01"):
                    raise MissingStatus("Printerstatus afvist. Kontrollér serienummer og Developer Mode.")
                subscribed = True
                payload = ({channel: {**command, "sequence_id": sequence}} if command else
                           {"pushing": {"sequence_id": sequence, "command": "pushall"}})
                mark()
                _send(stream, 0x32, _string(base + "/request") + b"\x00\x02" + json.dumps(payload).encode())
                continue
            if not subscribed or kind not in (0x30, 0x32) or not body.startswith(_string(report)):
                continue
            data = body[len(_string(report)):]
            if kind == 0x32:
                _send(stream, 0x40, data[:2])
                data = data[2:]
            message = json.loads(data).get(channel, {})
            if not isinstance(message, dict):
                continue
            if command:
                if message.get("command") != command["command"] or str(message.get("sequence_id")) != sequence:
                    continue
                outcome = str(message.get("result", "")).upper()
                if outcome not in ("SUCCESS", "OK", "") or message.get("errno") not in (None, 0, "0"):
                    raise Refused("Printeren afviste handlingen. Kontrollér Developer Mode og printerens display.")
                if command["command"] in ("extrusion_cali_get", "get_auto_nozzle_mapping"):
                    return message
                if not outcome:
                    raise Uncertain("Printeren bekræftede ikke handlingen.")
                return {"accepted": True}
            if message.get("command") == "push_status":
                for key, value in message.items():
                    if isinstance(value, dict) and isinstance(state.get(key), dict):
                        state[key].update(value)
                    else:
                        state[key] = value
                if state.get("gcode_state"):
                    if "ams" in state and ("device" in state or len(state) > 25):
                        return status(state, printer["model"])
                    until = min(until, time.monotonic() + 0.4)


def history(printer, report):
    # Multi-extruder and rack models support an unfiltered full-table query.
    # An empty filament_id here is intentional (Bambu Studio DevCalib).
    response = exchange(printer, {"command": "extrusion_cali_get", "filament_id": ""})
    return calibration_table(response, printer["model"], report.get("nozzles", []))


def control(printer, action, report, confirmed):
    if action in ("pause", "resume", "stop"):
        allowed = {"pause": ("RUNNING",), "resume": ("PAUSE", "PAUSED"),
                   "stop": ("RUNNING", "PAUSE", "PAUSED", "PREPARE")}
        if report["state"] not in allowed[action] or not report.get("job"):
            raise ValueError("Der er ikke et entydigt job til denne handling.")
        if action == "stop" and confirmed is not True:
            raise ValueError("Bekræft stop af det aktuelle print.")
        return exchange(printer, {"command": action, "param": ""})
    if action in ("light-on", "light-off"):
        if not report.get("lights"):
            raise ValueError("Printeren rapporterer ikke kammerlys.")
        mode = action.split("-")[1]
        for node in ("chamber_light", "chamber_light2"):
            if node in report["lights"] and report["lights"][node] != mode:
                exchange(printer, dict(command="ledctrl", led_node=node, led_mode=mode,
                                       led_on_time=500, led_off_time=500, loop_times=0, interval_time=0))
        return {"accepted": True}
    raise ValueError("Ukendt printerhandling.")


def inspect_plate(file):
    with zipfile.ZipFile(file) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
        meta = ElementTree.fromstring(z.read("Metadata/slice_info.config"))
        with z.open("Metadata/plate_1.gcode") as code:
            checksum = hashlib.file_digest(code, "md5").hexdigest()
        if "Metadata/plate_1.gcode.md5" in z.namelist():
            if z.read("Metadata/plate_1.gcode.md5").decode("ascii").strip().lower() != checksum:
                raise ValueError("G-kodens kontrolsum passer ikke.")
    materials = [None] * len(cfg["filament_colour"])
    tools = {n.get("id"): n for n in meta.findall("plate/nozzle")}
    for f in meta.findall("plate/filament"):
        tool = tools.get(f.get("group_id"))
        if tool is None or tool.get("extruder_id") not in ("1", "2") or not f.get("nozzle_diameter") or not f.get("type"):
            raise ValueError("Printfilen mangler en entydig dyse eller materialetype.")
        materials[int(f.get("id")) - 1] = dict(extruder=int(tool.get("extruder_id")), material=f.get("type"), color=f.get("color", "").upper(),
                                               code=f.get("tray_info_idx", ""), diameter=f.get("nozzle_diameter"),
                                               group=int(f.get("group_id", 0)), flow=f.get("volume_type", "Standard"))
    if not any(materials) or not cfg.get("curr_bed_type"):
        raise ValueError("Manglende materiale- eller pladedata i filen.")
    result = dict(model=cfg["printer_model"], materials=materials, md5=checksum,
                dynamic=str(cfg.get("enable_filament_dynamic_map", "0")).lower() in ("1", "true"),
                bed=cfg.get("curr_bed_type", ""))
    slots = cfg.get("extruder_nozzle_slot")
    if result["model"] in DIRECT and slots and len(slots) == len(materials):
        result["preferred"] = [16 + int(pos) for pos in slots]
    return result


def resolve_groups(printer, plate):
    """Only Studio's dynamic-map files use a version 1 logical group map."""
    if plate["model"] not in (*DIRECT, H2C) or not plate.get("dynamic"):
        return
    groups = {m["group"]: dict(id=m["group"], ext=m["extruder"], dia=float(m["diameter"]),
                               vol="TPU Flow" if m["flow"] == "TPU High Flow" else m["flow"])
              for m in plate["materials"] if m}
    reply = exchange(printer, dict(command="get_auto_nozzle_mapping", version=1,
                                   group_info=[groups[i] for i in sorted(groups)]))
    mapping = reply.get("mapping")
    if (str(reply.get("version")) != "1" or not isinstance(mapping, list) or not 1 <= len(mapping) <= 64
            or any(type(v) is not int or v < -1 or v > 255 for v in mapping)
            or any(not 0 <= i < len(mapping) or not 0 <= mapping[i] < 32 for i in groups)):
        raise ValueError("Printeren kunne ikke knytte alle dysegrupper til fysiske hotends.")
    plate["nozzle_mapping"] = mapping


def check_hardware(plate, report):
    """Match logical slice groups to reported physical tools, fail closed on conflicts."""
    tools = report.get("nozzles") or []
    if report.get("bed_type") and report["bed_type"] != plate.get("bed"):
        raise ValueError("Printeren rapporterer en anden pladetype end printfilen.")
    model = plate["model"]
    preferred = plate.get("preferred", [])
    physical = [-1] * len(plate["materials"])
    for i, material in enumerate(plate["materials"]):
        if not material or "extruder" not in material:
            continue
        requested = preferred[i] if i < len(preferred) else None
        if model == H2C and material["extruder"] == 2:
            if plate.get("dynamic"):
                position = plate["nozzle_mapping"][material["group"]]
            elif requested is not None:
                position = requested
            else:
                matches = [t["position"] for t in tools if t["position"] != 1
                           and t.get("diameter") and float(t["diameter"]) == float(material["diameter"])
                           and t["flow"] == material["flow"]]
                if len(matches) != 1:
                    raise ValueError("Vælg et højre hotend med Automatisk match, og slice pladen igen.")
                position = matches[0]
            if position not in (0, *range(16, 22)):
                raise ValueError("Det valgte hotend passer ikke til højre ekstruder.")
        elif model in DUAL:
            # Sliced file: 1=left and 2=right. MQTT: 1=left and 0=right.
            position = 2 - material["extruder"]
        elif model in DIRECT:
            if plate.get("dynamic"):
                mapped = plate["nozzle_mapping"][material["group"]]
                position = next((t["position"] for t in tools if t["physical"] == mapped), mapped)
            elif requested is not None:
                position = requested
            else:
                # Direct-connected H3C: the group is a logical tool, not a
                # physical rack index. Resolve each tray against reported tools.
                suitable_tools = [t for t in tools if t.get("diameter")
                                  and float(t["diameter"]) == float(material["diameter"])
                                  and t.get("flow") == material["flow"]
                                  and 16 <= t["position"] < 16 + DIRECT[model]]
                if not suitable_tools:
                    raise ValueError("Intet rapporteret hotend passer til filens diameter og flowtype.")
                material.update(positions=[t["position"] for t in suitable_tools],
                                tool=" / ".join(t["label"] for t in suitable_tools), flow_verified=True)
                continue
        elif model in MODELS and material["extruder"] == 1:
            position = 0
        else:
            raise ValueError("Ukendt printermodel.")
        if requested is not None and requested != position:
            raise ValueError("Den fysiske dyse er ændret siden slicing. Synkronisér igen.")
        found = [n for n in tools if n["position"] == position]
        if len(found) != 1 or not found[0]["diameter"]:
            raise ValueError("Printeren oplyser ikke den valgte dyses placering og diameter. Tjek dyserne.")
        tool = found[0]
        if float(tool["diameter"]) != float(material["diameter"]):
            raise ValueError("Dysediameteren passer ikke til printfilen.")
        if tool.get("flow") and tool["flow"] != material["flow"]:
            raise ValueError("Dysens flowtype passer ikke til printfilen.")
        material.update(position=position, tool=tool["label"], units=tool.get("units", []),
                        flow_verified=bool(tool.get("flow")), physical=tool.get("physical", position))
        material["loaded"] = tool.get("loaded")
        physical[i] = position
    if model == H2C and not plate.get("dynamic") and any(p >= 0 and p != 1 for p in physical):
        # Studio V0 addresses the physical hotend per filament. While the
        # printer is replacing a hotend, its position is transient.
        if report.get("replacement") not in (None, 0):
            raise ValueError("Vent til printeren har afsluttet dyseskiftet.")
        plate["nozzle_mapping"] = physical
    plate["external"] = external_route(plate, report)


def external_route(plate, report):
    """Studio DevFilaSystem and DevMapping use a holder ID, slot 0.

    H2D has two fixed holders. On direct-connected racks only offer a route
    actually reported by the printer. Do not guess from a filament index.
    """
    materials = [m for m in plate["materials"] if m]
    if len(materials) != 1:
        return None
    material = materials[0]
    positions = material.get("positions", [material.get("position")])
    routes = []
    for pos in positions:
        if plate["model"] in DUAL:
            uid = 254 if pos == 1 else 255
        elif plate["model"] in DIRECT and pos in range(16, 16 + DIRECT[plate["model"]]):
            uid = 255 - (pos - 16)
        elif plate["model"] in MODELS and pos == 0:
            uid = 255
        else:
            continue
        tools = [n for n in report["nozzles"] if n["position"] == pos]
        if len(tools) != 1:
            continue
        matches = [v for v in report.get("external", []) if v["id"] == uid]
        if len(matches) > 1 or (not matches and plate["model"] in DIRECT):
            continue
        slot = matches[0] if matches else {"id": uid}
        if slot.get("material") and slot["material"].casefold() != material["material"].casefold():
            continue
        if not feeds(plate["model"], tools[0], slot, external=True):
            continue
        routes.append(dict(slot, tool=tools[0]["label"]))
    return routes[0] if len(routes) == 1 else None


def suitable(plate, material, slot):
    if slot["material"].casefold() != material["material"].casefold():
        return False
    if plate["model"] in DIRECT and "positions" in material:
        return slot.get("position") in material["positions"]
    if "position" in material:
        return feeds(plate["model"], material, slot)
    return not material.get("units") or slot["unit"] in material["units"]


def mapping(plate, slots, choices=None):
    result, used = [], set()
    for i, material in enumerate(plate["materials"]):
        if not material:
            result.append(None)
            continue
        compatible = [s for s in slots if suitable(plate, material, s)
                      and (s["unit"], s["slot"]) not in used]
        if choices is not None:
            if (not isinstance(choices, list) or i >= len(choices) or not isinstance(choices[i], list)
                    or len(choices[i]) != 2 or not all(type(v) is int for v in choices[i])):
                raise ValueError(f"Vælg en unik, kompatibel AMS-plads for F{i+1}.")
            compatible = [s for s in compatible if [s["unit"], s["slot"]] == choices[i]]
        else:
            compatible = [s for s in compatible if s["color"] == material["color"] and
                          (not material["code"] or material["code"] == s["code"])]
        if len(compatible) != 1:
            if choices is not None:
                raise ValueError(f"Vælg en unik, kompatibel AMS-plads for F{i+1}.")
            result.append(None)
            continue
        chosen = compatible[0]
        used.add((chosen["unit"], chosen["slot"]))
        result.append([chosen["unit"], chosen["slot"]])
    return result


class _Transfer(ftplib.FTP_TLS):
    def ntransfercmd(self, cmd, rest=None):
        data, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        try:
            secure = self.context.wrap_socket(data, server_hostname=self.host, session=self.sock.session)
            if secure.getpeercert(True) != self.sock.getpeercert(True):
                secure.close()
                raise ValueError("Certifikatet på filkanalen stemmer ikke.")
            return secure, size
        except Exception:
            data.close()
            raise


def upload(printer, file, name, progress=None):
    sock, _ = connect(printer["host"], 990, printer["pins"]["990"])
    with sock, _Transfer(context=sock.context, timeout=30) as ftp:
        ftp.host = printer["host"]
        ftp.sock = sock
        ftp.af = socket.AF_INET
        ftp.file = sock.makefile("r", encoding=ftp.encoding)
        ftp.getresp()
        ftp.login("bblp", printer["code"])
        ftp.prot_p()
        ftp.voidcmd("TYPE I")
        file.seek(0)
        with ftp.transfercmd("STOR " + name) as channel:
            while chunk := file.read(65536):
                channel.sendall(chunk)
                if progress:
                    progress(file.tell())
            # Finish the TLS data stream before asking for the file length.
            # Closing the socket directly can reset a transfer on Windows.
            try:
                channel.unwrap().close()
            except (ssl.SSLEOFError, ConnectionResetError):
                # Some FTPS peers omit the reciprocal close_notify. Still
                # require both a successful control reply and the exact size.
                pass
        ftp.voidresp()
        received = ftp.size(name)
        if received != file.tell():
            raise ValueError(f"Printeren modtog ikke hele filen ({received} af {file.tell()} byte).")


def send(printer, file, plate, choices, expected_slots=None, progress=None, *, receipt=None):
    if printer["model"] != plate["model"]:
        raise ValueError("Printeren matcher ikke printfilen.")
    original_tools = json.dumps(plate["materials"], sort_keys=True)
    external = plate.get("external")

    def addresses(slots):
        # A fresh remaining-percentage estimate alone is not a spool change.
        # Keep the physical, material, colour and calibration checks intact.
        return [{k: v for k, v in slot.items() if k != "remaining"} for slot in slots]

    def ready():
        current = exchange(printer)
        if current["state"] not in ("IDLE", "FINISH") or current["error"] != 0:
            raise ValueError("Printeren er optaget eller melder fejl.")
        if plate.get("dynamic"):
            approved = plate.get("nozzle_mapping")
            resolve_groups(printer, plate)
            if approved != plate.get("nozzle_mapping"):
                raise ValueError("Printeren har ændret dysefordelingen. Gennemgå printet igen.")
        check_hardware(plate, current)
        if json.dumps(plate["materials"], sort_keys=True) != original_tools:
            raise ValueError("Dysens placering eller AMS-forbindelse er ændret.")
        if choices is None:
            if not external or external != plate["external"]:
                raise ValueError("Den eksterne spole passer ikke entydigt til den valgte dyse. Tjek igen.")
            return []
        if not isinstance(choices, list) or len(choices) != len(plate["materials"]):
            raise ValueError("Ugyldigt antal AMS-pladser.")
        if expected_slots is not None and addresses(current["slots"]) != addresses(expected_slots):
            raise ValueError("AMS-indholdet er ændret. Tjek printfilen igen.")
        mapping(plate, current["slots"], choices)
        return addresses(current["slots"])

    selected = ready()
    name = "fjord-" + secrets.token_hex(8) + ".gcode.3mf"
    upload(printer, file, name, progress)
    if selected != ready():
        raise ValueError("AMS-valget er ændret.")
    job = dict(command="project_file", param="Metadata/plate_1.gcode", url="ftp:///" + name,
               subtask_name=plate.get("job_name") or name[:-10], md5=plate["md5"],
               project_id="0", profile_id="0", task_id="0", subtask_id="0", bed_type="auto",
               timelapse=False, bed_leveling=1 if printer["model"] in DUAL else True, use_ams=bool(selected))
    if selected:
        # Keep the older tray index and the explicit unit/slot pair in sync.
        by_id = {(s["unit"], s["slot"]): s for s in selected}
        mapped = mapping(plate, selected, choices)
        job["ams_mapping"] = [-1 if not s else by_id[tuple(s)].get("tray", s[0]*4+s[1] if s[0] < 128 else s[0])
                              for s in mapped]
        job["ams_mapping2"] = [dict(ams_id=s[0], slot_id=s[1]) if s else dict(ams_id=255, slot_id=255)
                               for s in mapped]
    else:
        # SelectMachineDialog::get_ams_mapping_result encodes virtual main
        # and deputy as -1 in v0 and preserves actual holder IDs in v1.
        uid = external["id"]
        job["ams_mapping"] = [uid if m and uid < 254 else -1 for m in plate["materials"]]
        job["ams_mapping2"] = [dict(ams_id=uid, slot_id=0) if m else dict(ams_id=255, slot_id=255)
                               for m in plate["materials"]]
    if plate.get("nozzle_mapping"):
        job["nozzle_mapping"] = plate["nozzle_mapping"]
    result = exchange(printer, job)
    if receipt is not None and result.get("accepted"):
        receipt["archive"] = name
    return result
