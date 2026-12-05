"""Single-instance guard for the desktop application."""

from PySide6.QtNetwork import QLocalServer, QLocalSocket


def acquire_single_instance(server_name, timeout_ms=300):
    """Return (server, True) for the primary process, or (None, False)."""
    client = QLocalSocket()
    client.connectToServer(server_name)

    if client.waitForConnected(timeout_ms):
        client.write(b"ACTIVATE")
        client.waitForBytesWritten(timeout_ms)
        client.disconnectFromServer()
        return None, False

    client.abort()
    server = QLocalServer()

    # Remove a stale local-server endpoint left by an unclean shutdown.
    QLocalServer.removeServer(server_name)

    if not server.listen(server_name):
        raise RuntimeError(
            "Could not establish the single-instance lock: "
            f"{server.errorString()}"
        )

    return server, True


def connect_activation_handler(server, callback):
    """Invoke callback whenever another process requests window activation."""

    def handle_new_connections():
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            if client is None:
                continue
            client.disconnected.connect(client.deleteLater)
            callback()

    server.newConnection.connect(handle_new_connections)
