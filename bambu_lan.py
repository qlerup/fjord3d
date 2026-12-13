"""Short authenticated LAN sessions for status, AMS and one-shot print requests."""
import ftplib
import hashlib
import ipaddress
import json
import secrets
import socket
import ssl
import time
import zipfile
from xml.etree import ElementTree


def address(host):
    ip = ipaddress.IPv4Address(str(host))
    if not any(ip in ipaddress.ip_network(net) for net in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")):
        raise ValueError("Vælg printerens private IPv4-adresse.")
    return str(ip)


def connect(host, port, pin=None):
    host = address(host)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Bambu LAN certificates are self-signed. Authenticate the exact paired
    # certificate on every channel before sending any credentials.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((host, port), timeout=5)
    try:
        stream = context.wrap_socket(raw, server_hostname=host)
        fingerprint = hashlib.sha256(stream.getpeercert(binary_form=True)).hexdigest()
        if pin is not None and not secrets.compare_digest(pin, fingerprint):
            stream.close()
            raise ValueError("Printerens certifikat er ændret. Kontrollér printeren før ny parring.")
        return stream, fingerprint
    except Exception:
        raw.close()
        raise


def certificates(host):
    pins = {}
    for port in (8883, 990):
        stream, pins[str(port)] = connect(host, port)
        stream.close()
    return pins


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
            raise ValueError("Printeren afviste LAN-login.")
        _send(stream, 0x82, b"\x00\x01" + _string(report) + b"\x00")
        subscribed = False
        state = {}
        while True:
            kind, body = _receive(stream, deadline)
            if kind == 0x90 and not subscribed:
                if body[:2] != b"\x00\x01" or body[2:] not in (b"\x00", b"\x01"):
                    raise ValueError("Printerstatus afvist.")
                subscribed = True
                payload = ({"print": {**command, "sequence_id": sequence}} if command else
                           {"pushing": {"sequence_id": sequence, "command": "pushall"}})
                _send(stream, 0x32, _string(base + "/request") + b"\x00\x02" + json.dumps(payload).encode())
                continue
            if not subscribed or kind not in (0x30, 0x32) or not body.startswith(_string(report)):
                continue
            data = body[len(_string(report)):]
            if kind == 0x32:
                _send(stream, 0x40, data[:2])
                data = data[2:]
            message = json.loads(data).get("print", {})
            if command:
                if message.get("command") == "project_file" and str(message.get("sequence_id")) == sequence:
                    if str(message.get("result")).upper() != "SUCCESS":
                        raise ValueError("Printeren afviste jobbet. Kontrollér LAN-tilstand og printerens display.")
                    return {"accepted": True}
            elif message.get("command") == "push_status":
                state.update(message)
                if "gcode_state" in state and ("ams" in state or len(state) > 25):
                    return status(state)


def status(data):
    ams = data.get("ams") or {}
    slots = []
    for unit in ams.get("ams", []):
        uid = int(unit["id"])
        for tray in unit.get("tray", []):
            index = int(tray["id"])
            if not tray.get("tray_type") or not 0 <= index < 4:
                continue
            if not (0 <= uid < 16 or 128 <= uid < 255):
                continue
            bits = ams.get("tray_exist_bits")
            if uid < 16 and bits not in (None, "") and not int(str(bits), 16) & (1 << (uid * 4 + index)):
                continue
            slots.append(dict(unit=uid, slot=index, material=tray["tray_type"],
                              color=("#" + str(tray.get("tray_color", ""))[:6]).upper(),
                              code=tray.get("tray_info_idx", "")))
    return dict(state=data.get("gcode_state"), name=data.get("subtask_name", ""),
                progress=data.get("mc_percent"), minutes=data.get("mc_remaining_time"),
                layer=data.get("layer_num"), layers=data.get("total_layer_num"),
                bed=data.get("bed_temper"), nozzle=data.get("nozzle_temper"),
                error=data.get("print_error", 0), slots=slots)


def inspect_plate(file):
    with zipfile.ZipFile(file) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
        meta = ElementTree.fromstring(z.read("Metadata/slice_info.config"))
        with z.open("Metadata/plate_1.gcode") as code:
            checksum = hashlib.file_digest(code, "md5").hexdigest()
    materials = [None] * len(cfg["filament_colour"])
    for f in meta.findall("plate/filament"):
        materials[int(f.get("id")) - 1] = dict(material=f.get("type"), color=f.get("color", "").upper(),
                                               code=f.get("tray_info_idx", ""), diameter=f.get("nozzle_diameter"),
                                               group=int(f.get("group_id", 0)), flow=f.get("volume_type", "Standard"))
    if not any(materials):
        raise ValueError("Ingen materialedata i filen.")
    return dict(model=cfg["printer_model"], materials=materials, md5=checksum,
                bed=cfg.get("curr_bed_type", ""))


def mapping(plate, slots, choices=None):
    result, used = [], set()
    for i, material in enumerate(plate["materials"]):
        if not material:
            result.append(None)
            continue
        compatible = [s for s in slots if s["material"].upper() == material["material"].upper()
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


def upload(printer, file, name):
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


def send(printer, file, plate, choices, expected_slots=None):
    if printer["model"] != plate["model"]:
        raise ValueError("Printeren matcher ikke printfilen.")
    def ready():
        current = exchange(printer)
        if current["state"] not in ("IDLE", "FINISH") or int(current["error"] or 0):
            raise ValueError("Printeren er optaget eller melder fejl.")
        if choices is None:
            if sum(bool(m) for m in plate["materials"]) != 1:
                raise ValueError("Vælg AMS-pladser til flerfarveprint.")
            return []
        if not isinstance(choices, list) or len(choices) != len(plate["materials"]):
            raise ValueError("Ugyldigt antal AMS-pladser.")
        if expected_slots is not None and current["slots"] != expected_slots:
            raise ValueError("AMS-indholdet er ændret. Tjek printfilen igen.")
        return mapping(plate, current["slots"], choices)

    selected = ready()
    name = "fjord-" + secrets.token_hex(8) + ".gcode.3mf"
    upload(printer, file, name)
    if selected != ready():
        raise ValueError("AMS-valget er ændret.")
    job = dict(command="project_file", param="Metadata/plate_1.gcode", url="file:///sdcard/" + name,
               subtask_name=name[:-10], md5=plate["md5"], project_id="0", profile_id="0", task_id="0",
               subtask_id="0", bed_type="auto", timelapse=False, bed_leveling=True, use_ams=bool(selected))
    if selected:
        job["ams_mapping"] = [-1 if not s else s[0]*4+s[1] if s[0] < 128 else s[0] for s in selected]
        job["ams_mapping2"] = [dict(ams_id=s[0], slot_id=s[1]) if s else dict(ams_id=255, slot_id=255)
                               for s in selected]
    try:
        return exchange(printer, job)
    except OSError as exc:
        raise ValueError("Ukendt svar efter afsendelse. Kontrollér printeren før et nyt forsøg.") from exc
