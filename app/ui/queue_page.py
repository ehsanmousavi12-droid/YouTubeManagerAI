
import os

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFileDialog,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
)

from app.core.persistent_upload_queue import PersistentUploadQueue
from app.database.database import Database


class QueueWorker(QThread):
    progress_changed = Signal(float)
    upload_completed = Signal(object)
    upload_failed = Signal(str)

    def __init__(self, database, job_id):
        super().__init__()
        self.database = database
        self.job_id = job_id

    def report_progress(self, progress):
        self.progress_changed.emit(float(progress))

    def run(self):
        try:
            queue = PersistentUploadQueue(
                database=self.database
            )

            result = queue.process_job(
                self.job_id,
                progress_callback=self.report_progress
            )

            self.upload_completed.emit(result)

        except Exception as error:
            self.upload_failed.emit(str(error))


class QueuePage(QWidget):

    def __init__(self, database=None, parent=None):
        super().__init__(parent)

        self.database = database or Database()
        self.worker = None
        self.active_job_id = None
        self.refresh_animation_frames = ["◐", "◓", "◑", "◒"]
        self.refresh_animation_index = 0
        self.refresh_animation_active = False
        self.refresh_animation_timer = QTimer(self)
        self.refresh_animation_timer.timeout.connect(
            self.update_refresh_animation
        )
        self.refresh_animation_finish_timer = QTimer(self)
        self.refresh_animation_finish_timer.setSingleShot(True)
        self.refresh_animation_finish_timer.timeout.connect(
            self.finish_refresh_animation
        )

        self.setup_ui()
        self.refresh_queue()

        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_queue)
        self.refresh_timer.start(5000)

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(15)

        title = QLabel("Upload Queue")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Add videos to the queue and upload them when you choose."
        )
        subtitle.setStyleSheet("color: #999999;")
        layout.addWidget(subtitle)

        controls = QHBoxLayout()

        self.add_button = QPushButton("Add Videos")
        self.add_button.setObjectName("PrimaryButton")
        self.add_button.clicked.connect(self.add_videos)

        self.process_button = QPushButton("Process Selected")
        self.process_button.setObjectName("PrimaryButton")
        self.process_button.clicked.connect(
            self.process_selected_job
        )

        self.retry_button = QPushButton("Retry Selected")
        self.retry_button.clicked.connect(
            self.retry_selected_job
        )

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.manual_refresh_queue)

        controls.addWidget(self.add_button)
        controls.addWidget(self.process_button)
        controls.addWidget(self.retry_button)
        controls.addWidget(self.refresh_button)
        controls.addStretch()

        layout.addLayout(controls)

        self.status_label = QLabel("Ready")
        self.status_label.setStyleSheet("color: #aaaaaa;")
        layout.addWidget(self.status_label)

        self.queue_table = QTableWidget()
        self.queue_table.setColumnCount(7)
        self.queue_table.setHorizontalHeaderLabels([
            "Job ID",
            "Video Title",
            "Status",
            "Progress",
            "Privacy",
            "Date Added",
            "Error",
        ])

        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.queue_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.queue_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.queue_table.setWordWrap(False)

        header = self.queue_table.horizontalHeader()
        header.setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        header.setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        header.setSectionResizeMode(
            6, QHeaderView.ResizeMode.Stretch
        )

        layout.addWidget(self.queue_table)

    def add_videos(self):
        if self.worker is not None:
            QMessageBox.warning(
                self,
                "Upload Running",
                "Wait until the current upload finishes before "
                "adding more videos."
            )
            return

        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Videos",
            "",
            (
                "Video Files (*.mp4 *.mov *.avi *.mkv "
                "*.wmv *.webm);;All Files (*)"
            ),
        )

        if not files:
            return

        added = 0
        skipped = []

        for video_file in files:
            if not os.path.isfile(video_file):
                skipped.append(video_file)
                continue

            title = os.path.splitext(
                os.path.basename(video_file)
            )[0]

            try:
                self.database.create_queue_job_with_history(
                    video_file=video_file,
                    title=title,
                    description="",
                    category_id="22",
                    privacy="private",
                    tags=[],
                )
                added += 1

            except Exception as error:
                skipped.append(
                    f"{video_file}: {error}"
                )

        self.refresh_queue()

        message = f"Added {added} video(s) to the queue."

        if skipped:
            message += (
                f"\n\nCould not add {len(skipped)} file(s)."
            )

        self.status_label.setText(message)

        if skipped:
            QMessageBox.warning(
                self,
                "Some Videos Were Not Added",
                message + "\n\n" + "\n".join(skipped[:5])
            )

    def get_selected_job_id(self):
        row = self.queue_table.currentRow()

        if row < 0:
            return None

        item = self.queue_table.item(row, 0)

        if item is None:
            return None

        try:
            return int(item.text())
        except ValueError:
            return None

    def retry_selected_job(self):
        if self.worker is not None:
            QMessageBox.warning(
                self,
                "Upload Running",
                "Wait until the current upload finishes before retrying."
            )
            return

        job_id = self.get_selected_job_id()
        if job_id is None:
            QMessageBox.warning(
                self,
                "No Job Selected",
                "Select a failed or interrupted job first."
            )
            return

        job = self.database.get_queue_job(job_id)
        if job is None:
            QMessageBox.warning(
                self,
                "Job Not Found",
                "This queue job no longer exists."
            )
            self.refresh_queue()
            return

        if job["status"] not in ("failed", "interrupted"):
            QMessageBox.warning(
                self,
                "Job Cannot Be Retried",
                "Only failed or interrupted jobs can be retried."
            )
            return

        confirmation = QMessageBox.question(
            self,
            "Confirm Safe Retry",
            (
                "Attempt to resume this upload?\n\n"
                f"Title: {job['title']}\n"
                f"Job ID: {job_id}\n\n"
                "The application will retry only if a saved resumable "
                "session or a previously completed YouTube result exists. "
                "It will not start a new upload when that could create "
                "a duplicate."
            ),
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if confirmation != QMessageBox.StandardButton.Yes:
            return

        try:
            queue = PersistentUploadQueue(database=self.database)
            queue.retry_failed_job(job_id)
            self.status_label.setText(
                f"Job {job_id} safely returned to the queue."
            )
            self.refresh_queue()
        except Exception as error:
            QMessageBox.warning(
                self,
                "Safe Retry Not Available",
                str(error)
            )

    def process_selected_job(self):
        if self.worker is not None:
            QMessageBox.warning(
                self,
                "Upload Running",
                "An upload is already running."
            )
            return

        job_id = self.get_selected_job_id()

        if job_id is None:
            QMessageBox.warning(
                self,
                "No Job Selected",
                "Select a queued video first."
            )
            return

        job = self.database.get_queue_job(job_id)

        if job is None:
            QMessageBox.warning(
                self,
                "Job Not Found",
                "This queue job no longer exists."
            )
            self.refresh_queue()
            return

        if job["status"] != "queued":
            QMessageBox.warning(
                self,
                "Job Cannot Be Processed",
                (
                    f"This job has status: {job['status']}.\n\n"
                    "Only queued jobs can be processed."
                )
            )
            return

        if not os.path.isfile(job["video_file"]):
            QMessageBox.warning(
                self,
                "Video File Not Found",
                job["video_file"]
            )
            return

        confirmation = QMessageBox.question(
            self,
            "Confirm YouTube Upload",
            (
                "Start uploading this video to YouTube?\n\n"
                f"Title: {job['title']}\n"
                f"Privacy: {job['privacy']}\n"
                f"Job ID: {job_id}\n\n"
                "The upload will begin only after confirmation."
            ),
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if confirmation != QMessageBox.StandardButton.Yes:
            return

        self.active_job_id = job_id
        self.add_button.setEnabled(False)
        self.process_button.setEnabled(False)

        self.status_label.setText(
            f"Uploading job {job_id}: 0%"
        )

        self.worker = QueueWorker(
            database=self.database,
            job_id=job_id
        )

        self.worker.progress_changed.connect(
            self.update_progress
        )
        self.worker.upload_completed.connect(
            self.handle_upload_completed
        )
        self.worker.upload_failed.connect(
            self.handle_upload_failed
        )
        self.worker.finished.connect(
            self.worker_finished
        )

        self.worker.start()

    def update_progress(self, progress):
        value = max(0, min(100, int(progress)))

        if self.active_job_id is not None:
            self.status_label.setText(
                f"Uploading job {self.active_job_id}: {value}%"
            )

    def handle_upload_completed(self, result):
        self.status_label.setText(
            f"Job {self.active_job_id} completed successfully."
        )

        video_id = ""

        if isinstance(result, dict):
            video_id = (
                result.get("video_id")
                or result.get("id")
                or ""
            )

        message = "YouTube upload completed successfully."

        if video_id:
            message += (
                f"\n\nVideo ID: {video_id}"
                f"\nhttps://www.youtube.com/watch?v={video_id}"
            )

        QMessageBox.information(
            self,
            "Upload Completed",
            message
        )

        self.refresh_queue()

    def handle_upload_failed(self, error):
        self.status_label.setText(
            f"Job {self.active_job_id} failed."
        )

        QMessageBox.critical(
            self,
            "Upload Failed",
            error
        )

        self.refresh_queue()

    def worker_finished(self):
        self.worker = None
        self.active_job_id = None

        self.add_button.setEnabled(True)
        self.process_button.setEnabled(True)

        self.refresh_queue()

    def manual_refresh_queue(self):
        if self.refresh_animation_active:
            return

        self.refresh_animation_active = True
        self.refresh_animation_index = 0
        self.refresh_button.setEnabled(False)
        self.refresh_button.setText("◐ Refreshing...")
        self.status_label.setText("Refreshing queue...")
        self.refresh_animation_timer.start(120)
        self.refresh_animation_finish_timer.start(2000)

        # Defer the database refresh by one event-loop turn so Qt can
        # paint the visible refreshing state before the refresh runs.
        QTimer.singleShot(0, self.refresh_queue)

    def update_refresh_animation(self):
        if not self.refresh_animation_active:
            return

        self.refresh_animation_index = (
            self.refresh_animation_index + 1
        ) % len(self.refresh_animation_frames)
        frame = self.refresh_animation_frames[
            self.refresh_animation_index
        ]
        self.refresh_button.setText(f"{frame} Refreshing...")

    def finish_refresh_animation(self):
        self.refresh_animation_timer.stop()
        self.refresh_animation_active = False
        self.refresh_button.setText("Refresh")
        self.refresh_button.setEnabled(True)

    def refresh_queue(self):
        try:
            jobs = self.database.get_all_queue_jobs(
                limit=1000
            )

            selected_job_id = self.get_selected_job_id()

            self.queue_table.setRowCount(len(jobs))

            queued_count = 0
            uploading_count = 0
            completed_count = 0
            failed_count = 0
            interrupted_count = 0

            for row, job in enumerate(jobs):
                job_id = job["id"]
                status = job["status"]

                if status == "queued":
                    queued_count += 1
                elif status == "uploading":
                    uploading_count += 1
                elif status == "completed":
                    completed_count += 1
                elif status == "failed":
                    failed_count += 1
                elif status == "interrupted":
                    interrupted_count += 1

                # get_all_queue_jobs already joins upload history and
                # returns the authoritative derived progress. Avoid an
                # additional database query for every visible queue row.
                progress = job.get("progress", 0) or 0
                error = job.get("error") or ""

                values = [
                    str(job_id),
                    job["title"],
                    status,
                    f"{progress}%",
                    job["privacy"],
                    job["created_at"],
                    str(error),
                ]

                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    item.setFlags(
                        item.flags()
                        & ~Qt.ItemFlag.ItemIsEditable
                    )

                    self.queue_table.setItem(
                        row,
                        column,
                        item
                    )

            self.status_label.setText(
                (
                    f"Queued: {queued_count} | "
                    f"Uploading: {uploading_count} | "
                    f"Completed: {completed_count} | "
                    f"Failed: {failed_count} | "
                    f"Interrupted: {interrupted_count}"
                )
            )

            if selected_job_id is not None:
                for row in range(self.queue_table.rowCount()):
                    item = self.queue_table.item(row, 0)

                    if (
                        item is not None
                        and item.text() == str(selected_job_id)
                    ):
                        self.queue_table.selectRow(row)
                        break

        except Exception as error:
            self.status_label.setText(
                f"Could not refresh queue: {error}"
            )
