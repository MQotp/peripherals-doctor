"""Only one copy of the app per user: a second launch hands its request to the first one and exits.

Uses a local socket (a named pipe on Windows, a Unix socket elsewhere) that only the
current user can open."""
from __future__ import annotations

import getpass
import json
import re

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def server_name(tag: str = "") -> str:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no user name is not a reason to fail
        user = "user"
    user = re.sub(r"[^A-Za-z0-9_.-]", "_", user)[:40]
    return f"PeripheralsDoctor-{user}{('-' + tag) if tag else ''}"


class SingleInstance(QObject):
    """``acquire()`` returns True in the first copy. In later copies it forwards ``message``
    to the first copy and returns False; the first copy emits ``message_received``."""

    message_received = Signal(dict)

    def __init__(self, tag: str = "") -> None:
        super().__init__()
        self.name = server_name(tag)
        self.server: QLocalServer | None = None

    def acquire(self, message: dict | None = None) -> bool:
        sock = QLocalSocket()
        sock.connectToServer(self.name)
        if sock.waitForConnected(800):
            sock.write((json.dumps(message or {"action": "show"}) + "\n").encode("utf-8"))
            sock.flush()
            sock.waitForBytesWritten(1000)
            # Wait for the running copy to say it got the message: on Windows, closing a pipe
            # straight after writing can lose what was written.
            sock.waitForReadyRead(2000)
            sock.disconnectFromServer()
            return False
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.name):
            # A stale Unix socket file left by a crash: nobody answered, so it is safe to remove.
            QLocalServer.removeServer(self.name)
            if not server.listen(self.name):
                return True  # cannot guard; run anyway rather than refuse to start
        server.newConnection.connect(self._on_connection)
        self.server = server
        return True

    def _on_connection(self) -> None:
        while self.server is not None and self.server.hasPendingConnections():
            conn = self.server.nextPendingConnection()
            conn.readyRead.connect(lambda c=conn: self._read(c))
            conn.disconnected.connect(lambda c=conn: self._closed(c))
            if conn.bytesAvailable():
                self._read(conn)

    def _closed(self, conn: QLocalSocket) -> None:
        self._read(conn)
        try:
            conn.deleteLater()
        except RuntimeError:
            pass

    def _read(self, conn: QLocalSocket) -> None:
        try:
            self._read_lines(conn)
        except RuntimeError:  # the socket was already deleted (e.g. the app is quitting)
            pass

    def _read_lines(self, conn: QLocalSocket) -> None:
        while conn.canReadLine():
            line = bytes(conn.readLine()).decode("utf-8", "replace").strip()
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                if conn.state() == QLocalSocket.LocalSocketState.ConnectedState:
                    conn.write(b"ok\n")
                    conn.flush()
                self.message_received.emit(msg)

    def release(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None
