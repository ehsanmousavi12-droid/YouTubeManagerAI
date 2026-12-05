"""Regression tests for the desktop single-instance guard."""

import uuid

from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalServer

from app.core.single_instance import acquire_single_instance


def main():
    app = QCoreApplication.instance() or QCoreApplication([])
    server_name = f"youtube-manager-ai-test-{uuid.uuid4().hex}"

    primary_server, is_primary = acquire_single_instance(server_name)
    assert is_primary
    assert primary_server is not None

    second_server, second_is_primary = acquire_single_instance(server_name)
    assert not second_is_primary
    assert second_server is None

    # Process the incoming local connection before releasing the server.
    app.processEvents()
    primary_server.close()
    QLocalServer.removeServer(server_name)
    print("Single-instance guard tests passed.")


if __name__ == "__main__":
    main()
