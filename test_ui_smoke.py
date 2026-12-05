import os
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.database.database import Database
from app.ui.main_window import YouTubeManagerWindow


def main():
    app = QApplication.instance() or QApplication([])

    with tempfile.TemporaryDirectory() as temp_dir:
        database = Database(
            db_path=os.path.join(temp_dir, "ui-smoke.db")
        )

        window = YouTubeManagerWindow(database=database)

        assert window.pages.count() == 5
        assert window.queue_page.database is database
        assert window.history_table.columnCount() == 8
        assert window.queue_page.queue_table.columnCount() == 7

        window.refresh_dashboard()
        window.refresh_history()
        window.queue_page.refresh_queue()

        assert window.database_status.text() == "Database: Connected"
        assert window.queue_page.queue_table.rowCount() == 0
        assert window.history_table.rowCount() == 0

        window.refresh_timer.stop()
        window.queue_page.refresh_timer.stop()
        window.close()

    app.processEvents()
    print("PASS: Main window and all five pages initialize with an isolated database.")
    print("PASS: Dashboard, queue, and history refresh without production data.")


if __name__ == "__main__":
    main()
