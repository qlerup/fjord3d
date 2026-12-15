"""A TLS loopback peer exercises Bambu's MQTT and implicit FTPS wire formats."""
import datetime
import hashlib
import io
import json
import socket
import ssl
import struct
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

import bambu_lan as lan


@pytest.fixture
def peer(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-datetime.timedelta(minutes=1))
            .not_valid_after(now+datetime.timedelta(hours=1)).sign(key,hashes.SHA256()))
    path = tmp_path / "loopback.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(path)
    pin = cert.fingerprint(hashes.SHA256()).hex()
    return server, dict(serial="VIRTUAL01", code="LOCALTEST", host="192.168.10.249",
                        model="Bambu Lab H3C", pins={"8883":pin, "990":pin})


def listener():
    sock = socket.socket()
    sock.settimeout(8)
    sock.bind(("127.0.0.1",0))
    sock.listen()
    return sock


@contextmanager
def accept(sock, tls):
    connection,_ = sock.accept()
    connection.settimeout(6)
    with connection, tls.wrap_socket(connection, server_side=True) as channel:
        yield channel


def redirect(monkeypatch, ports):
    real = socket.create_connection

    def local(addr, *args, **kwargs):
        host, port = addr
        if host != "127.0.0.1":
            assert host == "192.168.10.249" and port in ports, "unexpected external connection"
            port = ports[port].getsockname()[1]
        return real(("127.0.0.1",port),*args,**kwargs)

    monkeypatch.setattr(socket, "create_connection", local)


def packet(reader):
    command = reader.read(1)[0]
    length = 0
    for shift in range(0, 28, 7):
        byte = reader.read(1)[0]
        length += (byte & 127) << shift
        if byte < 128:
            return command, reader.read(length)
    raise AssertionError("invalid length")


def string(value):
    data = value.encode("ascii")
    return struct.pack("!H",len(data))+data


def report(sock, data):
    payload = string("device/VIRTUAL01/report") + json.dumps({"print":data}).encode("ascii")
    length = len(payload)
    assert 0 < length < 16384
    sock.sendall(bytes([0x30, length]) if length < 128 else bytes([0x30, 128 | (length % 128), length // 128]))
    # Deliberately split the response across TLS records.
    sock.sendall(payload[:9])
    sock.sendall(payload[9:])


def mqtt(sock, tls):
    jobs = []
    for operation in ("status", "status", "print"):
        with accept(sock,tls) as stream, stream.makefile("rb") as reader:
            kind, body = packet(reader)
            assert kind==0x10 and body.startswith(string("MQTT")+b"\x04\xc2")
            assert body.endswith(string("bblp")+string("LOCALTEST"))
            stream.sendall(b"\x20\x02\x00\x00")
            assert packet(reader) == (0x82, b"\x00\x01"+string("device/VIRTUAL01/report")+b"\x00")
            stream.sendall(b"\x90\x03\x00\x01\x00")
            cmd, body = packet(reader)
            prefix = string("device/VIRTUAL01/request")+b"\x00\x02"
            assert cmd==0x32 and body.startswith(prefix)
            request=json.loads(body[len(prefix):])
            stream.sendall(b"\x40\x02\x00\x02")
            if operation == "print":
                job=request["print"]
                assert job["command"]=="project_file"
                jobs.append(job)
                report(stream,dict(command="project_file",sequence_id="different",result="FAILED"))
                report(stream,dict(command="project_file",sequence_id=job["sequence_id"],result="SUCCESS"))
            else:
                assert request["pushing"]["command"]=="pushall"
                report(stream,dict(command="push_status",gcode_state="IDLE",print_error=0,mc_percent=100))
                trays=[dict(id=str(n),tray_type="PLA",tray_color=color+"FF",tray_info_idx="TEST")
                       for n,color in enumerate(("010203","112233","334455"))]
                report(stream,dict(command="push_status",ams=dict(tray_exist_bits="3",ams=[dict(id="0",tray=trays)])))
    return jobs


def ftps(sock, tls):
    with accept(sock,tls) as session, session.makefile("rb") as reader, listener() as passive:
        def reply(line):
            session.sendall((line+"\r\n").encode("ascii"))

        reply("220 Test")
        for expected, response in (("USER bblp","331 Password"),("PASS LOCALTEST","230 Logged in"),
                                   ("PBSZ 0","200 OK"), ("PROT P","200 OK"),("TYPE I","200 OK")):
            assert reader.readline().decode().strip()==expected
            reply(response)
        assert reader.readline()==b"PASV\r\n"
        high,low=divmod(passive.getsockname()[1],256)
        reply(f"227 Entering Passive Mode (127,0,0,1,{high},{low})")
        verb,filename=reader.readline().decode().strip().split(" ",1)
        assert verb=="STOR" and filename.endswith(".gcode.3mf")
        reply("150 Starting")
        payload=bytearray()
        with accept(passive,tls) as data:
            while chunk:=data.recv(65536):
                payload.extend(chunk)
            data.unwrap().close()
        reply("226 Complete")
        assert reader.readline().decode().strip()=="SIZE "+filename
        reply("213 "+str(len(payload)))
        assert reader.readline()==b"QUIT\r\n"
        reply("221 Bye")
        return filename,payload


def test_private_upload_and_one_shot_project(peer,monkeypatch):
    tls,printer=peer
    content=bytes(range(256))*1025
    plate=dict(model=printer["model"],md5=hashlib.md5(content).hexdigest(),
               materials=[dict(material="PLA",color=c,code="TEST") for c in ("#010203","#112233")])
    with listener() as status, listener() as upload, ThreadPoolExecutor(max_workers=2) as pool:
        redirect(monkeypatch,{8883:status,990:upload})
        mqtt_server=pool.submit(mqtt,status,tls)
        ftp_server=pool.submit(ftps,upload,tls)
        result=lan.send(printer,io.BytesIO(content),plate,[[0,0],[0,1]])
        filename,received=ftp_server.result(timeout=10)
        jobs=mqtt_server.result(timeout=10)
    assert result=={"accepted":True} and content==received
    assert len(jobs)==1
    assert jobs[0]["url"]=="ftp:///"+filename
    assert jobs[0]["ams_mapping"]==[0,1]
    assert jobs[0]["md5"]==plate["md5"]


def test_certificate_change_refused_before_login(peer,monkeypatch):
    tls,printer=peer
    # Do not let the server send TLS 1.3 tickets after the client has
    # already rejected its certificate. On Windows this otherwise races
    # the server handshake and aborts it before recv() can observe EOF.
    if ssl.HAS_TLSv1_3:
        tls.num_tickets = 0
    printer["pins"]["8883"]="0"*64
    with listener() as status, ThreadPoolExecutor(max_workers=1) as pool:
        redirect(monkeypatch,{8883:status})
        def observe():
            with accept(status,tls) as session:
                return session.recv(1)
        server=pool.submit(observe)
        with pytest.raises(ValueError,match="certifikat"):
            lan.exchange(printer)
        assert server.result(timeout=8)==b""


@pytest.mark.parametrize("qop", [False, True])
@pytest.mark.parametrize("midstream", [False, True])
def test_camera_pinned_h264_to_jpeg(peer, monkeypatch, midstream, qop):
    from fractions import Fraction
    import re
    import av
    import bambu_camera as camera
    from PIL import Image

    tls, printer = peer
    printer["pins"]["322"] = printer["pins"]["8883"]

    def rtsps(listener):
        encoder = av.CodecContext.create("libx264", "w")
        encoder.width, encoder.height = 96, 64
        encoder.time_base = Fraction(1, 25)
        encoder.pix_fmt = "yuv420p"
        encoder.options = {"preset": "ultrafast", "tune": "zerolatency"}
        encoder.thread_count = 1
        data = bytearray()
        for i in range(6):
            frame = av.VideoFrame.from_image(Image.new("RGB", (96, 64), "#d04020"))
            frame.pts = i
            for packet in encoder.encode(frame):
                data.extend(bytes(packet))
        with accept(listener, tls) as stream, stream.makefile("rb") as reader:
            for seq, method in enumerate(["DESCRIBE", "DESCRIBE", "SETUP", "PLAY"], 1):
                line = reader.readline().decode().strip()
                assert line.startswith(method+" rtsps://192.168.10.249:322/streaming/live/1")
                headers = []
                while header := reader.readline().strip():
                    headers.append(header)
                assert not any(b"LOCALTEST" in h for h in headers)
                if seq > 1:
                    auth = next(h for h in headers if h.startswith(b"Authorization: Digest "))
                    if qop:
                        assert b"qop=auth" in auth and b"algorithm=MD5" in auth
                    else:
                        # The H2D challenge has just realm and nonce. Strict RTSP
                        # parsers reject an extra unquoted algorithm=MD5 field.
                        uri = line.split()[1]
                        def md5(value):
                            return hashlib.md5(value.encode()).hexdigest()
                        response = md5(md5("bblp:local:LOCALTEST") + ":xyz:" + md5(method + ":" + uri))
                        assert auth == (f'Authorization: Digest username="bblp", realm="local", '
                                        f'nonce="xyz", uri="{uri}", response="{response}"').encode()
                status, extra, body = "200 OK", "", b""
                if seq == 1:
                    status = "401 Unauthorized"
                    extra = 'WWW-Authenticate: Digest realm="local", nonce="xyz"'
                    extra += (', algorithm=MD5, qop="auth"' if qop else '') + "\r\n"
                if seq == 2:
                    body = (b"v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
                            b"a=control:rtsps://other.invalid:322/not-followed/trackID=0\r\n")
                    if not qop:
                        body = body.replace(b"v=0\r\n", "v=0\r\ns=Værksted\r\n".encode())
                if seq == 3:
                    assert line.endswith("/trackID=0 RTSP/1.0")
                    assert b"Transport: RTP/AVP/TCP;unicast;interleaved=0-1" in headers
                    extra = "Session: abc;timeout=60\r\n"
                if seq == 4:
                    assert b"Session: abc" in headers
                    if midstream:
                        # Some servers start interleaved RTCP before the PLAY reply.
                        stream.sendall(b"$\x01\x00\x04\x80\xc8\x00\x00")
                stream.sendall((f"RTSP/1.0 {status}\r\nCSeq: {seq}\r\n{extra}Content-Length: "
                                f"{len(body)}\r\n\r\n").encode()+body)
            interleaved = bytearray()
            units = re.split(b"\0\0\0?\x01", data)[1:]
            if midstream:
                units.insert(0, next(unit for unit in units if unit[0] & 31 == 1))
            for i, nal in enumerate(units):
                packet = struct.pack("!BBHII", 128, 96, i, 3600*i, 1) + nal
                interleaved.extend(b"$\0"+struct.pack("!H", len(packet))+packet)
            stream.sendall(interleaved)

    with listener() as local, ThreadPoolExecutor(max_workers=1) as pool:
        redirect(monkeypatch, {322: local})
        server = pool.submit(rtsps, local)
        frames = camera.frames(printer)
        image = Image.open(io.BytesIO(next(frames)))
        frames.close()
        server.result(timeout=8)
        assert image.size == (96, 64) and image.format == "JPEG"
        assert image.getpixel((20, 20))[0] > 170


def test_camera_fragments_and_aggregation():
    from bambu_camera import START, CameraError, nal_units
    assert b"".join(nal_units(b"\x7c\x85abc", False)) == START + b"\x65abc"
    assert b"".join(nal_units(b"\x7c\x45def", False)) == b"def"
    assert b"".join(nal_units(b"\x62\x01\x93a", True)) == START + b"\x26\x01a"
    assert list(nal_units(b"\x18\x00\x02ab\x00\x01c", False)) == [START+b"ab", START+b"c"]
    with pytest.raises(CameraError):
        list(nal_units(b"\x18\x00\x04ab", False))


@pytest.mark.parametrize("kind", ["status", "rejection", "uncertain", "light"])
def test_match_one_publication_including_ack_loss(peer, monkeypatch, kind):
    tls, printer = peer
    with listener() as local, ThreadPoolExecutor(max_workers=1) as pool:
        redirect(monkeypatch, {8883: local})

        def respond():
            with accept(local, tls) as s, s.makefile("rb") as reader:
                packet(reader)
                s.sendall(b"\x20\x02\x00\x00")
                packet(reader)
                s.sendall(b"\x90\x03\x00\x01\x00")
                _, body = packet(reader)
                channel = "system" if kind == "light" else "print"
                cmd = json.loads(body[len(string("device/VIRTUAL01/request"))+2:])[channel]
                if kind == "status":
                    assert cmd["command"] == "extrusion_cali_get" and cmd["filament_id"] == ""
                    report(s, {**cmd, "result": "success", "filaments": []})
                elif kind == "light":
                    assert cmd["command"] == "ledctrl" and cmd["led_mode"] == "on"
                    reply = dict(command="ledctrl", sequence_id=cmd["sequence_id"], result="OK")
                    lan._send(s, 0x30, string("device/VIRTUAL01/report")+json.dumps({"system": reply}).encode())
                else:
                    assert cmd["command"] == "stop"
                    if kind == "rejection":
                        report(s, {**cmd, "result": "fail"})
                    else:
                        report(s, {**cmd, "result": "success", "sequence_id": "wrong"})

        server = pool.submit(respond)
        if kind == "status":
            assert lan.history(printer, {}) == []
        elif kind == "light":
            assert lan.control(printer, "light-on", dict(lights={"chamber_light": "off"}), False)["accepted"]
        else:
            with pytest.raises(lan.Uncertain if kind == "uncertain" else lan.Refused):
                lan.control(printer, "stop", dict(state="RUNNING", job="1"), True)
        server.result(timeout=8)


def test_camera_sdp_unpadded_parameter_sets(monkeypatch):
    from bambu_camera import START, Session
    session = Session(None, dict(host="192.168.10.249", code="LOCALTEST"), 0)
    body = (b"v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
            b"a=fmtp:96 packetization-mode=1;sprop-parameter-sets=ZwE,aAI\r\n"
            b"a=control:track1\r\n")
    monkeypatch.setattr(session, "request", lambda *args: ({}, body))
    assert session.describe()[3] == START + b"g\x01" + START + b"h\x02"


def test_camera_diagnostics_hide_private_values(peer, monkeypatch):
    import bambu_camera as camera
    from contextlib import nullcontext

    _, printer = peer
    printer["pins"]["322"] = printer["pins"]["8883"]
    monkeypatch.setattr(lan, "connect", lambda *args: (nullcontext(), None))

    def fail(session):
        session.stage = "SDP"
        raise ValueError(printer["code"])

    monkeypatch.setattr(camera.Session, "describe", fail)
    with pytest.raises(camera.CameraError) as caught:
        next(camera.frames(printer))
    assert caught.value.issue == "Kamerafejl ved SDP (ValueError)."
