import os
import tempfile
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from app.database.database import Database
from app.core.youtube_uploader import open_google_authorization_browser
from app.ui.main_window import (
    GoogleAuthorizationDialog,
    YouTubeConnectionWorker,
    YouTubeManagerWindow,
)


def main():
    app = QApplication.instance() or QApplication([])

    with patch(
        "app.core.youtube_uploader.find_chrome_executable",
        return_value=r"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    ), patch("app.core.youtube_uploader.subprocess.Popen") as chrome_launch:
        authorization_url = "https://accounts.google.com/o/oauth2/auth?client_id=test"
        open_google_authorization_browser(authorization_url)
        command = chrome_launch.call_args.args[0]
        assert command[1] == "--new-window"
        assert command[2] == "--window-size=760,850"
        assert command[3] == authorization_url
        assert "--app" not in command
        assert not any(arg.startswith("--user-data-dir") for arg in command)
        assert chrome_launch.call_args.kwargs["close_fds"] is True

    with tempfile.TemporaryDirectory() as temp_dir:
        database = Database(
            db_path=os.path.join(temp_dir, "ui-smoke.db")
        )

        window = YouTubeManagerWindow(database=database)

        auth_worker = YouTubeConnectionWorker()
        auth_dialog = GoogleAuthorizationDialog(auth_worker, window)
        assert auth_dialog.size().width() == 460
        assert auth_dialog.size().height() == 270
        assert auth_dialog.status_label.text() == (
            "Waiting for Google sign-in"
        )
        assert "compact Google Chrome window" in auth_dialog.message_label.text()
        assert auth_dialog.progress_bar.minimum() == 0
        assert auth_dialog.progress_bar.maximum() == 0
        assert auth_dialog.cancel_button.text() == "Cancel"
        auth_dialog.show()
        auth_dialog.close()
        assert auth_worker.cancel_event.is_set()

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
        assert window.backup_button.text() == "Create Database Backup"
        assert window.queue_page.retry_button.text() == "Retry Selected"

        linked = database.create_queue_job_with_history(
            video_file="sample.mp4",
            title="Queue progress display test",
            description="Description copied from history",
            category_id="27",
            privacy="private",
            tags=["alpha", "beta"]
        )
        database.update_upload(
            linked["upload_id"],
            status="uploading",
            progress=42.5
        )
        window.queue_page.refresh_queue()
        assert window.queue_page.queue_table.rowCount() == 1
        assert (
            window.queue_page.queue_table.item(0, 3).text()
            == "42.5%"
        )

        window.refresh_history()
        history_row = next(
            row
            for row in range(window.history_table.rowCount())
            if window.history_table.item(row, 0).text()
            == str(linked["upload_id"])
        )
        window.history_table.selectRow(history_row)
        with patch("app.ui.main_window.QMessageBox.information"):
            window.copy_history_button.click()

        copied_details = app.clipboard().text()
        assert "Description copied from history" in copied_details
        assert "Category ID: 27" in copied_details
        assert "Tags: alpha, beta" in copied_details
        assert "Privacy: private" in copied_details

        window.queue_page.refresh_button.click()
        app.processEvents()
        assert window.queue_page.refresh_button.text().endswith(
            "Refreshing..."
        )
        assert not window.queue_page.refresh_button.isEnabled()
        assert window.queue_page.refresh_animation_finish_timer.isActive()
        assert (
            window.queue_page.refresh_animation_finish_timer.interval()
            == 2000
        )

        with patch("app.ui.main_window.QMessageBox.information"):
            window.backup_button.click()

        backup_directory = os.path.join(temp_dir, "backups")
        backups = os.listdir(backup_directory)
        assert len(backups) == 1
        assert backups[0].endswith(".sqlite3")
        assert window.restore_button.text() == "Restore Database Backup"

        restore_source = os.path.join(temp_dir, "restore-source.db")
        source_database = Database(db_path=restore_source)
        source_database.create_queue_job(
            video_file="restored.mp4",
            title="Restored UI smoke test record"
        )

        with patch(
            "app.ui.main_window.QFileDialog.getOpenFileName",
            return_value=(restore_source, "SQLite Database (*.db)")
        ), patch(
            "app.ui.main_window.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes
        ), patch(
            "app.ui.main_window.QMessageBox.information"
        ):
            window.restore_button.click()

        restored_jobs = database.get_all_queue_jobs()
        assert len(restored_jobs) == 1
        assert restored_jobs[0]["title"] == "Restored UI smoke test record"
        assert os.path.isfile(restore_source)
        assert len(os.listdir(backup_directory)) == 2

        window.refresh_timer.stop()
        window.queue_page.refresh_timer.stop()
        window.queue_page.refresh_animation_timer.stop()
        window.queue_page.refresh_animation_finish_timer.stop()
        window.close()

    app.processEvents()
    print("PASS: Main window and all five pages initialize with an isolated database.")
    print("PASS: Dashboard, queue, and history refresh without production data.")
    print("PASS: Settings can create a verified backup of the isolated test database.")
    print("PASS: Database restore requires confirmation and creates a safety backup.")
    print("PASS: Queue progress displays the linked history value.")
    print("PASS: History copies all available upload and linked queue metadata.")
    print("PASS: Manual queue refresh shows a two-second animated state.")
    print("PASS: Queue exposes the guarded safe-retry action.")


if __name__ == "__main__":
    main()
