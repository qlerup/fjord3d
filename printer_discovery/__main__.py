"""A connection triggers one search. No addresses or commands are accepted."""
from contextlib import suppress
import json
import os
import socket

from . import SOCKET_PATH, search_lan


def serve():
    os.umask(0o077)
    with suppress(FileNotFoundError):
        os.unlink(SOCKET_PATH)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(SOCKET_PATH)
        server.listen(1)
        while True:
            client, _ = server.accept()
            with client:
                try:
                    printers = search_lan()
                except OSError:
                    printers = None
                with suppress(OSError):
                    client.settimeout(1)
                    client.sendall(json.dumps(printers).encode("ascii"))


if __name__ == "__main__":
    serve()
