"""Windows desktop application entry point and packaged smoke test."""

import os
import sys

from PySide6.QtWidgets import QApplication

from app.ui.main_window import YouTubeManagerWindow, main


def smoke_test():
    app = QApplication([])
    window = YouTubeManagerWindow()

    assert window.pages.count() == 5
    assert window.queue_page.database is window.database
    assert window.queue_page.queue_table.columnCount() == 7

    window.refresh_timer.stop()
    window.queue_page.refresh_timer.stop()
    window.close()
    app.processEvents()
    return 0


if __name__ == "__main__":
    if "--smoke-test" in sys.argv:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        sys.exit(smoke_test())

    main()
