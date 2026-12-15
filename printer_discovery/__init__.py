"""Bounded Bambu SSDP discovery, optionally via a local Unix socket."""
from contextlib import ExitStack, suppress
import ipaddress
import json
import os
import re
import select
import socket
import time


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


def search_lan():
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


SOCKET_PATH = "/run/fjord3d-discovery/ipc/search.sock"


def discover():
    path = os.environ.get("FJORD3D_DISCOVERY_SOCKET")
    if not path:
        return search_lan()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(12)
            client.connect(path)
            with client.makefile("rb") as stream:
                reply = json.loads(stream.read(8193))
        if not isinstance(reply, list) or len(reply) > 32:
            raise ValueError
        printers = []
        for item in reply:
            if not re.fullmatch("[A-Z0-9]{8,32}", item["serial"]):
                raise ValueError
            printers.append(dict(host=address(item["host"]), serial=item["serial"]))
        return printers
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ValueError("Kontrollér, at Docker-tjenesten printer-discovery kører.") from exc
