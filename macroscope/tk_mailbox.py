"""Wake Tk through a local socket. Input threads never call Tcl or wait for drawing."""

import socket
import sys
import tkinter as tk
from collections import deque
from collections.abc import Callable
from threading import Lock


class TkMailbox:
    def __init__(self, root: tk.Tk) -> None:
        self._root = root
        self._lock = Lock()
        self._actions: deque[Callable[[], None]] = deque()
        self._signalled = False
        self._closed = False
        self._reader = None
        self._accept_command = root.register(self._accept)
        self._read_command = root.register(self._read_ready)
        self._server = root.tk.call("socket", "-server", self._accept_command, "-myaddr", "127.0.0.1", 0)
        port = int(root.tk.splitlist(root.tk.call("fconfigure", self._server, "-sockname"))[-1])
        self._writer = socket.socket()
        try:
            self._writer.connect(("127.0.0.1", port))
            self._client_port = self._writer.getsockname()[1]
            self._writer.setblocking(False)
        except BaseException:
            self.close()
            raise

    def _accept(self, channel: str, host: str, port: str) -> None:
        if host != "127.0.0.1" or int(port) != self._client_port:
            self._root.tk.call("close", channel)
            return
        self._reader = channel
        # No listener remains once our own writer is connected.
        self._root.tk.call("close", self._server)
        self._server = None
        self._root.tk.call("fconfigure", channel, "-blocking", 0, "-translation", "binary")
        self._root.tk.call("fileevent", channel, "readable", self._read_command)

    def post(self, action: Callable[[], None]) -> None:
        with self._lock:
            if self._closed:
                return
            self._actions.append(action)
            if not self._signalled:
                self._writer.send(b"\0")
                self._signalled = True

    def _read_ready(self) -> None:
        # Wake bytes carry no data or commands. Only the in-process queue does.
        self._root.tk.call("read", self._reader)
        with self._lock:
            actions, self._actions = self._actions, deque()
            self._signalled = False
        for action in actions:
            try:
                action()
            except Exception:
                self._root.report_callback_exception(*sys.exc_info())

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._writer.close()
            self._actions.clear()
        for channel in (self._reader, self._server):
            if channel is not None:
                self._root.tk.call("close", channel)
        self._root.deletecommand(self._accept_command)
        self._root.deletecommand(self._read_command)
