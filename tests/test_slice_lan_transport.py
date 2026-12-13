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
    assert jobs[0]["url"]=="file:///sdcard/"+filename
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
