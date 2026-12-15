"""Pinned, read-only Bambu LAN live view.

Only the paired TLS connection is used. Treat SDP track names as untrusted
data. Never follow URLs, open UDP sockets, or pass credentials to a player.
"""
import base64
from collections import deque
import hashlib
import io
import re
import secrets
import time
from urllib.request import parse_http_list, parse_keqv_list
from urllib.parse import urlsplit

import av

import bambu_lan as lan

START = b"\x00\x00\x00\x01"


class CameraError(Exception):
    def __init__(self, issue="Kameraet sendte et uventet videosvar."):
        self.issue = issue
        super().__init__(issue)


def authorization(challenge, code, method, uri, count):
    scheme, _, values = challenge.partition(" ")
    if scheme.lower() == "basic":
        return "Basic " + base64.b64encode(("bblp:" + code).encode()).decode("ascii")
    if scheme.lower() != "digest":
        raise CameraError()
    fields = parse_keqv_list(parse_http_list(values))
    algorithm = fields.get("algorithm", "MD5").upper()
    if algorithm not in ("MD5", "SHA-256"):
        raise CameraError()
    def digest(value):
        return hashlib.new(algorithm.replace("-", "").lower(), value.encode()).hexdigest()
    realm, nonce = fields["realm"], fields["nonce"]
    parts = dict(username="bblp", realm=realm, nonce=nonce, uri=uri)
    if "opaque" in fields:
        parts["opaque"] = fields["opaque"]
    qop = ""
    middle = nonce
    if "qop" in fields:
        if "auth" not in fields["qop"].split(","):
            raise CameraError()
        nc = f"{count:08x}"
        parts["cnonce"] = secrets.token_hex(12)
        middle += ":" + nc + ":" + parts["cnonce"] + ":auth"
        qop = f", qop=auth, nc={nc}"
    parts["response"] = digest(digest(f"bblp:{realm}:{code}") + ":" + middle + ":" + digest(method + ":" + uri))
    if any('"' in v or "\\" in v or not v.isprintable() for v in parts.values()):
        raise CameraError()
    # Legacy RTSP servers may require every field to be quoted. MD5 is
    # implicit when the challenge omits algorithm, so mirror that omission.
    algorithm_field = f", algorithm={algorithm}" if "algorithm" in fields else ""
    return "Digest " + ", ".join(f'{k}="{v}"' for k, v in parts.items()) + algorithm_field + qop


class Session:
    def __init__(self, stream, printer, deadline):
        self.socket = stream
        self.code = printer["code"]
        self.uri = f'rtsps://{printer["host"]}:322/streaming/live/1'
        self.seq = 0
        self.challenge = None
        self.deadline = deadline
        self.buffer = bytearray()
        self.early = deque()
        self.stage = "DESCRIBE"

    def read(self, length):
        while len(self.buffer) < length:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError()
            self.socket.settimeout(min(left, 6))
            data = self.socket.recv(65536)
            if not data:
                raise CameraError()
            self.buffer.extend(data)
        value = bytes(self.buffer[:length])
        del self.buffer[:length]
        return value

    def request(self, method, uri, headers):
        self.stage = method
        for attempt in range(2):
            self.seq += 1
            lines = [f"{method} {uri} RTSP/1.0", f"CSeq: {self.seq}", "User-Agent: Fjord3D", *headers]
            if self.challenge:
                lines.append("Authorization: " + authorization(self.challenge, self.code, method, uri, self.seq))
            self.socket.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
            # Binary interleaved frames can precede the PLAY status line.
            first = self.read(1)
            while method == "PLAY" and first == b"$":
                if len(self.early) >= 32:
                    raise CameraError("For mange videopakker før kameraets PLAY-svar.")
                self.early.append(self.interleaved(first))
                first = self.read(1)
            header = bytearray(first)
            while not header.endswith(b"\r\n\r\n"):
                if len(header) > 16384:
                    raise CameraError()
                header.extend(self.read(1))
            status, *fields = header.decode("latin-1").split("\r\n")
            reply = {k.strip().lower(): v.strip() for k, _, v in
                     (f.partition(":") for f in fields if ":" in f)}
            length = int(reply.get("content-length", 0))
            if not 0 <= length <= 65536 or reply.get("cseq", str(self.seq)) != str(self.seq):
                raise CameraError()
            body = self.read(length)
            if status.startswith("RTSP/1.0 200"):
                return reply, body
            if not attempt and status.startswith("RTSP/1.0 401"):
                self.challenge = reply["www-authenticate"]
            elif status.startswith(("RTSP/1.0 401", "RTSP/1.0 403")):
                raise CameraError(f"Kameraet afviste adgang ved {method} (RTSP {status[9:12]}).")
            else:
                match = re.match(r"RTSP/1.0 ([0-9]{3})", status)
                if match:
                    raise CameraError(f"Kameraet afviste {method} (RTSP {match[1]}).")
                raise CameraError()
        raise CameraError()

    def describe(self):
        _, raw = self.request("DESCRIBE", self.uri, ["Accept: application/sdp"])
        self.stage = "SDP"
        tracks = re.split(r"(?m)^m=", raw.decode("utf-8", errors="replace"))
        for track in tracks[1:]:
            if not track.startswith("video "):
                continue
            fmt = re.search(r"(?im)^a=rtpmap:(\d+) (H264|H265|HEVC)/", track)
            control = re.search(r"(?m)^a=control:([^\r\n]+)", track)
            if not fmt or not control:
                continue
            target = control[1].strip()
            if "://" in target:
                target = urlsplit(target).path.rsplit("/", 1)[-1]
            if not re.fullmatch(r"[a-zA-Z0-9_=-]{1,96}", target):
                raise CameraError()
            init = []
            for match in re.finditer(r"sprop-(?:parameter-sets|vps|sps|pps)=([a-zA-Z0-9,=+/]+)", track):
                for value in match[1].split(","):
                    if not value:
                        continue
                    # Some encoders omit the trailing Base64 padding in SDP.
                    padded = value + "=" * (-len(value) % 4)
                    try:
                        init.append(START + base64.b64decode(padded, validate=True))
                    except ValueError as exc:
                        raise CameraError("Ugyldige videoparametre i kameraets SDP-svar.") from exc
            return self.uri + "/" + target, int(fmt[1]), fmt[2].upper() != "H264", b"".join(init)
        raise CameraError()

    def interleaved(self, first):
        if first != b"$":
            raise CameraError("Uventet data i kameraets RTP-strøm.")
        header = self.read(3)
        return header[0], self.read(int.from_bytes(header[1:], "big"))

    def packets(self, target, payload_type):
        headers, _ = self.request("SETUP", target, ["Transport: RTP/AVP/TCP;unicast;interleaved=0-1"])
        sid = headers["session"].split(";")[0]
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", sid):
            raise CameraError()
        self.request("PLAY", self.uri, ["Session: " + sid, "Range: npt=0.000-"])
        while time.monotonic() < self.deadline:
            self.stage = "RTP"
            channel, packet = self.early.popleft() if self.early else self.interleaved(self.read(1))
            if channel or len(packet) < 12 or packet[1] & 127 != payload_type or packet[0] >> 6 != 2:
                continue
            pos = 12 + (packet[0] & 15) * 4
            if packet[0] & 16:
                pos += 4 + 4 * int.from_bytes(packet[pos+2:pos+4], "big")
            if packet[0] & 32:
                packet = packet[:-packet[-1]]
            if pos < len(packet):
                yield packet[pos:]


def nal_units(payload, hevc):
    """Annex B from interleaved RFC 6184 / RFC 7798 packets."""
    typ = (payload[0] >> 1) & 63 if hevc else payload[0] & 31
    offset = 2 if hevc else 1
    if typ == (49 if hevc else 28):
        if len(payload) <= offset:
            raise CameraError("Ufuldstændig videopakke fra kameraet.")
        marker = payload[offset]
        head = b""
        if marker & 128:
            head = START + (bytes([(payload[0] & 129) | ((marker & 63) << 1), payload[1]])
                            if hevc else bytes([(payload[0] & 224) | (marker & 31)]))
        yield head + payload[offset+1:]
    elif typ == (48 if hevc else 24):
        while offset + 2 <= len(payload):
            length = int.from_bytes(payload[offset:offset+2], "big")
            offset += 2
            if length == 0 or offset + length > len(payload):
                raise CameraError()
            yield START + payload[offset:offset+length]
            offset += length
    elif typ < (48 if hevc else 24):
        yield START + payload


def frames(printer, seconds=48):
    if not printer.get("pins", {}).get("322"):
        raise CameraError()
    try:
        stream, _ = lan.connect(printer["host"], 322, printer["pins"]["322"])
    except OSError as exc:
        raise CameraError("Fjord3D kunne ikke oprette en sikker forbindelse til kameraet på TCP 322.") from exc
    with stream:
        now = time.monotonic()
        session = Session(stream, printer, now + min(9, seconds))
        try:
            yield from _decode(session, now, seconds)
        except (CameraError, TimeoutError, ConnectionError):
            raise
        except Exception as exc:
            # Expose only a local stage and exception class, never wire data or credentials.
            raise CameraError(f"Kamerafejl ved {session.stage} ({type(exc).__name__}).") from exc


def _decode(session, now, seconds):
    target, payload_type, hevc, initial = session.describe()
    session.stage = "HEVC" if hevc else "H264"
    codec = av.CodecContext.create("hevc" if hevc else "h264", "r")
    codec.thread_count = 1
    codec.options = {"max_pixels": "9437184"}
    last = 0
    pending = 0
    decode_failed = False
    for payload in session.packets(target, payload_type):
        session.stage = "NAL"
        for chunk in nal_units(payload, hevc):
            pending += len(chunk)
            if pending > 8 * 1024 * 1024:
                raise CameraError()
            session.stage = "DECODE"
            for packet in codec.parse(initial + chunk):
                pending = 0
                try:
                    decoded = codec.decode(packet)
                except av.error.InvalidDataError as exc:
                    # Joining a live stream can yield dependent slices before the first keyframe.
                    if last:
                        raise CameraError("Videostrømmen kunne ikke afkodes.") from exc
                    decode_failed = True
                    continue
                for frame in decoded:
                    current = time.monotonic()
                    if current - last < 0.16:
                        continue
                    last = current
                    session.deadline = now + seconds
                    session.stage = "JPEG"
                    if frame.width > 960:
                        frame = frame.reformat(width=960, height=max(2, round(frame.height * 960 / frame.width)))
                    image = io.BytesIO()
                    frame.to_image().save(image, format="JPEG", quality=78)
                    yield image.getvalue()
            initial = b""
    if decode_failed and not last:
        raise CameraError("Videostrømmen kunne ikke afkodes.")
