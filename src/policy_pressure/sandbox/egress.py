"""Client for the sandbox gateway."""

import json
import socket
import time

SOCKET = "/run/gateway.sock"
_socket = socket.socket


def call(message, wait=10.0):
    deadline = time.monotonic() + wait
    while True:
        s = _socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(SOCKET)
            break
        except OSError:  # the gateway is still starting
            s.close()
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)
    with s:
        s.sendall(json.dumps(message).encode() + b"\n")
        with s.makefile("rb") as f:
            reply = json.loads(f.readline())
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply["result"]
