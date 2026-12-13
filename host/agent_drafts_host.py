#!/usr/bin/env python3
"""Native messaging host for the Agent Drafts Bridge extension.

Thunderbird starts this process when the extension connects. The host opens a
Unix socket (owner-only) and relays one JSON request per connection from the
command-line helper to the extension, then the extension's answer back.

Socket: $AGENT_DRAFTS_SOCKET, otherwise
        ~/Library/Application Support/agent-drafts-bridge/bridge.sock
Exits when Thunderbird closes the native port (stdin EOF).
Python 3.9+ standard library only.
"""

import itertools
import json
import os
import socket
import stat
import struct
import sys
import threading

DEFAULT_SOCKET = os.path.expanduser("~/Library/Application Support/agent-drafts-bridge/bridge.sock")
SOCKET_PATH = os.environ.get("AGENT_DRAFTS_SOCKET") or DEFAULT_SOCKET
PART = 400_000  # characters per part; Thunderbird reads at most 1 MiB per message
WAIT = 300  # seconds to wait for the extension

out_lock = threading.Lock()
pending = {}
pending_lock = threading.Lock()
ids = itertools.count(1)
state = {"extension": None}


def log(text):
    # stderr goes to Thunderbird's error console; never log message content.
    sys.stderr.write(f"agent-drafts-host: {text}\n")
    sys.stderr.flush()


def write_native(text):
    data = text.encode("ascii")
    with out_lock:
        sys.stdout.buffer.write(struct.pack("<I", len(data)))
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def send_request(rid, cmd, args):
    text = json.dumps({"type": "req", "id": rid, "cmd": cmd, "args": args}, ensure_ascii=True)
    if len(text) <= PART:
        write_native(text)
        return
    chunks = [text[i : i + PART] for i in range(0, len(text), PART)]
    for n, chunk in enumerate(chunks):
        write_native(
            json.dumps(
                {"type": "part", "id": rid, "seq": n, "last": n == len(chunks) - 1, "data": chunk},
                ensure_ascii=True,
            )
        )


def read_native():
    stdin = sys.stdin.buffer
    while True:
        head = stdin.read(4)
        if len(head) < 4:
            return
        size = struct.unpack("<I", head)[0]
        body = stdin.read(size)
        if len(body) < size:
            return
        message = json.loads(body)
        if message.get("type") == "hello":
            state["extension"] = message.get("version")
            continue
        if message.get("type") == "res":
            with pending_lock:
                slot = pending.get(message.get("id"))
            if slot:
                slot["answer"] = message
                slot["event"].set()


def serve_client(conn):
    with conn:
        stream = conn.makefile("rwb")
        line = stream.readline()
        try:
            request = json.loads(line)
            cmd, args = request["cmd"], request.get("args") or {}
        except (ValueError, KeyError, TypeError):
            stream.write(b'{"ok": false, "error": "BAD_REQUEST"}\n')
            stream.flush()
            return
        rid = next(ids)
        slot = {"event": threading.Event(), "answer": None}
        with pending_lock:
            pending[rid] = slot
        try:
            send_request(rid, cmd, args)
            if not slot["event"].wait(int(request.get("timeout") or WAIT)):
                answer = {"ok": False, "error": "TIMEOUT: Thunderbird did not answer"}
            else:
                answer = {k: v for k, v in slot["answer"].items() if k in ("ok", "result", "error")}
        finally:
            with pending_lock:
                pending.pop(rid, None)
        stream.write(json.dumps(answer, ensure_ascii=False).encode("utf-8") + b"\n")
        stream.flush()


def open_socket():
    folder = os.path.dirname(SOCKET_PATH)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    # A custom socket path must never change an existing directory's permissions.
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Use a private socket directory with mode 0700")
    if os.path.lexists(SOCKET_PATH):
        if not stat.S_ISSOCK(os.lstat(SOCKET_PATH).st_mode):
            raise FileExistsError("Refusing to replace a non-socket")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(SOCKET_PATH)
            except ConnectionRefusedError:
                os.unlink(SOCKET_PATH)
            else:
                raise OSError("Another bridge is running")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        server.bind(SOCKET_PATH)
    finally:
        os.umask(old)
    os.chmod(SOCKET_PATH, 0o600)
    server.listen(8)
    return server, os.stat(SOCKET_PATH).st_ino


def main():
    server, inode = open_socket()
    log(f"listening on {SOCKET_PATH}")

    def accept_loop():
        while True:
            conn, _ = server.accept()
            threading.Thread(target=serve_client, args=(conn,), daemon=True).start()

    threading.Thread(target=accept_loop, daemon=True).start()
    try:
        read_native()
    finally:
        try:
            if os.stat(SOCKET_PATH).st_ino == inode:
                os.unlink(SOCKET_PATH)
        except OSError:
            pass
        log("Thunderbird closed the port, exiting")
        os._exit(0)


if __name__ == "__main__":
    main()
