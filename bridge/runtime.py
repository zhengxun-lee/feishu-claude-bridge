"""Bounded, serialized Feishu worker. One process owns the local hook socket."""

import fcntl
import json
import logging
import queue
import re
import socket
import threading
import time
from contextlib import contextmanager
from functools import partial

from .service import Bridge

LOG = logging.getLogger(__name__)


@contextmanager
def listener(root):
    path = root / "notify.sock"
    with (
        (root / "serve.lock").open("a") as lock,
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock,
    ):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("本机已有桥接服务运行") from exc
        path.unlink(missing_ok=True)
        sock.bind(str(path))
        sock.setblocking(False)
        try:
            yield sock
        finally:
            path.unlink(missing_ok=True)


def _respond(sock, peer, reply):
    sock.sendto(json.dumps(reply).encode(), peer)


def drain(sock, bridge):
    changed = False
    for _ in range(32):
        try:
            payload, peer = sock.recvfrom(212992)
        except BlockingIOError:
            break
        try:
            event = json.loads(payload)
            if event.get("event") == "PermissionRequest":
                if isinstance(peer, bytes) and re.fullmatch(
                    rb"\0fc-[0-9a-f]{32}", peer
                ):
                    bridge.offer(event, partial(_respond, sock, peer))
                    changed = True
                continue
            bridge.notice(event)
            # Coalesce bursts of tool requests into the next scheduled CLI poll.
            changed |= event.get("event") != "PreToolUse"
        except (ValueError, TypeError, AttributeError):
            LOG.warning("Ignored malformed local notification")
    return changed


class Worker:
    def __init__(self, local, transport):
        self.local = local
        self.transport = transport
        self.inbox = queue.Queue(maxsize=64)
        self.stop = threading.Event()
        self.ready = threading.Event()

    def submit(self, event):
        try:
            self.inbox.put_nowait((time.monotonic(), event))
        except queue.Full:
            return False
        return True

    def run(self, sock):
        bridge = Bridge(self.local, self.transport)
        self.ready.set()
        poll = 0
        try:
            while not self.stop.is_set():
                try:
                    queued, event = self.inbox.get(timeout=0.2)
                except queue.Empty:
                    event = None
                try:
                    if event and time.monotonic() - queued < 15:
                        bridge.handle(event)
                    now = time.monotonic()
                    if drain(sock, bridge) or now >= poll:
                        poll = now + 2
                        bridge.tick()
                except Exception as exc:  # noqa: BLE001 - isolate individual SDK operations
                    # The SDK can include content in error messages.
                    LOG.warning("Bridge operation failed (%s)", type(exc).__name__)
        finally:
            bridge.close()


def serve(local, secret):
    import lark_oapi as lark

    from .feishu import Transport, dispatcher

    client = (
        lark.Client.builder()
        .app_id(local.app)
        .app_secret(secret)
        .timeout(6)
        .log_level(lark.LogLevel.WARNING)
        .build()
    )
    worker = Worker(local, Transport(client))
    handler = dispatcher(local.app, local.owner, worker.submit)
    with listener(local.root) as sock:
        thread = threading.Thread(target=worker.run, args=(sock,), daemon=True)
        thread.start()
        if not worker.ready.wait(5):
            raise RuntimeError("工作线程启动失败")
        try:
            lark.ws.Client(
                local.app,
                secret,
                event_handler=handler,
                log_level=lark.LogLevel.WARNING,
            ).start()
        finally:
            worker.stop.set()
            thread.join(8)
