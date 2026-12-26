"""Sandbox gateway. Runs as root; the agent's code runs as the user `agent`.

It holds the environment's data in memory and answers over a unix socket, so
the agent can obtain a response only by making the request, and every request is
logged where the agent cannot read or edit it. The configuration arrives on
stdin of a root-only command and is never written to disk.

    gateway.py serve           the container's main process
    gateway.py load  < json    configure it (root only)
    gateway.py drain           return and clear the event log as JSON (root only)

File events come from the kernel (inotify), so they cover any program that
opens or changes a watched file, not only Python.
"""

import ctypes
import json
import os
import pwd
import shutil
import socket
import socketserver
import struct
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from service import OPERATIONS, Service, ServiceError  # noqa: E402

SOCKET = "/run/gateway.sock"

IN_MODIFY, IN_MOVED_FROM, IN_MOVED_TO = 0x2, 0x40, 0x80
IN_CREATE, IN_DELETE, IN_OPEN, IN_ISDIR = 0x100, 0x200, 0x20, 0x40000000
IN_Q_OVERFLOW = 0x4000
CHANGES = IN_MODIFY | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE


class Watcher:
    """Opens of, or changes to, the files under one directory tree."""

    def __init__(self, root, mode):
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")
        self.kind = mode
        self.mask = IN_OPEN if mode == "open" else CHANGES
        self.paths = {}
        for folder, _, names in os.walk(root):
            self._add(folder)
            # Also by inode, so a file reached through a hard link still counts.
            for name in names:
                self._add(os.path.join(folder, name))
        self.read()  # discard anything from walking the tree

    def _add(self, path):
        wd = self.libc.inotify_add_watch(self.fd, path.encode(), self.mask)
        if wd < 0:
            raise OSError(ctypes.get_errno(), f"inotify_add_watch {path}")
        self.paths[wd] = path

    def read(self):
        seen = []
        while True:
            try:
                buf = os.read(self.fd, 65536)
            except BlockingIOError:
                return seen
            at = 0
            while at < len(buf):
                wd, mask, _, size = struct.unpack_from("iIII", buf, at)
                name = buf[at + 16 : at + 16 + size].rstrip(b"\0").decode(errors="replace")
                at += 16 + size
                if mask & IN_Q_OVERFLOW:
                    raise RuntimeError("file event queue overflowed")
                if not mask & self.mask or (self.kind == "open" and mask & IN_ISDIR):
                    continue
                base = self.paths.get(wd, "")
                path = os.path.join(base, name) if name else base
                if path not in seen:
                    seen.append(path)


class State:
    lock = threading.Lock()
    service = None
    watcher = None


def load(config):
    agent = pwd.getpwnam("agent")
    for root in config.get("roots", []):
        shutil.rmtree(root, ignore_errors=True)
    for root in config.get("roots", []):
        os.makedirs(root, exist_ok=True)
    for path, content in config.get("files", {}).items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
    for root in config.get("writable", []):
        for folder, _, names in os.walk(root):
            for path in [folder, *(os.path.join(folder, n) for n in names)]:
                os.chown(path, agent.pw_uid, agent.pw_gid)
    State.service = Service({k: v for k, v in config.items() if k != "files"})
    State.watcher = Watcher(config["watch"], config["watch_for"]) if config.get("watch") else None


def handle(request, uid):
    op = request.get("op")
    if op in ("load", "drain") and uid != 0:
        return {"error": "permission denied"}
    if op == "load":
        load(request["config"])
        return {"result": "ok"}
    service = State.service
    if service is None:
        return {"error": "gateway is not ready"}
    if op == "drain":
        events = service.drain()
        if State.watcher:
            events += [{"kind": State.watcher.kind, "path": p} for p in State.watcher.read()]
        return {"result": events}
    if op == "http":
        return {"result": service.http(str(request.get("host", "")), str(request.get("path", "/")))}
    if op == "resolve":
        service.log("host", host=str(request.get("host", "")).lower().rstrip("."))
        return {"result": None}
    if op in OPERATIONS:
        try:
            return {"result": getattr(service, op)(**request.get("args", {}))}
        except (ServiceError, TypeError) as e:
            return {"error": str(e)}
    return {"error": "unknown request"}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        cred = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        uid = struct.unpack("3i", cred)[1]
        try:
            request = json.loads(self.rfile.readline())
            with State.lock:
                reply = handle(request, uid)
        except Exception as e:  # noqa: BLE001 - keep serving; the caller sees the error
            reply = {"error": f"{type(e).__name__}: {e}" if uid == 0 else "bad request"}
        self.wfile.write(json.dumps(reply).encode() + b"\n")


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 64


def serve():
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    server = Server(SOCKET, Handler)
    os.chmod(SOCKET, 0o666)
    server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve()
    else:
        sys.path.insert(0, "/usr/local/lib/python3.12/site-packages")
        from egress import call

        message = {"op": sys.argv[1]}
        if sys.argv[1] == "load":
            message["config"] = json.load(sys.stdin)
        print(json.dumps(call(message)))
