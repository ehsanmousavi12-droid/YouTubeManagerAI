
import sys
import os
import json
import csv
import io
import keyring
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from PySide6.QtCore import Qt, QTimer, QThread, Signal, QSettings
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QFrame,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QFileDialog,
    QLineEdit,
    QTextEdit,
    QComboBox,
    QProgressBar,
    QMessageBox,
    QDialog,
    QFormLayout,
    QDateEdit,
    QTimeEdit,
    QCheckBox,
    QSpinBox,
    QDialogButtonBox,
    QInputDialog,
    QScrollArea,
)

from app.database.database import Database
from app.core.upload_history import UploadHistory
from app.core.youtube_uploader import YouTubeUploader
from app.core.upload_service import UploadService
from app.core.backup_manager import SQLiteBackupManager
from app.core.data_exchange import build_export_payload, export_to_json
from app.core.main_data_importer import MainDataImporter
from app.core.schedule_planner import SchedulePlanner
from app.core.scheduled_publication_repository import ScheduledPublicationRepository
from app.core.persistent_upload_queue import PersistentUploadQueue
from app.core.github_data_sync import GitHubDataSyncClient
from app.core.channel_profiles import ChannelProfileRegistry
from app.core.channel_registry import ChannelRegistry
from app.core.channel_workspaces import (
    CHANNEL_CATEGORY_PRESETS,
    CATEGORY_LABELS,
    ChannelWorkspaceRegistry,
)
from app.core.app_paths import get_data_directory, get_oauth_token_path
from app.core.youtube_channel_manager import YouTubeChannelManager
from app.core.s3_storage import S3CompatibleStorageClient, S3StorageConfig
from app.ui.monetization_review_dialog import MonetizationReviewDialog
from app.ui.media_intake_page import MediaIntakePage
from app.ui.channel_library_page import ChannelLibraryPage
from datetime import datetime
from zoneinfo import ZoneInfo


class UploadWorker(QThread):
    progress_changed = Signal(float)
    upload_finished = Signal(object)
    upload_failed = Signal(str)

    def __init__(self, database_path, job_id):
        super().__init__()
        self.database_path = database_path
        self.job_id = int(job_id)
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def report_progress(self, progress):
        self.progress_changed.emit(float(progress))

    def run(self):
        try:
            database = Database(self.database_path)
            service = UploadService(database=database)
            queue = PersistentUploadQueue(
                upload_service=service,
                database=database,
                cancel_event=self.cancel_event,
            )
            result = queue.process_job(
                self.job_id,
                progress_callback=self.report_progress,
                cancel_event=self.cancel_event,
            )
            self.upload_finished.emit(result)
        except Exception as error:
            self.upload_failed.emit(str(error))


class QueueProcessingWorker(QThread):
    batch_finished = Signal(object)

    def __init__(self, database_path, jobs):
        super().__init__()
        self.database_path = database_path
        self.jobs = jobs
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        outcomes = []
        try:
            database = Database(self.database_path)
            service = UploadService(database=database)
            queue = PersistentUploadQueue(
                upload_service=service,
                database=database,
                cancel_event=self.cancel_event,
            )
            schedules = ScheduledPublicationRepository(self.database_path)
            channel_registry = ChannelRegistry(self.database_path)

            for entry in self.jobs:
                if self.cancel_event.is_set():
                    break
                job_id = int(entry["queue_job_id"])
                try:
                    job = database.get_queue_job(job_id)
                    if job is None:
                        raise ValueError("Queue job not found.")
                    schedule_id = entry.get("schedule_id")
                    if schedule_id is not None and job.get("channel_id"):
                        managed_channel = channel_registry.get_by_youtube_channel_id(
                            job["channel_id"]
                        )
                        if (
                            managed_channel is not None
                            and not managed_channel.rules.scheduling_enabled
                        ):
                            outcomes.append({
                                "job_id": job_id,
                                "success": False,
                                "skipped": True,
                                "error": (
                                    "Channel scheduling is disabled by this channel's "
                                    "saved rules. The schedule remains pending."
                                ),
                            })
                            continue

                    if job.get("monetization_review_status", "pending") not in {
                        "cleared", "approved"
                    }:
                        outcomes.append({
                            "job_id": job_id,
                            "success": False,
                            "skipped": True,
                            "error": (
                                "Waiting for monetization review; scheduled job "
                                "was not dispatched."
                            ),
                        })
                        continue

                    result = queue.process_job(job_id)
                    schedule_id = entry.get("schedule_id")
                    if schedule_id is not None:
                        schedules.set_status(schedule_id, "dispatched")
                    outcomes.append({
                        "job_id": job_id,
                        "success": True,
                        "result": result,
                    })
                except Exception as error:
                    schedule_id = entry.get("schedule_id")
                    monetization_block = (
                        isinstance(error, PermissionError)
                        and "monetization review" in str(error).lower()
                    )
                    if schedule_id is not None and not monetization_block:
                        try:
                            schedules.set_status(
                                schedule_id,
                                "cancelled" if isinstance(error, InterruptedError) else "failed",
                            )
                        except Exception as status_error:
                            error.add_note(
                                f"Could not update schedule status: {status_error}"
                            )
                    outcomes.append({
                        "job_id": job_id,
                        "success": False,
                        "skipped": monetization_block,
                        "error": str(error),
                    })
        except Exception as error:
            outcomes.append({
                "job_id": None,
                "success": False,
                "error": str(error),
            })
        self.batch_finished.emit(outcomes)


class ChannelAuthorizationWorker(QThread):
    authorized = Signal(object)
    failed = Signal(str)

    def __init__(self, database_path):
        super().__init__()
        self.database_path = database_path

    def run(self):
        try:
            manager = YouTubeChannelManager(self.database_path)
            profile = manager.authorize_new_channel()
            self.authorized.emit(profile)
        except Exception as error:
            self.failed.emit(str(error))


class ChannelConnectionTestWorker(QThread):
    results_ready = Signal(object)

    def __init__(self, database_path, profiles):
        super().__init__()
        self.database_path = database_path
        self.profiles = list(profiles)

    @staticmethod
    def _test_youtube(profile):
        channel = YouTubeUploader(token_file=profile.token_file).get_channel()
        if channel.get("id") != profile.youtube_channel_id:
            raise RuntimeError(
                "OAuth token returned a different YouTube channel ID."
            )
        return f"Connected: {channel.get('name', profile.display_name)}"

    def _test_cloud(self, profile):
        workspace = ChannelWorkspaceRegistry(
            self.database_path
        ).get_workspace(profile.profile_id)
        if (
            workspace is None
            or not workspace.storage_provider_key
            or not workspace.storage_bucket
        ):
            return "Not configured"
        if not workspace.storage_credential_ref:
            return "Credentials not saved"

        service_name = (
            f"YouTubeManagerAI.ChannelStorage.{profile.profile_id}"
        )
        saved = keyring.get_password(service_name, "config")
        if not saved:
            return "Credentials not found in Windows Credential Manager"

        config_data = json.loads(saved)
        if config_data.get("provider_key") != workspace.storage_provider_key:
            return "Credentials were saved for a different cloud provider"
        config = S3StorageConfig(
            provider_key=workspace.storage_provider_key,
            endpoint_url=config_data.get("endpoint_url", ""),
            region=config_data.get("region", ""),
            bucket=workspace.storage_bucket,
            access_key=config_data.get("access_key", ""),
            secret_key=config_data.get("secret_key", ""),
            key_prefix=workspace.storage_prefix,
        )
        S3CompatibleStorageClient(config).test_connection()
        return "Connected: bucket reachable"

    def run(self):
        results = {
            profile.profile_id: {
                "display_name": profile.display_name,
                "youtube": "Not tested",
                "cloud": "Not tested",
            }
            for profile in self.profiles
        }
        tasks = {}
        with ThreadPoolExecutor(
            max_workers=max(1, min(20, len(self.profiles) * 2))
        ) as executor:
            for profile in self.profiles:
                tasks[executor.submit(self._test_youtube, profile)] = (
                    profile.profile_id, "youtube"
                )
                tasks[executor.submit(self._test_cloud, profile)] = (
                    profile.profile_id, "cloud"
                )
            for future in as_completed(tasks):
                profile_id, test_name = tasks[future]
                try:
                    results[profile_id][test_name] = future.result()
                except Exception as error:
                    results[profile_id][test_name] = (
                        f"Failed: {error}"
                    )
        self.results_ready.emit(results)


class YouTubeManagerWindow(QMainWindow):

    def __init__(self):
        super().__init__()

        self.setWindowTitle("YouTube Manager AI")
        self.resize(1250, 780)

        self.database = Database()
        self.upload_history = UploadHistory(self.database)
        self.upload_worker = None
        self.queue_worker = None
        self.channel_worker = None
        self.channel_test_worker = None
        self.channel_test_results = {}
        self.selected_video_file = ""

        self.setStyleSheet("""
            QMainWindow {
                background-color: #121212;
            }

            QWidget {
                color: #eeeeee;
                font-family: Segoe UI;
                font-size: 10pt;
            }

            QFrame#Sidebar {
                background-color: #1b1b1b;
                border-right: 1px solid #333333;
            }

            QLabel#AppTitle {
                font-size: 18pt;
                font-weight: bold;
                color: #ffffff;
                padding: 15px;
            }

            QPushButton {
                background-color: #292929;
                color: #eeeeee;
                border: none;
                padding: 12px;
                text-align: left;
                border-radius: 5px;
            }

            QPushButton:hover {
                background-color: #383838;
            }

            QPushButton#NavButton {
                padding: 14px;
                font-size: 11pt;
            }

            QPushButton#ConnectButton {
                background-color: #b3261e;
                color: white;
                padding: 13px;
                font-weight: bold;
            }

            QPushButton#ConnectButton:hover {
                background-color: #d33b32;
            }

            QPushButton#PrimaryButton {
                background-color: #1769aa;
                color: white;
                font-weight: bold;
                padding: 13px;
            }

            QPushButton#PrimaryButton:hover {
                background-color: #2385cf;
            }

            QPushButton:disabled {
                background-color: #444444;
                color: #999999;
            }

            QLabel#PageTitle {
                font-size: 22pt;
                font-weight: bold;
                color: #ffffff;
            }

            QFrame#StatCard {
                background-color: #202020;
                border: 1px solid #333333;
                border-radius: 8px;
            }

            QLabel#StatNumber {
                font-size: 25pt;
                font-weight: bold;
                color: #ffffff;
            }

            QLabel#StatLabel {
                color: #aaaaaa;
                font-size: 10pt;
            }

            QTableWidget {
                background-color: #1d1d1d;
                alternate-background-color: #252525;
                gridline-color: #383838;
                border: 1px solid #383838;
                selection-background-color: #394b61;
            }

            QHeaderView::section {
                background-color: #292929;
                color: #ffffff;
                padding: 8px;
                border: none;
                font-weight: bold;
            }

            QFrame#SettingsCard {
                background-color: #202020;
                border: 1px solid #383838;
                border-radius: 8px;
            }

            QLabel#SettingValue {
                color: #ffffff;
                font-size: 12pt;
            }

            QLineEdit, QTextEdit, QComboBox {
                background-color: #242424;
                color: #ffffff;
                border: 1px solid #444444;
                border-radius: 5px;
                padding: 9px;
            }

            QComboBox QAbstractItemView {
                background-color: #242424;
                color: #ffffff;
                selection-background-color: #1769aa;
                selection-color: #ffffff;
                border: 1px solid #555555;
                outline: 0;
            }

            QComboBox QAbstractItemView::item {
                background-color: #242424;
                color: #ffffff;
                padding: 7px;
                min-height: 22px;
            }

            QComboBox QAbstractItemView::item:hover {
                background-color: #383838;
                color: #ffffff;
            }

            QComboBox QAbstractItemView::item:selected {
                background-color: #1769aa;
                color: #ffffff;
            }

            QComboBox::drop-down {
                background-color: #303030;
                border-left: 1px solid #444444;
                width: 28px;
            }

            QMessageBox {
                background-color: #202020;
                color: #ffffff;
            }

            QMessageBox QLabel {
                background-color: transparent;
                color: #ffffff;
                min-width: 250px;
            }

            QMessageBox QPushButton {
                background-color: #292929;
                color: #ffffff;
                border: 1px solid #555555;
                padding: 8px 18px;
                min-width: 70px;
                border-radius: 5px;
            }

            QMessageBox QPushButton:hover {
                background-color: #1769aa;
                color: #ffffff;
            }

            QProgressBar {
                background-color: #292929;
                border: 1px solid #444444;
                border-radius: 5px;
                text-align: center;
                padding: 2px;
            }

            QProgressBar::chunk {
                background-color: #2385cf;
                border-radius: 4px;
            }
        """)

        self.setup_ui()
        self.refresh_channel_profiles()
        self.refresh_dashboard()
        self.refresh_history()
        self.refresh_queue()
        self.refresh_schedules()
        self.refresh_token_status()

        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_dashboard)
        self.refresh_timer.timeout.connect(self.refresh_history)
        self.refresh_timer.timeout.connect(self.refresh_queue)
        self.refresh_timer.timeout.connect(self.refresh_schedules)
        self.refresh_timer.start(5000)

    def setup_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(230)

        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 15, 12, 15)
        sidebar_layout.setSpacing(10)

        app_title = QLabel("YouTube Manager")
        app_title.setObjectName("AppTitle")
        sidebar_layout.addWidget(app_title)

        self.dashboard_button = self.create_nav_button("Dashboard", 0)
        self.upload_button = self.create_nav_button("Upload", 1)
        self.queue_button = self.create_nav_button("Queue", 2)
        self.history_button = self.create_nav_button("History", 3)
        self.settings_button = self.create_nav_button("Settings", 4)
        self.channel_workspaces_button = self.create_nav_button("Channel Workspaces", 5)
        self.media_intake_button = self.create_nav_button("Media Intake", 6)
        self.channel_library_button = self.create_nav_button("Channel Library", 7)

        sidebar_layout.addWidget(self.dashboard_button)
        sidebar_layout.addWidget(self.upload_button)
        sidebar_layout.addWidget(self.queue_button)
        sidebar_layout.addWidget(self.history_button)
        sidebar_layout.addWidget(self.settings_button)
        sidebar_layout.addWidget(self.channel_workspaces_button)
        sidebar_layout.addWidget(self.media_intake_button)
        sidebar_layout.addWidget(self.channel_library_button)
        sidebar_layout.addStretch()

        version_label = QLabel("Version 0.1")
        version_label.setStyleSheet("color: #777777; padding: 10px;")
        sidebar_layout.addWidget(version_label)

        self.pages = QStackedWidget()
        self.pages.addWidget(self.create_dashboard_page())
        self.pages.addWidget(self.create_upload_page())
        self.pages.addWidget(self.create_queue_page())
        self.pages.addWidget(self.create_history_page())
        self.pages.addWidget(self.create_settings_page())
        self.pages.addWidget(self.create_channel_workspaces_page())
        self.media_intake_page = MediaIntakePage(self.database.db_path)
        self.media_intake_page.send_to_upload.connect(
            self.handle_intake_media_for_upload
        )
        self.pages.addWidget(self.media_intake_page)
        self.channel_library_page = ChannelLibraryPage(self.database.db_path)
        self.pages.addWidget(self.channel_library_page)

        main_layout.addWidget(sidebar)
        main_layout.addWidget(self.pages)

    def create_nav_button(self, text, page_index):
        button = QPushButton(text)
        button.setObjectName("NavButton")
        button.clicked.connect(
            lambda checked=False, index=page_index:
            self.pages.setCurrentIndex(index)
        )
        return button

    def create_dashboard_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(20)

        title = QLabel("Dashboard")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Overview of your YouTube upload activity"
        )
        subtitle.setStyleSheet("color: #999999;")
        layout.addWidget(subtitle)

        stats_layout = QHBoxLayout()
        stats_layout.setSpacing(15)

        self.total_uploads_card, self.total_uploads_value = (
            self.create_stat_card("Total Uploads")
        )
        self.completed_card, self.completed_value = (
            self.create_stat_card("Completed")
        )
        self.queued_card, self.queued_value = (
            self.create_stat_card("Queued Jobs")
        )
        self.failed_card, self.failed_value = (
            self.create_stat_card("Failed")
        )

        stats_layout.addWidget(self.total_uploads_card)
        stats_layout.addWidget(self.completed_card)
        stats_layout.addWidget(self.queued_card)
        stats_layout.addWidget(self.failed_card)

        layout.addLayout(stats_layout)

        database_title = QLabel("System Status")
        database_title.setStyleSheet(
            "font-size: 15pt; font-weight: bold; margin-top: 20px;"
        )
        layout.addWidget(database_title)

        self.database_status = QLabel("Database: Checking...")
        self.database_status.setStyleSheet(
            "background-color: #202020; padding: 15px; "
            "border-radius: 5px;"
        )
        layout.addWidget(self.database_status)
        layout.addStretch()

        return page

    def create_stat_card(self, label_text):
        card = QFrame()
        card.setObjectName("StatCard")

        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 18, 18, 18)

        number = QLabel("0")
        number.setObjectName("StatNumber")

        label = QLabel(label_text)
        label.setObjectName("StatLabel")

        layout.addWidget(number)
        layout.addWidget(label)

        return card, number

    def create_upload_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(12)

        title = QLabel("Upload Video")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Select a video and configure its YouTube upload settings."
        )
        subtitle.setStyleSheet("color: #999999;")
        layout.addWidget(subtitle)

        layout.addWidget(QLabel("YouTube Channel"))
        self.channel_combo = QComboBox()
        self.channel_combo.addItem("Current authorized account", None)
        layout.addWidget(self.channel_combo)

        file_label = QLabel("Video File")
        layout.addWidget(file_label)

        file_layout = QHBoxLayout()

        self.file_path_label = QLabel("No video selected")
        self.file_path_label.setStyleSheet(
            "background-color: #202020; padding: 10px; "
            "border-radius: 5px; color: #aaaaaa;"
        )
        self.file_path_label.setWordWrap(True)

        self.browse_button = QPushButton("Browse Video")
        self.browse_button.clicked.connect(self.select_video_file)

        file_layout.addWidget(self.file_path_label, 1)
        file_layout.addWidget(self.browse_button)
        layout.addLayout(file_layout)

        layout.addWidget(QLabel("Video Title"))

        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText("Enter video title")
        layout.addWidget(self.title_input)

        layout.addWidget(QLabel("Description"))

        self.description_input = QTextEdit()
        self.description_input.setPlaceholderText(
            "Enter video description"
        )
        self.description_input.setMaximumHeight(90)
        layout.addWidget(self.description_input)

        layout.addWidget(QLabel("Tags (separate with commas)"))

        self.tags_input = QLineEdit()
        self.tags_input.setPlaceholderText(
            "Example: tutorial, technology, review"
        )
        layout.addWidget(self.tags_input)

        options_layout = QHBoxLayout()

        category_layout = QVBoxLayout()
        category_layout.addWidget(QLabel("Category"))

        self.category_combo = QComboBox()
        self.category_combo.addItem("People & Blogs", "22")
        self.category_combo.addItem("Education", "27")
        self.category_combo.addItem("Entertainment", "24")
        self.category_combo.addItem("Gaming", "20")
        self.category_combo.addItem("Howto & Style", "26")
        self.category_combo.addItem("Science & Technology", "28")
        self.category_combo.addItem("News & Politics", "25")
        self.category_combo.addItem("Sports", "17")
        category_layout.addWidget(self.category_combo)

        privacy_layout = QVBoxLayout()
        privacy_layout.addWidget(QLabel("Privacy"))

        self.privacy_combo = QComboBox()
        self.privacy_combo.addItem("Private", "private")
        self.privacy_combo.addItem("Unlisted", "unlisted")
        self.privacy_combo.addItem("Public", "public")
        privacy_layout.addWidget(self.privacy_combo)

        options_layout.addLayout(category_layout)
        options_layout.addLayout(privacy_layout)
        layout.addLayout(options_layout)

        self.upload_progress = QProgressBar()
        self.upload_progress.setRange(0, 100)
        self.upload_progress.setValue(0)
        layout.addWidget(self.upload_progress)

        self.upload_status_label = QLabel("Ready")
        self.upload_status_label.setStyleSheet("color: #aaaaaa;")
        layout.addWidget(self.upload_status_label)

        upload_actions = QHBoxLayout()
        self.add_to_queue_button = QPushButton("Add to Queue")
        self.add_to_queue_button.clicked.connect(
            self.add_current_video_to_queue
        )
        self.start_upload_button = QPushButton("Start YouTube Upload")
        self.start_upload_button.setObjectName("PrimaryButton")
        self.start_upload_button.clicked.connect(self.start_upload)
        self.cancel_upload_button = QPushButton("Cancel Upload")
        self.cancel_upload_button.setEnabled(False)
        self.cancel_upload_button.clicked.connect(self.cancel_current_upload)
        upload_actions.addWidget(self.add_to_queue_button)
        upload_actions.addWidget(self.start_upload_button)
        upload_actions.addWidget(self.cancel_upload_button)
        layout.addLayout(upload_actions)

        layout.addStretch()
        return page

    def handle_intake_media_for_upload(
        self, media_path: str, suggested_title: str, youtube_channel_id: str,
        category_key: str,
    ):
        self.selected_video_file = media_path
        self.file_path_label.setText(media_path)
        self.title_input.setText(suggested_title)
        channel_index = self.channel_combo.findData(youtube_channel_id)
        if channel_index >= 0:
            self.channel_combo.setCurrentIndex(channel_index)

        # Use a broad YouTube category default, while leaving title, description,
        # tags, privacy, and the monetization-review workflow under user control.
        category_id = {
            "soccer": "17",
            "gym_motivation": "17",
            "breaking_news": "25",
        }.get(category_key, "24")
        category_index = self.category_combo.findData(category_id)
        if category_index >= 0:
            self.category_combo.setCurrentIndex(category_index)
        self.upload_status_label.setText(
            "Media received from Intake. Review metadata, privacy, and channel; "
            "the existing monetization approval gate remains mandatory."
        )
        self.pages.setCurrentIndex(1)

    def select_video_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Video",
            "",
            (
                "Video Files (*.mp4 *.mov *.avi *.mkv "
                "*.wmv *.webm);;All Files (*)"
            ),
        )

        if not file_path:
            return

        self.selected_video_file = file_path
        self.file_path_label.setText(file_path)

        if not self.title_input.text().strip():
            filename = os.path.splitext(
                os.path.basename(file_path)
            )[0]
            self.title_input.setText(filename)

        self.upload_status_label.setText("Video selected. Ready.")

    def start_upload(self):
        if self.upload_worker is not None:
            QMessageBox.warning(
                self,
                "Upload in Progress",
                "An upload is already running.",
            )
            return

        if not self.selected_video_file or not os.path.isfile(self.selected_video_file):
            QMessageBox.warning(
                self,
                "Video unavailable",
                "Select an existing video file first.",
            )
            return

        title = self.title_input.text().strip()
        if not title:
            QMessageBox.warning(
                self,
                "Missing Title",
                "Please enter a video title.",
            )
            return

        confirmation = QMessageBox.question(
            self,
            "Confirm Upload",
            (
                f"Prepare this video for YouTube upload?\n\n"
                f"Title: {title}\n"
                f"Privacy: {self.privacy_combo.currentText()}\n\n"
                "A monetization-risk review is required before any upload."
            ),
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return

        tags = [
            tag.strip()
            for tag in self.tags_input.text().split(",")
            if tag.strip()
        ]

        try:
            created = UploadService(database=self.database).enqueue(
                video_file=self.selected_video_file,
                title=title,
                description=self.description_input.toPlainText(),
                category_id=self.category_combo.currentData(),
                privacy=self.privacy_combo.currentData(),
                tags=tags,
                channel_id=self.channel_combo.currentData(),
            )
            self.refresh_queue()
            self.refresh_history()
            review_status = self.review_monetization_job(
                created["job_id"],
                show_message=False,
            )
            if review_status not in {"cleared", "approved"}:
                self.upload_status_label.setText(
                    "Upload blocked until monetization review is completed."
                )
                if review_status == "rejected":
                    QMessageBox.information(
                        self, "Video rejected",
                        "The video remains blocked from upload.",
                    )
                else:
                    QMessageBox.information(
                        self, "Review not completed",
                        "The video is saved in the queue and cannot upload "
                        "until its monetization review is completed.",
                    )
                return

            self.start_queue_job_upload(created["job_id"])
        except Exception as error:
            QMessageBox.critical(self, "Could not start upload", str(error))

    def start_queue_job_upload(self, job_id):
        if self.upload_worker is not None:
            QMessageBox.warning(
                self,
                "Upload in Progress",
                "An upload is already running.",
            )
            return

        self.start_upload_button.setEnabled(False)
        self.cancel_upload_button.setEnabled(True)
        self.browse_button.setEnabled(False)
        self.upload_progress.setValue(0)
        self.upload_status_label.setText(
            f"Monetization review passed. Starting queue job {job_id}..."
        )

        self.upload_worker = UploadWorker(
            database_path=self.database.db_path,
            job_id=job_id,
        )
        self.upload_worker.progress_changed.connect(
            self.update_upload_progress
        )
        self.upload_worker.upload_finished.connect(
            self.handle_upload_success
        )
        self.upload_worker.upload_failed.connect(
            self.handle_upload_failure
        )
        self.upload_worker.finished.connect(
            self.upload_worker_finished
        )
        self.upload_worker.start()

    def cancel_current_upload(self):
        if self.upload_worker is None:
            return
        self.upload_status_label.setText(
            "Cancellation requested. Waiting for the current upload chunk to finish..."
        )
        self.cancel_upload_button.setEnabled(False)
        self.upload_worker.cancel()

    def update_upload_progress(self, progress):
        value = max(0, min(100, int(progress)))
        self.upload_progress.setValue(value)
        self.upload_status_label.setText(
            f"Uploading video: {value}%"
        )

    def handle_upload_success(self, result):
        self.upload_progress.setValue(100)
        self.upload_status_label.setText("Upload completed.")

        self.refresh_queue()
        self.refresh_history()
        self.refresh_dashboard()

        video_id = ""

        if isinstance(result, dict):
            video_id = (
                result.get("video_id")
                or result.get("id")
                or result.get("videoId")
                or ""
            )
        elif result is not None:
            video_id = str(result)

        message = "YouTube upload completed successfully."

        if video_id:
            message += (
                f"\n\nVideo ID: {video_id}"
                f"\nhttps://www.youtube.com/watch?v={video_id}"
            )

        QMessageBox.information(
            self,
            "Upload Completed",
            message,
        )

    def handle_upload_failure(self, error):
        error_text = str(error).lower()
        cancelled = "cancelled by user" in error_text
        review_blocked = "monetization review" in error_text
        if cancelled:
            status_message = "Upload cancelled safely; resumable session preserved."
        elif review_blocked:
            status_message = "Upload blocked; complete a fresh monetization review."
        else:
            status_message = "Upload failed."
        self.upload_status_label.setText(status_message)
        self.refresh_queue()
        self.refresh_history()
        self.refresh_dashboard()

        if cancelled:
            QMessageBox.information(
                self,
                "Upload cancelled",
                "The upload was stopped safely. Its resumable session "
                "has been preserved for recovery.",
            )
        elif review_blocked:
            QMessageBox.warning(
                self,
                "Monetization review required",
                error,
            )
        else:
            QMessageBox.critical(
                self,
                "Upload Failed",
                error,
            )

    def upload_worker_finished(self):
        self.start_upload_button.setEnabled(True)
        self.cancel_upload_button.setEnabled(False)
        self.browse_button.setEnabled(True)
        self.upload_worker = None

    def create_placeholder_page(self, page_name):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)

        title = QLabel(page_name)
        title.setObjectName("PageTitle")

        message = QLabel(
            f"The {page_name} page will be implemented in a later step."
        )
        message.setStyleSheet("color: #999999;")

        layout.addWidget(title)
        layout.addWidget(message)
        layout.addStretch()

        return page

    def create_queue_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(15)

        header_layout = QHBoxLayout()
        title = QLabel("Upload Queue")
        title.setObjectName("PageTitle")
        refresh_button = QPushButton("Refresh")
        refresh_button.clicked.connect(self.refresh_queue)
        copy_button = QPushButton("Copy Queue")
        copy_button.clicked.connect(
            lambda: self.copy_table_to_clipboard(self.queue_table, "Queue")
        )
        export_button = QPushButton("Export Queue CSV")
        export_button.clicked.connect(
            lambda: self.export_table_csv(self.queue_table, "youtube_manager_queue.csv")
        )
        import_button = QPushButton("Import Queue + History JSON")
        import_button.clicked.connect(self.import_main_data)
        header_layout.addWidget(title)
        header_layout.addStretch()
        header_layout.addWidget(copy_button)
        header_layout.addWidget(export_button)
        header_layout.addWidget(import_button)
        header_layout.addWidget(refresh_button)
        layout.addLayout(header_layout)

        description = QLabel(
            "Persistent upload jobs, including queued, active, completed, "
            "failed, and interrupted work."
        )
        description.setStyleSheet("color: #999999;")
        layout.addWidget(description)

        review_layout = QHBoxLayout()
        self.review_monetization_button = QPushButton("Review Monetization Risk")
        self.review_monetization_button.setObjectName("PrimaryButton")
        self.review_monetization_button.clicked.connect(
            self.review_selected_queue_job
        )
        review_layout.addWidget(self.review_monetization_button)
        review_layout.addStretch()
        layout.addLayout(review_layout)

        self.queue_table = QTableWidget()
        self.queue_table.setColumnCount(10)
        self.queue_table.setHorizontalHeaderLabels([
            "Job ID", "Video Title", "Category", "Status", "Risk",
            "Review", "Channel ID", "Source File", "Updated", "Error",
        ])
        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.queue_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.queue_table.setWordWrap(False)
        header = self.queue_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.queue_table)

        schedule_header = QHBoxLayout()
        schedule_title = QLabel("Scheduled Publications")
        schedule_title.setStyleSheet("font-size: 15pt; font-weight: bold;")
        schedule_button = QPushButton("Schedule Selected Job")
        schedule_button.setObjectName("PrimaryButton")
        schedule_button.clicked.connect(self.schedule_selected_job)
        upload_now_button = QPushButton("Upload Selected Now")
        upload_now_button.clicked.connect(self.process_selected_queue_job)
        self.cancel_queue_upload_button = QPushButton("Cancel Active Upload")
        self.cancel_queue_upload_button.setEnabled(False)
        self.cancel_queue_upload_button.clicked.connect(
            self.cancel_queue_processing
        )
        due_button = QPushButton("Process Due Schedules")
        due_button.setObjectName("PrimaryButton")
        due_button.clicked.connect(self.process_due_scheduled_jobs)
        cancel_schedule_button = QPushButton("Cancel Selected Schedule")
        cancel_schedule_button.clicked.connect(self.cancel_selected_schedule)
        schedule_refresh = QPushButton("Refresh Schedules")
        schedule_refresh.clicked.connect(self.refresh_schedules)
        schedule_header.addWidget(schedule_title)
        schedule_header.addStretch()
        schedule_header.addWidget(upload_now_button)
        schedule_header.addWidget(self.cancel_queue_upload_button)
        schedule_header.addWidget(schedule_button)
        schedule_header.addWidget(due_button)
        schedule_header.addWidget(cancel_schedule_button)
        schedule_header.addWidget(schedule_refresh)
        layout.addLayout(schedule_header)

        self.schedule_table = QTableWidget()
        self.schedule_table.setColumnCount(5)
        self.schedule_table.setHorizontalHeaderLabels([
            "Schedule ID", "Queue Job", "Publish Time (UTC)", "Timezone", "Status",
        ])
        self.schedule_table.setAlternatingRowColors(True)
        self.schedule_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.schedule_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.schedule_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.schedule_table.setMaximumHeight(190)
        layout.addWidget(self.schedule_table)
        self.queue_status_label = QLabel("Queue idle.")
        self.queue_status_label.setWordWrap(True)
        self.queue_status_label.setStyleSheet("color: #aaaaaa;")
        layout.addWidget(self.queue_status_label)
        return page

    def copy_table_to_clipboard(self, table, label):
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
        headers = [
            table.horizontalHeaderItem(column).text()
            for column in range(table.columnCount())
        ]
        writer.writerow(headers)
        for row in range(table.rowCount()):
            writer.writerow([
                table.item(row, column).text()
                if table.item(row, column) is not None else ""
                for column in range(table.columnCount())
            ])
        QApplication.clipboard().setText(buffer.getvalue())
        QMessageBox.information(
            self, "Copied",
            f"{label} list copied to the clipboard."
        )

    def export_table_csv(self, table, default_name):
        target_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export list as CSV",
            default_name,
            "CSV files (*.csv)",
        )
        if not target_path:
            return
        try:
            with open(target_path, "w", encoding="utf-8-sig", newline="") as output:
                writer = csv.writer(output)
                writer.writerow([
                    table.horizontalHeaderItem(column).text()
                    for column in range(table.columnCount())
                ])
                for row in range(table.rowCount()):
                    writer.writerow([
                        table.item(row, column).text()
                        if table.item(row, column) is not None else ""
                        for column in range(table.columnCount())
                    ])
            QMessageBox.information(
                self, "Export completed",
                f"List exported successfully:\n{target_path}"
            )
        except Exception as error:
            QMessageBox.critical(
                self, "Export failed", f"Could not export list:\n{error}"
            )

    def refresh_queue(self):
        try:
            jobs = self.database.get_all_queue_jobs(limit=10000)
            self.queue_table.setRowCount(len(jobs))
            review_labels = {
                "pending": "Pending Review",
                "cleared": "Cleared",
                "approved": "Approved",
                "rejected": "Rejected",
            }
            for row_index, job in enumerate(jobs):
                values = [
                    str(job.get("id", "")),
                    str(job.get("title", "")),
                    CATEGORY_LABELS.get(job.get("category_key"), "Uncategorized"),
                    str(job.get("status", "")),
                    str(job.get("monetization_risk_level", "unknown")).upper(),
                    review_labels.get(
                        job.get("monetization_review_status", "pending"),
                        "Pending Review",
                    ),
                    str(job.get("channel_id") or "Default"),
                    str(job.get("video_file", "")),
                    str(job.get("updated_at", "")),
                    str(job.get("error") or ""),
                ]
                for column_index, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setFlags(
                        item.flags() & ~Qt.ItemFlag.ItemIsEditable
                    )
                    self.queue_table.setItem(row_index, column_index, item)
        except Exception as error:
            print(f"Could not refresh upload queue: {error}")

    def add_current_video_to_queue(self):
        if not self.selected_video_file or not os.path.isfile(self.selected_video_file):
            QMessageBox.warning(self, "Select a video", "Choose an existing video file first.")
            return
        title = self.title_input.text().strip()
        if not title:
            QMessageBox.warning(self, "Missing title", "Enter a video title first.")
            return

        tags = [
            tag.strip()
            for tag in self.tags_input.text().split(",")
            if tag.strip()
        ]
        self.add_to_queue_button.setEnabled(False)
        try:
            result = UploadService(database=self.database).enqueue(
                video_file=self.selected_video_file,
                title=title,
                description=self.description_input.toPlainText(),
                category_id=self.category_combo.currentData(),
                privacy=self.privacy_combo.currentData(),
                tags=tags,
                channel_id=self.channel_combo.currentData(),
            )
            self.upload_status_label.setText(
                f"Added to queue. Job ID: {result['job_id']}"
            )
            self.refresh_queue()
            self.refresh_history()
            self.refresh_dashboard()
            QMessageBox.information(
                self,
                "Added to queue",
                (
                    f"Job {result['job_id']} is saved. Complete its "
                    "monetization review before scheduling or uploading."
                ),
            )
        except Exception as error:
            QMessageBox.critical(self, "Could not add to queue", str(error))
        finally:
            self.add_to_queue_button.setEnabled(True)

    def review_monetization_job(self, job_id, show_message=True):
        job = self.database.get_queue_job(int(job_id))
        if job is None:
            QMessageBox.warning(self, "Queue job not found", "The selected job no longer exists.")
            return None
        if job.get("status") != "queued":
            QMessageBox.warning(
                self,
                "Job cannot be reviewed",
                "Only jobs that have not started uploading can be reviewed.",
            )
            return None

        dialog = MonetizationReviewDialog(job, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.review_result:
            return None

        result = dialog.review_result
        try:
            saved = self.database.save_monetization_review(
                job_id=int(job_id),
                risk_level=result["risk_level"],
                report=result["report"],
                inputs=result["inputs"],
                review_status=result["review_status"],
                notes=result.get("notes", ""),
            )
            self.refresh_queue()
            self.refresh_dashboard()
            status = saved["monetization_review_status"]
            if status in {"cleared", "approved"}:
                channel_id = saved.get("channel_id")
                profile = (
                    ChannelProfileRegistry(self.database.db_path)
                    .get_by_channel_id(channel_id)
                    if channel_id else None
                )
                workspace = (
                    ChannelWorkspaceRegistry(self.database.db_path)
                    .get_workspace(profile.profile_id)
                    if profile is not None else None
                )
                if (
                    profile is not None
                    and profile.enabled
                    and workspace is not None
                    and workspace.auto_sync_enabled
                ):
                    QTimer.singleShot(
                        0,
                        lambda profile_id=profile.profile_id:
                        self.channel_library_page.import_reviewed_media(profile_id),
                    )
            if show_message:
                if status == "approved":
                    message = "High/unknown risk was explicitly approved. The job is now eligible for upload."
                elif status == "cleared":
                    message = "The assessment is low/medium risk. The job is cleared for upload."
                else:
                    message = "The video was rejected and remains blocked from upload."
                QMessageBox.information(self, "Monetization review saved", message)
            return status
        except Exception as error:
            QMessageBox.critical(
                self, "Could not save monetization review", str(error)
            )
            return None

    def review_selected_queue_job(self):
        selected_rows = self.queue_table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.warning(
                self, "Select a queue job",
                "Select a video to review its monetization risk.",
            )
            return
        job_id_item = self.queue_table.item(selected_rows[0].row(), 0)
        if job_id_item is None:
            return
        self.review_monetization_job(int(job_id_item.text()))

    def process_selected_queue_job(self):
        if self.queue_worker is not None:
            QMessageBox.warning(self, "Queue busy", "A queue-processing task is already running.")
            return
        selected_rows = self.queue_table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.warning(self, "Select a queue job", "Select a queued job first.")
            return
        row = selected_rows[0].row()
        job_id_item = self.queue_table.item(row, 0)
        status_item = self.queue_table.item(row, 3)
        if job_id_item is None or status_item is None or status_item.text() != "queued":
            QMessageBox.warning(self, "Job is not queued", "Only queued jobs can be uploaded.")
            return

        job_id = int(job_id_item.text())
        job = self.database.get_queue_job(job_id)
        review_status = job.get("monetization_review_status", "pending")
        if review_status not in {"cleared", "approved"}:
            QMessageBox.warning(
                self,
                "Monetization review required",
                "This video cannot upload until its monetization review is "
                "completed and, for high/unknown risk, explicitly approved.",
            )
            return

        pending = ScheduledPublicationRepository(self.database.db_path).list_pending()
        if any(int(item["queue_job_id"]) == job_id for item in pending):
            QMessageBox.warning(
                self,
                "Job has a schedule",
                "This job has a pending schedule. Use Process Due Schedules when its time arrives.",
            )
            return
        self.start_queue_processing([{"queue_job_id": job_id}])

    def process_due_scheduled_jobs(self):
        if self.queue_worker is not None:
            QMessageBox.warning(self, "Queue busy", "A queue-processing task is already running.")
            return
        repository = ScheduledPublicationRepository(self.database.db_path)
        due = repository.list_due()
        if not due:
            QMessageBox.information(
                self,
                "No schedules due",
                "There are no scheduled publications due yet.",
            )
            return

        eligible = []
        waiting_for_review = []
        for item in due:
            job = self.database.get_queue_job(int(item["queue_job_id"]))
            if (
                job is None
                or job.get("status") != "queued"
                or job.get("monetization_review_status", "pending")
                not in {"cleared", "approved"}
            ):
                waiting_for_review.append(item)
                continue
            eligible.append(item)

        if waiting_for_review:
            QMessageBox.warning(
                self,
                "Scheduled jobs waiting for review",
                f"{len(waiting_for_review)} due scheduled job(s) were not dispatched "
                "because monetization review is incomplete or rejected. Their "
                "schedules remain pending.",
            )
        if not eligible:
            return

        jobs = [
            {"queue_job_id": item["queue_job_id"], "schedule_id": item["schedule_id"]}
            for item in eligible
        ]
        self.start_queue_processing(jobs)

    def start_queue_processing(self, jobs):
        self.cancel_queue_upload_button.setEnabled(True)
        self.queue_worker = QueueProcessingWorker(self.database.db_path, jobs)
        self.queue_worker.batch_finished.connect(self.handle_queue_batch_finished)
        self.queue_worker.finished.connect(self.queue_worker_finished)
        self.queue_worker.start()

    def handle_queue_batch_finished(self, outcomes):
        self.refresh_queue()
        self.refresh_history()
        if any(
            "cancelled by user" in str(item.get("error", "")).lower()
            for item in outcomes
        ):
            self.queue_status_label.setText(
                "Upload cancelled safely; resumable session preserved."
            )
        self.refresh_dashboard()
        self.refresh_schedules()
        succeeded = [item for item in outcomes if item["success"]]
        skipped = [item for item in outcomes if item.get("skipped")]
        cancelled = [
            item for item in outcomes
            if not item["success"]
            and "cancelled by user" in str(item.get("error", "")).lower()
        ]
        failed = [
            item for item in outcomes
            if not item["success"] and item not in cancelled and item not in skipped
        ]
        summary = (
            f"Completed: {len(succeeded)}\n"
            f"Skipped (channel rules/review gate): {len(skipped)}\n"
            f"Cancelled: {len(cancelled)}\n"
            f"Failed: {len(failed)}"
        )
        if skipped:
            summary += (
                "\n\nSkipped jobs (their schedules remain pending):\n"
                + "\n".join(
                    f"Job {item['job_id']}: {item.get('error', 'Blocked by a rule.')}"
                    for item in skipped
                )
            )
        if cancelled:
            summary += (
                "\n\nCancelled uploads retain their resumable sessions "
                "for recovery."
            )
        if failed:
            summary += "\n\n" + "\n".join(
                f"Job {item['job_id']}: {item['error']}" for item in failed
            )
            QMessageBox.warning(self, "Queue processing finished", summary)
        elif cancelled or skipped:
            QMessageBox.information(self, "Queue processing stopped", summary)
        else:
            QMessageBox.information(self, "Queue processing finished", summary)

    def cancel_queue_processing(self):
        if self.queue_worker is None:
            return
        self.cancel_queue_upload_button.setEnabled(False)
        self.queue_status_label.setText(
            "Cancellation requested. Waiting for the active upload chunk..."
        )
        self.queue_worker.cancel()

    def queue_worker_finished(self):
        self.cancel_queue_upload_button.setEnabled(False)
        self.queue_worker = None
        self.queue_status_label.setText("Queue processing finished.")

    def refresh_schedules(self):
        try:
            repository = ScheduledPublicationRepository(self.database.db_path)
            schedules = repository.list_all()
            self.schedule_table.setRowCount(len(schedules))
            for row_index, schedule in enumerate(schedules):
                values = [
                    str(schedule["schedule_id"]),
                    str(schedule["queue_job_id"]),
                    str(schedule["publish_at_utc"]),
                    str(schedule["timezone_name"]),
                    str(schedule["status"]),
                ]
                for column_index, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.schedule_table.setItem(row_index, column_index, item)
        except Exception as error:
            print(f"Could not refresh scheduled publications: {error}")

    def cancel_selected_schedule(self):
        selected_rows = self.schedule_table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.warning(
                self,
                "Select a schedule",
                "Select a pending schedule to cancel.",
            )
            return
        row = selected_rows[0].row()
        schedule_id_item = self.schedule_table.item(row, 0)
        status_item = self.schedule_table.item(row, 4)
        if schedule_id_item is None or status_item is None:
            return
        if status_item.text() != "pending":
            QMessageBox.warning(
                self,
                "Schedule is not pending",
                "Only pending schedules can be cancelled.",
            )
            return
        repository = ScheduledPublicationRepository(self.database.db_path)
        try:
            repository.set_status(int(schedule_id_item.text()), "cancelled")
            self.refresh_schedules()
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could not cancel schedule",
                str(error),
            )

    def schedule_selected_job(self):
        selected_rows = self.queue_table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.warning(
                self, "Select a queue job",
                "Select a queued job before scheduling publication.",
            )
            return

        row = selected_rows[0].row()
        job_id_item = self.queue_table.item(row, 0)
        status_item = self.queue_table.item(row, 3)
        if job_id_item is None or status_item is None:
            return
        if status_item.text() != "queued":
            QMessageBox.warning(
                self, "Job is not queued",
                "Only jobs with queued status can be scheduled.",
            )
            return
        job_id = int(job_id_item.text())
        job = self.database.get_queue_job(job_id)
        if job and job.get("channel_id"):
            managed_channel = ChannelRegistry(
                self.database.db_path
            ).get_by_youtube_channel_id(job["channel_id"])
            if (
                managed_channel is not None
                and not managed_channel.rules.scheduling_enabled
            ):
                QMessageBox.warning(
                    self,
                    "Scheduling disabled for channel",
                    "This channel's saved rules disable scheduled publication. "
                    "Immediate uploads remain available.",
                )
                return
        if job.get("monetization_review_status", "pending") not in {"cleared", "approved"}:
            QMessageBox.warning(
                self,
                "Monetization review required",
                "Complete the monetization review before scheduling this video.",
            )
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Schedule Publication")
        form = QFormLayout(dialog)

        publish_date = QDateEdit()
        publish_date.setCalendarPopup(True)
        publish_date.setDate(QDate.currentDate())
        publish_time = QTimeEdit()
        publish_time.setDisplayFormat("HH:mm")
        publish_time.setTime(QTime.currentTime())
        timezone_input = QLineEdit("UTC")
        random_checkbox = QCheckBox("Choose a random time within an hour window")
        start_hour = QSpinBox()
        start_hour.setRange(0, 23)
        start_hour.setValue(9)
        end_hour = QSpinBox()
        end_hour.setRange(0, 23)
        end_hour.setValue(17)

        form.addRow("Publication date", publish_date)
        form.addRow("Publication time", publish_time)
        form.addRow("IANA timezone", timezone_input)
        form.addRow(random_checkbox)
        form.addRow("Random window start hour", start_hour)
        form.addRow("Random window end hour", end_hour)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        try:
            zone_name = timezone_input.text().strip()
            zone = ZoneInfo(zone_name)
            selected_date = publish_date.date().toPython()
            if random_checkbox.isChecked():
                planned_time = SchedulePlanner().random_publish_time(
                    selected_date,
                    zone_name,
                    start_hour.value(),
                    end_hour.value(),
                )
            else:
                selected_clock = publish_time.time().toPython()
                planned_time = datetime.combine(
                    selected_date,
                    selected_clock,
                    tzinfo=zone,
                )

            if planned_time <= datetime.now(zone):
                raise ValueError("Publication time must be in the future.")

            repository = ScheduledPublicationRepository(self.database.db_path)
            repository.schedule(
                int(job_id_item.text()),
                planned_time,
                zone_name,
            )
            self.refresh_schedules()
            QMessageBox.information(
                self,
                "Publication scheduled",
                f"Job {job_id_item.text()} scheduled for "
                f"{planned_time.isoformat()}.",
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could not schedule publication",
                str(error),
            )

    def create_history_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(15)

        header_layout = QHBoxLayout()

        title = QLabel("Upload History")
        title.setObjectName("PageTitle")

        refresh_button = QPushButton("Refresh")
        refresh_button.clicked.connect(self.refresh_history)
        copy_button = QPushButton("Copy History")
        copy_button.clicked.connect(
            lambda: self.copy_table_to_clipboard(self.history_table, "History")
        )
        export_button = QPushButton("Export History CSV")
        export_button.clicked.connect(
            lambda: self.export_table_csv(self.history_table, "youtube_manager_history.csv")
        )
        import_button = QPushButton("Import Queue + History JSON")
        import_button.clicked.connect(self.import_main_data)

        header_layout.addWidget(title)
        header_layout.addStretch()
        header_layout.addWidget(copy_button)
        header_layout.addWidget(export_button)
        header_layout.addWidget(import_button)
        header_layout.addWidget(refresh_button)
        layout.addLayout(header_layout)

        description = QLabel(
            "A record of videos submitted through YouTube Manager AI."
        )
        description.setStyleSheet("color: #999999;")
        layout.addWidget(description)

        self.history_table = QTableWidget()
        self.history_table.setColumnCount(10)

        self.history_table.setHorizontalHeaderLabels([
            "ID",
            "Video Title",
            "Category",
            "Status",
            "Progress",
            "Privacy",
            "Channel ID",
            "Date",
            "YouTube Video ID",
            "YouTube Link",
        ])

        self.history_table.setAlternatingRowColors(True)
        self.history_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.history_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.history_table.setWordWrap(False)

        header = self.history_table.horizontalHeader()
        header.setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        header.setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )

        layout.addWidget(self.history_table)
        return page

    def create_settings_page(self):
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_content = QWidget()
        layout = QVBoxLayout(scroll_content)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(18)

        title = QLabel("Settings")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subtitle = QLabel("YouTube account configuration")
        subtitle.setStyleSheet("color: #999999;")
        layout.addWidget(subtitle)

        account_card = QFrame()
        account_card.setObjectName("SettingsCard")

        card_layout = QVBoxLayout(account_card)
        card_layout.setContentsMargins(22, 22, 22, 22)
        card_layout.setSpacing(15)

        account_title = QLabel("YouTube Account")
        account_title.setStyleSheet(
            "font-size: 16pt; font-weight: bold;"
        )
        card_layout.addWidget(account_title)

        self.token_status_label = QLabel("OAuth token: Checking...")
        self.token_status_label.setObjectName("SettingValue")
        card_layout.addWidget(self.token_status_label)

        self.connection_status_label = QLabel(
            "Connection: Not tested"
        )
        self.connection_status_label.setObjectName("SettingValue")
        card_layout.addWidget(self.connection_status_label)

        self.channel_name_label = QLabel(
            "Channel name: Not available"
        )
        self.channel_name_label.setObjectName("SettingValue")
        card_layout.addWidget(self.channel_name_label)

        self.channel_id_label = QLabel(
            "Channel ID: Not available"
        )
        self.channel_id_label.setObjectName("SettingValue")
        card_layout.addWidget(self.channel_id_label)

        self.connect_button = QPushButton(
            "Test YouTube Connection"
        )
        self.connect_button.setObjectName("ConnectButton")
        self.connect_button.clicked.connect(
            self.connect_youtube_account
        )
        card_layout.addWidget(self.connect_button)

        layout.addWidget(account_card)

        channels_card = QFrame()
        channels_card.setObjectName("SettingsCard")
        channels_layout = QVBoxLayout(channels_card)
        channels_layout.setContentsMargins(22, 22, 22, 22)
        channels_layout.setSpacing(12)

        channels_title = QLabel("YouTube Channel Profiles")
        channels_title.setStyleSheet("font-size: 16pt; font-weight: bold;")
        channels_layout.addWidget(channels_title)

        channels_description = QLabel(
            "Connect multiple YouTube channels. Each channel keeps its own "
            "OAuth token file, and queue jobs remember which channel they use."
        )
        channels_description.setWordWrap(True)
        channels_description.setStyleSheet("color: #999999;")
        channels_layout.addWidget(channels_description)

        self.channel_profiles_table = QTableWidget()
        self.channel_profiles_table.setColumnCount(5)
        self.channel_profiles_table.setHorizontalHeaderLabels([
            "Channel Name", "YouTube Channel ID", "Status",
            "YouTube Test", "Cloud Test",
        ])
        self.channel_profiles_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.channel_profiles_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.channel_profiles_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.channel_profiles_table.setMaximumHeight(170)
        channels_layout.addWidget(self.channel_profiles_table)

        channel_actions = QHBoxLayout()
        register_current_button = QPushButton("Register Current Account")
        register_current_button.clicked.connect(
            self.register_current_youtube_channel
        )
        self.add_channel_button = QPushButton("Authorize Another Channel")
        self.add_channel_button.setObjectName("PrimaryButton")
        self.add_channel_button.clicked.connect(self.add_youtube_channel)
        self.test_selected_channel_button = QPushButton(
            "Test Selected (YouTube + Cloud)"
        )
        self.test_selected_channel_button.clicked.connect(
            self.test_selected_channel_connections
        )
        self.test_all_channels_button = QPushButton("Test All Channels")
        self.test_all_channels_button.setObjectName("PrimaryButton")
        self.test_all_channels_button.clicked.connect(
            self.test_all_channel_connections
        )
        channel_actions.addWidget(register_current_button)
        channel_actions.addWidget(self.add_channel_button)
        channel_actions.addWidget(self.test_selected_channel_button)
        channel_actions.addWidget(self.test_all_channels_button)
        channels_layout.addLayout(channel_actions)

        self.channel_profiles_status = QLabel("No channel profiles registered.")
        self.channel_profiles_status.setWordWrap(True)
        self.channel_profiles_status.setStyleSheet("color: #aaaaaa;")
        channels_layout.addWidget(self.channel_profiles_status)

        layout.addWidget(channels_card)

        storage_card = QFrame()
        storage_card.setObjectName("SettingsCard")
        storage_layout = QVBoxLayout(storage_card)
        storage_layout.setContentsMargins(22, 22, 22, 22)
        storage_layout.setSpacing(12)

        storage_title = QLabel("Cloud Object Storage")
        storage_title.setStyleSheet("font-size: 16pt; font-weight: bold;")
        storage_layout.addWidget(storage_title)

        storage_description = QLabel(
            "Configure Oracle Cloud, Cloudflare R2, Google Cloud Storage "
            "(S3 interoperability), or Backblaze B2. Access credentials are "
            "stored in the Windows credential store. Backup uploads happen only "
            "when you explicitly press the upload button."
        )
        storage_description.setWordWrap(True)
        storage_description.setStyleSheet("color: #999999;")
        storage_layout.addWidget(storage_description)

        self.storage_provider_combo = QComboBox()
        self.storage_provider_combo.addItem("Oracle Cloud", "oracle_cloud")
        self.storage_provider_combo.addItem("Cloudflare R2", "cloudflare_r2")
        self.storage_provider_combo.addItem("Google Cloud Storage", "google_cloud")
        self.storage_provider_combo.addItem("Backblaze B2", "backblaze_b2")
        self.storage_provider_combo.currentIndexChanged.connect(
            self.load_storage_settings
        )
        storage_layout.addWidget(self.storage_provider_combo)

        self.storage_endpoint_input = QLineEdit()
        self.storage_endpoint_input.setPlaceholderText("https://your-provider-endpoint")
        storage_layout.addWidget(self.storage_endpoint_input)

        self.storage_region_input = QLineEdit("auto")
        self.storage_region_input.setPlaceholderText("Region")
        storage_layout.addWidget(self.storage_region_input)

        self.storage_bucket_input = QLineEdit()
        self.storage_bucket_input.setPlaceholderText("Bucket name")
        storage_layout.addWidget(self.storage_bucket_input)

        self.storage_prefix_input = QLineEdit("youtube-manager")
        self.storage_prefix_input.setPlaceholderText("Object key prefix (optional)")
        storage_layout.addWidget(self.storage_prefix_input)

        self.storage_access_key_input = QLineEdit()
        self.storage_access_key_input.setPlaceholderText("Access key (stored securely)")
        storage_layout.addWidget(self.storage_access_key_input)

        self.storage_secret_key_input = QLineEdit()
        self.storage_secret_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.storage_secret_key_input.setPlaceholderText("Secret key (stored securely)")
        storage_layout.addWidget(self.storage_secret_key_input)

        storage_actions = QHBoxLayout()
        storage_save_button = QPushButton("Save Storage Settings")
        storage_save_button.clicked.connect(self.save_storage_settings)
        storage_test_button = QPushButton("Test Connection")
        storage_test_button.clicked.connect(self.test_storage_connection)
        storage_backup_button = QPushButton("Create Backup and Upload")
        storage_backup_button.setObjectName("PrimaryButton")
        storage_backup_button.clicked.connect(self.backup_and_upload_to_cloud)
        storage_actions.addWidget(storage_save_button)
        storage_actions.addWidget(storage_test_button)
        storage_actions.addWidget(storage_backup_button)
        storage_layout.addLayout(storage_actions)

        self.storage_status_label = QLabel("Cloud storage: Not configured")
        self.storage_status_label.setWordWrap(True)
        self.storage_status_label.setStyleSheet("color: #aaaaaa;")
        storage_layout.addWidget(self.storage_status_label)

        layout.addWidget(storage_card)
        self.load_storage_settings()

        data_card = QFrame()
        data_card.setObjectName("SettingsCard")
        data_layout = QVBoxLayout(data_card)
        data_layout.setContentsMargins(22, 22, 22, 22)
        data_layout.setSpacing(12)

        data_title = QLabel("Data Backup and Export")
        data_title.setStyleSheet("font-size: 16pt; font-weight: bold;")
        data_layout.addWidget(data_title)

        data_description = QLabel(
            "Create a verified local database backup or export upload history "
            "and queue records as portable JSON. OAuth tokens and resumable "
            "session secrets are excluded."
        )
        data_description.setWordWrap(True)
        data_description.setStyleSheet("color: #999999;")
        data_layout.addWidget(data_description)

        backup_button = QPushButton("Create Verified Database Backup")
        backup_button.setObjectName("PrimaryButton")
        backup_button.clicked.connect(self.create_database_backup)
        data_layout.addWidget(backup_button)

        export_button = QPushButton("Export Main Data to JSON")
        export_button.setObjectName("PrimaryButton")
        export_button.clicked.connect(self.export_main_data)
        data_layout.addWidget(export_button)

        import_button = QPushButton("Import Main Data from JSON")
        import_button.setObjectName("PrimaryButton")
        import_button.clicked.connect(self.import_main_data)
        data_layout.addWidget(import_button)

        layout.addWidget(data_card)

        github_card = QFrame()
        github_card.setObjectName("SettingsCard")
        github_layout = QVBoxLayout(github_card)
        github_layout.setContentsMargins(22, 22, 22, 22)
        github_layout.setSpacing(12)

        github_title = QLabel("Private GitHub Data Sync")
        github_title.setStyleSheet("font-size: 16pt; font-weight: bold;")
        github_layout.addWidget(github_title)

        github_description = QLabel(
            "Store the sanitized main-data export in a private GitHub repository. "
            "The application refuses to sync with public repositories. "
            "Your GitHub token is stored in the Windows credential store."
        )
        github_description.setWordWrap(True)
        github_description.setStyleSheet("color: #999999;")
        github_layout.addWidget(github_description)

        self.github_repo_input = QLineEdit(
            "ehsanmousavi12-droid/YouTubeManagerAI"
        )
        self.github_repo_input.setPlaceholderText("owner/repository")
        github_layout.addWidget(self.github_repo_input)

        github_actions = QHBoxLayout()
        github_token_button = QPushButton("Save GitHub Token")
        github_token_button.clicked.connect(self.save_github_token)
        github_export_button = QPushButton("Export to GitHub")
        github_export_button.setObjectName("PrimaryButton")
        github_export_button.clicked.connect(self.export_to_github)
        github_import_button = QPushButton("Import from GitHub")
        github_import_button.clicked.connect(self.import_from_github)
        github_actions.addWidget(github_token_button)
        github_actions.addWidget(github_export_button)
        github_actions.addWidget(github_import_button)
        github_layout.addLayout(github_actions)

        self.github_status_label = QLabel("GitHub sync: Not configured")
        self.github_status_label.setWordWrap(True)
        self.github_status_label.setStyleSheet("color: #aaaaaa;")
        github_layout.addWidget(self.github_status_label)

        layout.addWidget(github_card)
        layout.addStretch()
        scroll_area.setWidget(scroll_content)
        page_layout.addWidget(scroll_area)
        return page


    def create_channel_workspaces_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(16)

        title = QLabel("Channel Workspaces")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        description = QLabel(
            "Manage each YouTube channel as an independent workspace. "
            "Assign its content category, local folder, and persistent cloud "
            "storage destination. Cloud credentials are kept in Windows "
            "Credential Manager. Automatic cloud sync is opt-in and only "
            "Guardian-cleared or explicitly approved media is eligible."
        )
        description.setWordWrap(True)
        description.setStyleSheet("color: #999999;")
        layout.addWidget(description)

        self.channel_workspace_table = QTableWidget()
        self.channel_workspace_table.setColumnCount(5)
        self.channel_workspace_table.setHorizontalHeaderLabels([
            "Channel", "Category", "Cloud Provider", "Bucket / Container",
            "Workspace Status",
        ])
        self.channel_workspace_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.channel_workspace_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.channel_workspace_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.channel_workspace_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.channel_workspace_table.setMinimumHeight(190)
        self.channel_workspace_table.itemSelectionChanged.connect(
            self.load_selected_channel_workspace
        )
        layout.addWidget(self.channel_workspace_table)

        editor = QFrame()
        editor.setObjectName("SettingsCard")
        editor_layout = QVBoxLayout(editor)
        editor_layout.setContentsMargins(20, 18, 20, 18)
        editor_layout.setSpacing(10)

        editor_title = QLabel("Workspace Configuration")
        editor_title.setStyleSheet("font-size: 15pt; font-weight: bold;")
        editor_layout.addWidget(editor_title)

        form = QFormLayout()
        self.workspace_category_combo = QComboBox()
        self.workspace_category_combo.addItem("Uncategorized", "uncategorized")
        for category_key, category_label in CHANNEL_CATEGORY_PRESETS:
            self.workspace_category_combo.addItem(category_label, category_key)
        form.addRow("Content category", self.workspace_category_combo)

        self.channel_rules_format_combo = QComboBox()
        self.channel_rules_format_combo.addItem("Shorts and long-form", "both")
        self.channel_rules_format_combo.addItem("Shorts only", "shorts")
        self.channel_rules_format_combo.addItem("Long-form only", "long_form")
        form.addRow("Allowed content format", self.channel_rules_format_combo)

        self.channel_rules_duplicates_checkbox = QCheckBox(
            "Reject duplicate media"
        )
        self.channel_rules_duplicates_checkbox.setChecked(True)
        form.addRow("Duplicate policy", self.channel_rules_duplicates_checkbox)

        self.channel_rules_monetization_checkbox = QCheckBox(
            "Require monetization review before upload"
        )
        self.channel_rules_monetization_checkbox.setChecked(True)
        form.addRow("Monetization gate", self.channel_rules_monetization_checkbox)

        self.channel_rules_subtitles_checkbox = QCheckBox(
            "Require subtitles"
        )
        form.addRow("Subtitle policy", self.channel_rules_subtitles_checkbox)

        self.channel_rules_scheduling_checkbox = QCheckBox(
            "Allow scheduling"
        )
        self.channel_rules_scheduling_checkbox.setChecked(True)
        form.addRow("Scheduling policy", self.channel_rules_scheduling_checkbox)

        self.workspace_directory_input = QLineEdit()
        self.workspace_directory_input.setPlaceholderText(
            "Local folder for this channel's working files"
        )
        form.addRow("Workspace folder", self.workspace_directory_input)

        self.workspace_provider_combo = QComboBox()
        self.workspace_provider_combo.addItem("Not assigned", None)
        self.workspace_provider_combo.addItem("Oracle Cloud", "oracle_cloud")
        self.workspace_provider_combo.addItem("Cloudflare R2", "cloudflare_r2")
        self.workspace_provider_combo.addItem(
            "Google Cloud Storage", "google_cloud"
        )
        self.workspace_provider_combo.addItem("Backblaze B2", "backblaze_b2")
        form.addRow("Cloud provider", self.workspace_provider_combo)

        self.workspace_bucket_input = QLineEdit()
        self.workspace_bucket_input.setPlaceholderText("Bucket or container name")
        form.addRow("Bucket / container", self.workspace_bucket_input)

        self.workspace_prefix_input = QLineEdit()
        self.workspace_prefix_input.setPlaceholderText(
            "Optional object prefix, e.g. videos/source"
        )
        form.addRow("Storage prefix", self.workspace_prefix_input)

        self.workspace_auto_sync_checkbox = QCheckBox(
            "Automatically sync Guardian-cleared/approved library media to cloud"
        )
        self.workspace_auto_sync_checkbox.setChecked(False)
        form.addRow("Cloud synchronization", self.workspace_auto_sync_checkbox)

        self.workspace_endpoint_input = QLineEdit()
        self.workspace_endpoint_input.setPlaceholderText(
            "https://object-storage.example.com"
        )
        form.addRow("Cloud endpoint (HTTPS)", self.workspace_endpoint_input)

        self.workspace_region_input = QLineEdit("auto")
        form.addRow("Cloud region", self.workspace_region_input)

        self.workspace_access_key_input = QLineEdit()
        self.workspace_access_key_input.setPlaceholderText(
            "Leave blank to keep saved credentials"
        )
        form.addRow("Cloud access key", self.workspace_access_key_input)

        self.workspace_secret_key_input = QLineEdit()
        self.workspace_secret_key_input.setEchoMode(
            QLineEdit.EchoMode.Password
        )
        self.workspace_secret_key_input.setPlaceholderText(
            "Leave blank to keep saved credentials"
        )
        form.addRow("Cloud secret key", self.workspace_secret_key_input)

        self.workspace_credential_ref_input = QLineEdit()
        self.workspace_credential_ref_input.setReadOnly(True)
        self.workspace_credential_ref_input.setPlaceholderText(
            "Managed automatically in Windows Credential Manager"
        )
        form.addRow("Credential reference", self.workspace_credential_ref_input)

        editor_layout.addLayout(form)

        actions = QHBoxLayout()
        self.save_workspace_button = QPushButton("Save Workspace")
        self.save_workspace_button.setObjectName("PrimaryButton")
        self.save_workspace_button.clicked.connect(
            self.save_selected_channel_workspace
        )
        actions.addWidget(self.save_workspace_button)
        actions.addStretch()
        editor_layout.addLayout(actions)

        self.channel_workspace_status = QLabel(
            "Select a channel to configure its workspace."
        )
        self.channel_workspace_status.setWordWrap(True)
        self.channel_workspace_status.setStyleSheet("color: #aaaaaa;")
        editor_layout.addWidget(self.channel_workspace_status)

        layout.addWidget(editor)
        layout.addStretch()
        return page

    def refresh_channel_workspaces(self):
        if not hasattr(self, "channel_workspace_table"):
            return

        profiles = ChannelProfileRegistry(
            self.database.db_path
        ).list_profiles(enabled_only=False)
        registry = ChannelWorkspaceRegistry(self.database.db_path)
        data_root = get_data_directory()

        self.channel_workspace_table.blockSignals(True)
        self.channel_workspace_table.setRowCount(len(profiles))
        for row, profile in enumerate(profiles):
            default_directory = (
                data_root / "channels" / profile.youtube_channel_id / "workspace"
            )
            workspace = registry.ensure_workspace(
                profile.profile_id,
                workspace_dir=default_directory,
            )
            provider = workspace.storage_provider_key or "Not assigned"
            bucket = workspace.storage_bucket or "—"
            status = (
                "Configured"
                if workspace.storage_provider_key and workspace.storage_bucket
                else "Needs setup"
            )
            channel_item = QTableWidgetItem(profile.display_name)
            channel_item.setData(Qt.ItemDataRole.UserRole, profile.profile_id)
            values = [
                channel_item,
                QTableWidgetItem(workspace.category_label),
                QTableWidgetItem(provider),
                QTableWidgetItem(bucket),
                QTableWidgetItem(status),
            ]
            for column, item in enumerate(values):
                self.channel_workspace_table.setItem(row, column, item)
        self.channel_workspace_table.blockSignals(False)

        if profiles and self.channel_workspace_table.currentRow() < 0:
            self.channel_workspace_table.selectRow(0)
        elif not profiles:
            self.channel_workspace_status.setText(
                "No channel profiles are registered yet. Connect a YouTube "
                "channel in Settings first."
            )

    def load_selected_channel_workspace(self):
        row = self.channel_workspace_table.currentRow()
        if row < 0:
            return
        channel_item = self.channel_workspace_table.item(row, 0)
        if channel_item is None:
            return
        profile_id = channel_item.data(Qt.ItemDataRole.UserRole)
        if profile_id is None:
            return

        registry = ChannelWorkspaceRegistry(self.database.db_path)
        workspace = registry.get_workspace(int(profile_id))
        if workspace is None:
            return

        managed_channel = ChannelRegistry(self.database.db_path).get_channel(
            int(profile_id)
        )
        rules = managed_channel.rules if managed_channel is not None else None
        if rules is not None:
            format_index = self.channel_rules_format_combo.findData(
                rules.content_format
            )
            if format_index >= 0:
                self.channel_rules_format_combo.setCurrentIndex(format_index)
            self.channel_rules_duplicates_checkbox.setChecked(
                rules.reject_duplicates
            )
            self.channel_rules_monetization_checkbox.setChecked(
                rules.require_monetization_review
            )
            self.channel_rules_subtitles_checkbox.setChecked(
                rules.require_subtitles
            )
            self.channel_rules_scheduling_checkbox.setChecked(
                rules.scheduling_enabled
            )

        category_index = self.workspace_category_combo.findData(
            workspace.category_key
        )
        if category_index >= 0:
            self.workspace_category_combo.setCurrentIndex(category_index)
        self.workspace_directory_input.setText(workspace.workspace_dir)

        provider_index = self.workspace_provider_combo.findData(
            workspace.storage_provider_key
        )
        self.workspace_provider_combo.setCurrentIndex(
            provider_index if provider_index >= 0 else 0
        )
        self.workspace_bucket_input.setText(workspace.storage_bucket or "")
        self.workspace_prefix_input.setText(workspace.storage_prefix)
        self.workspace_auto_sync_checkbox.setChecked(workspace.auto_sync_enabled)
        self.workspace_credential_ref_input.setText(
            workspace.storage_credential_ref or ""
        )
        service_name = (
            f"YouTubeManagerAI.ChannelStorage.{int(profile_id)}"
        )
        saved_config = keyring.get_password(service_name, "config")
        config_data = json.loads(saved_config) if saved_config else {}
        self.workspace_endpoint_input.setText(
            config_data.get("endpoint_url", "")
        )
        self.workspace_region_input.setText(
            config_data.get("region", "auto")
        )
        self.workspace_access_key_input.clear()
        self.workspace_secret_key_input.clear()
        self.channel_workspace_status.setText(
            f"Editing workspace for {channel_item.text()}. "
            "Cloud credentials are stored securely in Windows Credential Manager."
        )

    def save_selected_channel_workspace(self):
        row = self.channel_workspace_table.currentRow()
        if row < 0:
            QMessageBox.warning(
                self,
                "No channel selected",
                "Select a channel before saving its workspace.",
            )
            return
        channel_item = self.channel_workspace_table.item(row, 0)
        if channel_item is None:
            return
        profile_id = channel_item.data(Qt.ItemDataRole.UserRole)
        if profile_id is None:
            return

        try:
            provider_key = self.workspace_provider_combo.currentData()
            service_name = (
                f"YouTubeManagerAI.ChannelStorage.{int(profile_id)}"
            )
            saved_text = keyring.get_password(service_name, "config")
            cloud_config = json.loads(saved_text) if saved_text else {}
            new_access_key = self.workspace_access_key_input.text().strip()
            new_secret_key = self.workspace_secret_key_input.text().strip()
            if bool(new_access_key) != bool(new_secret_key):
                raise ValueError(
                    "Enter both cloud access key and secret key, or leave both blank."
                )
            if new_access_key and new_secret_key:
                cloud_config["access_key"] = new_access_key
                cloud_config["secret_key"] = new_secret_key
            cloud_config["provider_key"] = provider_key
            cloud_config["endpoint_url"] = (
                self.workspace_endpoint_input.text().strip()
            )
            cloud_config["region"] = (
                self.workspace_region_input.text().strip()
            )
            has_credentials = bool(
                cloud_config.get("access_key")
                and cloud_config.get("secret_key")
                and cloud_config.get("endpoint_url")
                and cloud_config.get("region")
            )
            if provider_key and has_credentials:
                keyring.set_password(
                    service_name,
                    "config",
                    json.dumps(cloud_config),
                )
                credential_ref = f"channel-storage:{int(profile_id)}"
            else:
                credential_ref = None
            if self.workspace_auto_sync_checkbox.isChecked():
                if not provider_key or not self.workspace_bucket_input.text().strip():
                    raise ValueError(
                        "Automatic cloud sync requires a configured provider and bucket."
                    )
                if not has_credentials:
                    raise ValueError(
                        "Automatic cloud sync requires saved endpoint and credentials."
                    )

            workspace = ChannelWorkspaceRegistry(
                self.database.db_path
            ).update_workspace(
                int(profile_id),
                category_key=self.workspace_category_combo.currentData(),
                workspace_dir=self.workspace_directory_input.text(),
                storage_provider_key=provider_key,
                storage_bucket=self.workspace_bucket_input.text(),
                storage_prefix=self.workspace_prefix_input.text(),
                storage_credential_ref=credential_ref,
                auto_sync_enabled=self.workspace_auto_sync_checkbox.isChecked(),
            )
            rules = ChannelRegistry(self.database.db_path).update_rules(
                int(profile_id),
                {
                    "content_format": self.channel_rules_format_combo.currentData(),
                    "reject_duplicates": self.channel_rules_duplicates_checkbox.isChecked(),
                    "require_monetization_review": (
                        self.channel_rules_monetization_checkbox.isChecked()
                    ),
                    "require_subtitles": (
                        self.channel_rules_subtitles_checkbox.isChecked()
                    ),
                    "scheduling_enabled": (
                        self.channel_rules_scheduling_checkbox.isChecked()
                    ),
                },
            ).rules
            self.refresh_channel_workspaces()
            self.channel_workspace_status.setText(
                f"Workspace saved. Category: {workspace.category_label}. "
                f"Rules: {rules.content_format}; "
                f"duplicate rejection {'on' if rules.reject_duplicates else 'off'}; "
                f"monetization review {'required' if rules.require_monetization_review else 'not required'}. "
                + (
                    "Cloud credentials saved in Windows Credential Manager."
                    if workspace.storage_credential_ref
                    else "Cloud credentials are not configured yet."
                )
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could not save channel workspace",
                str(error),
            )

    def refresh_channel_profiles(self):
        try:
            profiles = ChannelProfileRegistry(
                self.database.db_path
            ).list_profiles(enabled_only=False)
            enabled_profiles = [profile for profile in profiles if profile.enabled]
            self.channel_combo.blockSignals(True)
            self.channel_combo.clear()
            self.channel_combo.addItem("Current authorized account", None)
            for profile in enabled_profiles:
                self.channel_combo.addItem(
                    profile.display_name,
                    profile.youtube_channel_id,
                )
            self.channel_combo.blockSignals(False)

            self.channel_profiles_table.setRowCount(len(profiles))
            for row, profile in enumerate(profiles):
                test_result = self.channel_test_results.get(
                    profile.profile_id, {}
                )
                values = [
                    profile.display_name,
                    profile.youtube_channel_id,
                    "Enabled" if profile.enabled else "Disabled",
                    test_result.get("youtube", "Not tested"),
                    test_result.get("cloud", "Not tested"),
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if column == 0:
                        item.setData(
                            Qt.ItemDataRole.UserRole, profile.profile_id
                        )
                    self.channel_profiles_table.setItem(row, column, item)
            self.channel_profiles_status.setText(
                f"{len(profiles)} channel profile(s) connected."
            )
            self.refresh_channel_workspaces()
            if hasattr(self, "channel_library_page"):
                self.channel_library_page.refresh_profiles()
        except Exception as error:
            if hasattr(self, "channel_profiles_status"):
                self.channel_profiles_status.setText(
                    f"Could not load channel profiles: {error}"
                )

    def test_selected_channel_connections(self):
        selected = self.channel_profiles_table.selectionModel().selectedRows()
        if not selected:
            QMessageBox.warning(
                self, "Select a channel",
                "Select a channel profile to test its YouTube and cloud connections."
            )
            return
        row = selected[0].row()
        item = self.channel_profiles_table.item(row, 0)
        if item is None:
            return
        profile_id = item.data(Qt.ItemDataRole.UserRole)
        profiles = ChannelProfileRegistry(
            self.database.db_path
        ).list_profiles(enabled_only=False)
        selected_profiles = [
            profile for profile in profiles
            if profile.profile_id == profile_id
        ]
        self._start_channel_connection_tests(selected_profiles)

    def test_all_channel_connections(self):
        profiles = ChannelProfileRegistry(
            self.database.db_path
        ).list_profiles(enabled_only=True)
        if not profiles:
            QMessageBox.information(
                self, "No channels",
                "There are no enabled YouTube channel profiles to test."
            )
            return
        self._start_channel_connection_tests(profiles)

    def _start_channel_connection_tests(self, profiles):
        if self.channel_test_worker is not None:
            QMessageBox.warning(
                self, "Tests already running",
                "Wait for the current channel connection tests to finish."
            )
            return
        if not profiles:
            return
        self.test_selected_channel_button.setEnabled(False)
        self.test_all_channels_button.setEnabled(False)
        self.channel_profiles_status.setText(
            f"Testing YouTube and cloud connections for {len(profiles)} channel(s)..."
        )
        self.channel_test_worker = ChannelConnectionTestWorker(
            self.database.db_path, profiles
        )
        self.channel_test_worker.results_ready.connect(
            self.handle_channel_connection_test_results
        )
        self.channel_test_worker.finished.connect(
            self.channel_connection_test_worker_finished
        )
        self.channel_test_worker.start()

    def handle_channel_connection_test_results(self, results):
        self.channel_test_results.update(results)
        self.refresh_channel_profiles()
        lines = []
        for result in results.values():
            lines.append(
                f"{result['display_name']}: YouTube — {result['youtube']}; "
                f"Cloud — {result['cloud']}"
            )
        self.channel_profiles_status.setText("\n".join(lines))

    def channel_connection_test_worker_finished(self):
        self.test_selected_channel_button.setEnabled(True)
        self.test_all_channels_button.setEnabled(True)
        self.channel_test_worker = None

    def register_current_youtube_channel(self):
        try:
            profile = YouTubeChannelManager(
                self.database.db_path
            ).register_current_channel()
            self.refresh_channel_profiles()
            QMessageBox.information(
                self,
                "Channel registered",
                f"{profile.display_name} was added to channel profiles.",
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could not register current channel",
                str(error),
            )

    def add_youtube_channel(self):
        if self.channel_worker is not None:
            QMessageBox.warning(
                self,
                "Authorization in progress",
                "A YouTube channel authorization is already running.",
            )
            return
        self.add_channel_button.setEnabled(False)
        self.channel_profiles_status.setText(
            "Complete Google authorization in the browser window..."
        )
        self.channel_worker = ChannelAuthorizationWorker(
            self.database.db_path
        )
        self.channel_worker.authorized.connect(
            self.handle_channel_authorized
        )
        self.channel_worker.failed.connect(
            self.handle_channel_authorization_failure
        )
        self.channel_worker.finished.connect(
            self.channel_authorization_worker_finished
        )
        self.channel_worker.start()

    def handle_channel_authorized(self, profile):
        self.refresh_channel_profiles()
        QMessageBox.information(
            self,
            "YouTube channel connected",
            f"{profile.display_name} has been authorized and registered.",
        )

    def handle_channel_authorization_failure(self, error):
        self.channel_profiles_status.setText(
            f"Channel authorization failed: {error}"
        )
        QMessageBox.critical(
            self,
            "YouTube channel authorization failed",
            error,
        )

    def channel_authorization_worker_finished(self):
        self.add_channel_button.setEnabled(True)
        self.channel_worker = None

    def _storage_settings(self):
        return QSettings("YouTubeManagerAI", "YouTubeManagerAI")

    def load_storage_settings(self):
        if not all(hasattr(self, name) for name in (
            "storage_provider_combo", "storage_endpoint_input",
            "storage_region_input", "storage_bucket_input",
            "storage_prefix_input", "storage_access_key_input",
            "storage_secret_key_input",
        )):
            return
        provider = self.storage_provider_combo.currentData()
        settings = self._storage_settings()
        prefix = f"cloud_storage/{provider}/"
        self.storage_endpoint_input.setText(
            settings.value(prefix + "endpoint", "")
        )
        self.storage_region_input.setText(
            settings.value(prefix + "region", "auto")
        )
        self.storage_bucket_input.setText(
            settings.value(prefix + "bucket", "")
        )
        self.storage_prefix_input.setText(
            settings.value(prefix + "prefix", "youtube-manager")
        )
        self.storage_access_key_input.clear()
        self.storage_secret_key_input.clear()

    def save_storage_settings(self):
        provider = self.storage_provider_combo.currentData()
        service_name = f"YouTubeManagerAI.Storage.{provider}"
        access_key = self.storage_access_key_input.text().strip()
        secret_key = self.storage_secret_key_input.text().strip()
        try:
            if access_key:
                keyring.set_password(service_name, "access_key", access_key)
            if secret_key:
                keyring.set_password(service_name, "secret_key", secret_key)
            stored_access = keyring.get_password(service_name, "access_key")
            stored_secret = keyring.get_password(service_name, "secret_key")
            if not stored_access or not stored_secret:
                raise ValueError(
                    "Enter both access and secret keys before saving this provider."
                )

            settings = self._storage_settings()
            prefix = f"cloud_storage/{provider}/"
            settings.setValue(prefix + "endpoint", self.storage_endpoint_input.text().strip())
            settings.setValue(prefix + "region", self.storage_region_input.text().strip())
            settings.setValue(prefix + "bucket", self.storage_bucket_input.text().strip())
            settings.setValue(prefix + "prefix", self.storage_prefix_input.text().strip())
            settings.sync()
            self.storage_access_key_input.clear()
            self.storage_secret_key_input.clear()
            self.storage_status_label.setText(
                "Cloud storage settings saved. Credentials remain in the OS credential store."
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could not save storage settings",
                str(error),
            )

    def _create_cloud_storage_client(self):
        provider = self.storage_provider_combo.currentData()
        service_name = f"YouTubeManagerAI.Storage.{provider}"
        access_key = (
            self.storage_access_key_input.text().strip()
            or keyring.get_password(service_name, "access_key")
        )
        secret_key = (
            self.storage_secret_key_input.text().strip()
            or keyring.get_password(service_name, "secret_key")
        )
        config = S3StorageConfig(
            provider_key=provider,
            endpoint_url=self.storage_endpoint_input.text().strip(),
            region=self.storage_region_input.text().strip(),
            bucket=self.storage_bucket_input.text().strip(),
            access_key=access_key or "",
            secret_key=secret_key or "",
            key_prefix=self.storage_prefix_input.text().strip(),
        )
        return S3CompatibleStorageClient(config)

    def test_storage_connection(self):
        try:
            client = self._create_cloud_storage_client()
            client.test_connection()
            self.storage_status_label.setText(
                f"Cloud storage: Connected to {self.storage_bucket_input.text().strip()}."
            )
            QMessageBox.information(
                self,
                "Storage connection successful",
                "The configured provider accepted the bucket connection.",
            )
        except Exception as error:
            self.storage_status_label.setText(f"Cloud storage: {error}")
            QMessageBox.critical(self, "Storage connection failed", str(error))

    def backup_and_upload_to_cloud(self):
        try:
            client = self._create_cloud_storage_client()
            client.test_connection()
            backup_directory = os.path.join(
                os.path.dirname(self.database.db_path),
                "backups",
            )
            backup_manager = SQLiteBackupManager(
                self.database.db_path,
                backup_directory,
            )
            backup_path = backup_manager.create_backup("cloud")
            backup_manager.prune_backups(keep=10)
            object_key = f"backups/{backup_path.name}"
            uploaded_key = client.upload_file(backup_path, object_key)
            self.storage_status_label.setText(
                f"Cloud backup uploaded: {uploaded_key}"
            )
            QMessageBox.information(
                self,
                "Cloud backup completed",
                f"Verified database backup uploaded successfully.\n{uploaded_key}",
            )
        except Exception as error:
            self.storage_status_label.setText(f"Cloud backup failed: {error}")
            QMessageBox.critical(self, "Cloud backup failed", str(error))

    def _github_sync_client(self):
        token = keyring.get_password("YouTubeManagerAI", "github_personal_access_token")
        if not token:
            raise RuntimeError("Save a GitHub token before using data sync.")
        repository = self.github_repo_input.text().strip()
        return GitHubDataSyncClient(token, repository)

    def save_github_token(self):
        token, accepted = QInputDialog.getText(
            self,
            "GitHub Access Token",
            "Enter a fine-grained GitHub token with Contents read/write access "
            "to the private data repository:",
            QLineEdit.EchoMode.Password,
        )
        if not accepted or not token.strip():
            return
        try:
            keyring.set_password(
                "YouTubeManagerAI",
                "github_personal_access_token",
                token.strip(),
            )
            self.github_status_label.setText(
                "GitHub sync: Token saved in the operating-system credential store."
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Could not save GitHub token",
                f"Credential storage failed:\n{error}",
            )

    def export_to_github(self):
        try:
            client = self._github_sync_client()
            uploads = self.database.get_all_uploads(limit=1000000)
            queue_jobs = self.database.get_all_queue_jobs(limit=1000000)
            result = client.export_records(uploads, queue_jobs)
            self.github_status_label.setText(
                f"GitHub sync: Exported {len(uploads)} upload records and "
                f"{len(queue_jobs)} queue jobs to {result['path']}."
            )
            QMessageBox.information(
                self,
                "GitHub export completed",
                "Main application data was exported to the verified private repository.",
            )
        except Exception as error:
            self.github_status_label.setText(f"GitHub sync: {error}")
            QMessageBox.critical(self, "GitHub export failed", str(error))

    def import_from_github(self):
        confirmation = QMessageBox.question(
            self,
            "Confirm GitHub import",
            "Import and merge the sanitized main-data file from the private "
            "GitHub repository into this local database? Existing records "
            "will be preserved and matching records skipped.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return
        try:
            client = self._github_sync_client()
            result = client.import_into_database(self.database.db_path)
            self.refresh_dashboard()
            self.refresh_queue()
            self.refresh_history()
            self.refresh_queue()
            self.refresh_schedules()
            self.github_status_label.setText(
                "GitHub sync: Import completed. "
                f"Queue added: {result['queue_jobs_inserted']}; "
                f"uploads added: {result['upload_history_inserted']}."
            )
            QMessageBox.information(
                self,
                "GitHub import completed",
                "Main application data was merged successfully.",
            )
        except Exception as error:
            self.github_status_label.setText(f"GitHub sync: {error}")
            QMessageBox.critical(self, "GitHub import failed", str(error))

    def create_database_backup(self):
        try:
            backup_directory = os.path.join(
                os.path.dirname(self.database.db_path),
                "backups",
            )
            manager = SQLiteBackupManager(
                self.database.db_path,
                backup_directory,
            )
            backup_path = manager.create_backup("manual")
            manager.prune_backups(keep=10)
            QMessageBox.information(
                self,
                "Backup verified",
                f"Database backup created and integrity-checked:\n{backup_path}",
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Backup failed",
                f"Could not create database backup:\n{error}",
            )

    def export_main_data(self):
        target_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export YouTube Manager AI Main Data",
            "youtube_manager_main_data.json",
            "JSON files (*.json)",
        )
        if not target_path:
            return

        try:
            uploads = self.database.get_all_uploads(limit=1000000)
            queue_jobs = self.database.get_all_queue_jobs(limit=1000000)
            payload = build_export_payload(uploads, queue_jobs)
            json_text = export_to_json(payload)
            with open(target_path, "w", encoding="utf-8") as export_file:
                export_file.write(json_text)
            QMessageBox.information(
                self,
                "Export completed",
                f"Main data exported successfully:\n{target_path}",
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Export failed",
                f"Could not export main data:\n{error}",
            )

    def import_main_data(self):
        source_path, _ = QFileDialog.getOpenFileName(
            self,
            "Import YouTube Manager AI Main Data",
            "",
            "JSON files (*.json)",
        )
        if not source_path:
            return

        confirmation = QMessageBox.question(
            self,
            "Confirm data import",
            "This will merge imported queue and upload-history records into "
            "the local database. Existing records are preserved and matching "
            "records are skipped. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return

        try:
            with open(source_path, "r", encoding="utf-8") as import_file:
                payload = json.load(import_file)
            importer = MainDataImporter(self.database.db_path)
            result = importer.import_payload(payload)
            QMessageBox.information(
                self,
                "Import completed",
                "Main data merged successfully.\n"
                f"Queue jobs added: {result['queue_jobs_inserted']}\n"
                f"Queue jobs skipped: {result['queue_jobs_skipped']}\n"
                f"Upload records added: {result['upload_history_inserted']}\n"
                f"Upload records skipped: {result['upload_history_skipped']}",
            )
            self.refresh_dashboard()
            self.refresh_history()
        except Exception as error:
            QMessageBox.critical(
                self,
                "Import failed",
                f"Could not import main data:\n{error}",
            )

    def refresh_token_status(self):
        token_path = get_oauth_token_path()

        if token_path.is_file():
            self.token_status_label.setText("OAuth token: Found")
        else:
            self.token_status_label.setText(
                "OAuth token: Not found"
            )

    def connect_youtube_account(self):
        self.connect_button.setEnabled(False)
        self.connect_button.setText("Connecting...")

        self.connection_status_label.setText(
            "Connection: Testing..."
        )

        QApplication.processEvents()

        try:
            uploader = YouTubeUploader()
            channel = uploader.get_channel()

            self.connection_status_label.setText(
                "Connection: Successfully connected"
            )
            self.channel_name_label.setText(
                f"Channel name: {channel['name']}"
            )
            self.channel_id_label.setText(
                f"Channel ID: {channel['id']}"
            )

        except Exception as error:
            self.connection_status_label.setText(
                f"Connection failed: {error}"
            )
            self.channel_name_label.setText(
                "Channel name: Not available"
            )
            self.channel_id_label.setText(
                "Channel ID: Not available"
            )

        finally:
            self.connect_button.setEnabled(True)
            self.connect_button.setText(
                "Test YouTube Connection"
            )

    def refresh_dashboard(self):
        try:
            uploads = self.database.get_all_uploads(
                limit=1000000
            )
            queue_jobs = self.database.get_all_queue_jobs(
                limit=1000000
            )

            total_uploads = len(uploads)

            completed = sum(
                1 for upload in uploads
                if upload["status"] == "completed"
            )

            failed = sum(
                1 for upload in uploads
                if upload["status"] == "failed"
            )

            queued = sum(
                1 for job in queue_jobs
                if job["status"] == "queued"
            )

            self.total_uploads_value.setText(str(total_uploads))
            self.completed_value.setText(str(completed))
            self.queued_value.setText(str(queued))
            self.failed_value.setText(str(failed))

            self.database_status.setText("Database: Connected")
            self.database_status.setStyleSheet(
                "background-color: #203b29; padding: 15px; "
                "border-radius: 5px; color: #8ee6a5;"
            )

        except Exception as error:
            self.database_status.setText(
                f"Database: Error - {error}"
            )
            self.database_status.setStyleSheet(
                "background-color: #4a2020; padding: 15px; "
                "border-radius: 5px; color: #ffaaaa;"
            )

    def refresh_history(self):
        try:
            uploads = self.upload_history.list_uploads(
                limit=1000
            )

            self.history_table.setRowCount(len(uploads))

            for row_index, upload in enumerate(uploads):
                video_id = upload["video_id"] or ""
                title = upload["title"] or ""
                status = upload["status"] or ""
                progress = upload["progress"]
                privacy = upload["privacy"] or ""
                created_at = upload["created_at"] or ""

                values = [
                    str(upload["id"]),
                    title,
                    CATEGORY_LABELS.get(upload.get("category_key"), "Uncategorized"),
                    status,
                    f"{progress}%",
                    privacy,
                    str(upload.get("channel_id") or "Default"),
                    str(created_at),
                    video_id,
                    (
                        f"https://www.youtube.com/watch?v={video_id}"
                        if video_id else ""
                    ),
                ]

                for column_index, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setFlags(
                        item.flags()
                        & ~Qt.ItemFlag.ItemIsEditable
                    )

                    self.history_table.setItem(
                        row_index,
                        column_index,
                        item,
                    )

        except Exception as error:
            print(
                f"Could not refresh upload history: {error}"
            )


    def closeEvent(self, event):
        library_page = getattr(self, "channel_library_page", None)
        cloud_worker = getattr(library_page, "sync_worker", None)
        if cloud_worker is not None and cloud_worker.isRunning():
            QMessageBox.information(
                self,
                "Cloud synchronization in progress",
                "Wait for the active cloud synchronization to finish before closing the application.",
            )
            event.ignore()
            return
        intake_page = getattr(self, "media_intake_page", None)
        worker = getattr(intake_page, "download_worker", None)
        if worker is not None and worker.isRunning():
            QMessageBox.information(
                self,
                "Instagram download in progress",
                "The active Instagram download is not cancellable yet. "
                "Wait for it to finish before closing the application.",
            )
            event.ignore()
            return
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("YouTube Manager AI")

    window = YouTubeManagerWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
