
import sys
import os
import threading

from PySide6.QtCore import Qt, QTimer, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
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
)

from app.database.database import Database
from app.core.upload_history import UploadHistory
from app.core.youtube_uploader import YouTubeUploader
from app.core.paths import get_token_path
from app.core.single_instance import (
    acquire_single_instance,
    connect_activation_handler,
)
from app.core.upload_service import UploadService
from app.ui.queue_page import QueuePage


class UploadWorker(QThread):
    progress_changed = Signal(float)
    upload_finished = Signal(object)
    upload_failed = Signal(str)

    def __init__(
        self,
        video_file,
        title,
        description,
        category_id,
        privacy,
        tags,
    ):
        super().__init__()
        self.video_file = video_file
        self.title = title
        self.description = description
        self.category_id = category_id
        self.privacy = privacy
        self.tags = tags

    def report_progress(self, progress):
        self.progress_changed.emit(float(progress))

    def run(self):
        try:
            service = UploadService()

            result = service.upload(
                video_file=self.video_file,
                title=self.title,
                description=self.description,
                category_id=self.category_id,
                privacy=self.privacy,
                tags=self.tags,
                progress_callback=self.report_progress,
            )

            self.upload_finished.emit(result)

        except Exception as error:
            self.upload_failed.emit(str(error))


class YouTubeConnectionWorker(QThread):
    connected = Signal(object)
    failed = Signal(str)

    def __init__(self, client_secret_file=None, force_authorization=False):
        super().__init__()
        self.client_secret_file = client_secret_file
        self.force_authorization = force_authorization
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        try:
            uploader = YouTubeUploader()
            token_exists = os.path.isfile(uploader.token_file)

            if self.force_authorization or not token_exists:
                if not self.client_secret_file:
                    raise FileNotFoundError(
                        "Google OAuth desktop client JSON was not selected."
                    )
                uploader.authorize_interactively(
                    self.client_secret_file,
                    cancel_event=self.cancel_event
                )

            if self.cancel_event.is_set():
                raise RuntimeError("Google authorization was cancelled.")

            channel = uploader.get_channel()
            self.connected.emit(channel)

        except Exception as error:
            self.failed.emit(str(error))


class GoogleAuthorizationDialog(QDialog):
    """Small, authorization-only status window for Google's system-browser flow."""

    def __init__(self, worker, parent=None):
        super().__init__(parent)
        self.worker = worker
        self.completed = False

        self.setWindowTitle("Google Authorization")
        self.setFixedSize(460, 270)
        self.setModal(False)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        self.setStyleSheet("""
            QDialog {
                background-color: #181818;
                color: #eeeeee;
            }
            QLabel#AuthTitle {
                color: #ffffff;
                font-size: 16pt;
                font-weight: 600;
            }
            QLabel#AuthStatus {
                color: #8fc7ff;
                font-size: 10pt;
                font-weight: 600;
            }
            QLabel#AuthMessage {
                color: #bbbbbb;
                font-size: 9pt;
            }
            QLabel#AuthSecurityNote {
                color: #8fba9a;
                font-size: 8pt;
            }
            QProgressBar {
                background-color: #292929;
                border: 0;
                border-radius: 3px;
                min-height: 5px;
                max-height: 5px;
            }
            QProgressBar::chunk {
                background-color: #2385cf;
                border-radius: 3px;
            }
            QPushButton {
                background-color: #333333;
                color: #ffffff;
                border: 1px solid #505050;
                border-radius: 5px;
                padding: 9px 16px;
                min-width: 130px;
            }
            QPushButton:hover {
                background-color: #414141;
            }
            QPushButton:disabled {
                color: #888888;
                background-color: #292929;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        heading_row = QHBoxLayout()
        heading_row.setSpacing(10)

        security_icon = QLabel("🔐")
        security_icon.setFixedWidth(34)
        security_icon.setStyleSheet("font-size: 23pt;")
        heading_row.addWidget(security_icon)

        title = QLabel("Connect your Google Account")
        title.setObjectName("AuthTitle")
        title.setWordWrap(True)
        heading_row.addWidget(title, 1)
        layout.addLayout(heading_row)

        self.status_label = QLabel("Waiting for Google sign-in")
        self.status_label.setObjectName("AuthStatus")
        layout.addWidget(self.status_label)

        self.message_label = QLabel(
            "YouTube Manager AI will open Google's secure sign-in page "
            "in your default browser. Sign in and approve the requested "
            "YouTube permissions, then return to this window."
        )
        self.message_label.setObjectName("AuthMessage")
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress_bar)

        security_note = QLabel(
            "Your Google password is entered on Google's page, not in this app."
        )
        security_note.setObjectName("AuthSecurityNote")
        security_note.setWordWrap(True)
        layout.addWidget(security_note)

        layout.addStretch(1)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.close)
        button_row.addWidget(self.cancel_button)
        layout.addLayout(button_row)

    def closeEvent(self, event):
        if not self.completed:
            self.status_label.setText("Cancelling authorization...")
            self.message_label.setText(
                "Please wait while the authorization request is stopped."
            )
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(1)
            self.cancel_button.setEnabled(False)
            self.worker.cancel()
        event.accept()

    def finish(self):
        self.completed = True
        self.close()


class YouTubeManagerWindow(QMainWindow):

    def __init__(self, database=None):
        super().__init__()

        self.setWindowTitle("YouTube Manager AI")
        self.resize(1250, 780)

        self.database = database or Database()
        self.upload_history = UploadHistory(self.database)
        self.upload_worker = None
        self.connection_worker = None
        self.authorization_dialog = None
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
        self.refresh_dashboard()
        self.refresh_history()
        self.refresh_token_status()

        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_dashboard)
        self.refresh_timer.timeout.connect(self.refresh_history)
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

        sidebar_layout.addWidget(self.dashboard_button)
        sidebar_layout.addWidget(self.upload_button)
        sidebar_layout.addWidget(self.queue_button)
        sidebar_layout.addWidget(self.history_button)
        sidebar_layout.addWidget(self.settings_button)
        sidebar_layout.addStretch()

        version_label = QLabel("Version 0.1")
        version_label.setStyleSheet("color: #777777; padding: 10px;")
        sidebar_layout.addWidget(version_label)

        self.pages = QStackedWidget()

        self.pages.addWidget(self.create_dashboard_page())
        self.pages.addWidget(self.create_upload_page())

        self.queue_page = QueuePage(database=self.database)
        self.pages.addWidget(self.queue_page)

        self.pages.addWidget(self.create_history_page())
        self.pages.addWidget(self.create_settings_page())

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

        self.start_upload_button = QPushButton(
            "Start YouTube Upload"
        )
        self.start_upload_button.setObjectName("PrimaryButton")
        self.start_upload_button.clicked.connect(self.start_upload)
        layout.addWidget(self.start_upload_button)

        layout.addStretch()
        return page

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

        if not self.selected_video_file:
            QMessageBox.warning(
                self,
                "No Video Selected",
                "Please select a video file first.",
            )
            return

        if not os.path.isfile(self.selected_video_file):
            QMessageBox.warning(
                self,
                "File Not Found",
                "The selected video file no longer exists.",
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
                f"Upload this video to YouTube?\n\n"
                f"Title: {title}\n"
                f"Privacy: {self.privacy_combo.currentText()}"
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

        self.start_upload_button.setEnabled(False)
        self.browse_button.setEnabled(False)
        self.upload_progress.setValue(0)
        self.upload_status_label.setText(
            "Connecting to YouTube and starting upload..."
        )

        self.upload_worker = UploadWorker(
            video_file=self.selected_video_file,
            title=title,
            description=self.description_input.toPlainText(),
            category_id=self.category_combo.currentData(),
            privacy=self.privacy_combo.currentData(),
            tags=tags,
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

    def update_upload_progress(self, progress):
        value = max(0, min(100, int(progress)))
        self.upload_progress.setValue(value)
        self.upload_status_label.setText(
            f"Uploading video: {value}%"
        )

    def handle_upload_success(self, result):
        self.upload_progress.setValue(100)
        self.upload_status_label.setText("Upload completed.")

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
        self.upload_status_label.setText("Upload failed.")
        self.refresh_history()
        self.refresh_dashboard()

        QMessageBox.critical(
            self,
            "Upload Failed",
            error,
        )

    def upload_worker_finished(self):
        self.start_upload_button.setEnabled(True)
        self.browse_button.setEnabled(True)
        self.upload_worker = None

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

        self.copy_history_button = QPushButton("Copy Selected")
        self.copy_history_button.setObjectName("PrimaryButton")
        self.copy_history_button.clicked.connect(
            self.copy_selected_history
        )

        header_layout.addWidget(title)
        header_layout.addStretch()
        header_layout.addWidget(self.copy_history_button)
        header_layout.addWidget(refresh_button)
        layout.addLayout(header_layout)

        description = QLabel(
            "A record of videos submitted through YouTube Manager AI."
        )
        description.setStyleSheet("color: #999999;")
        layout.addWidget(description)

        self.history_table = QTableWidget()
        self.history_table.setColumnCount(8)

        self.history_table.setHorizontalHeaderLabels([
            "ID",
            "Video Title",
            "Status",
            "Progress",
            "Privacy",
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
        layout = QVBoxLayout(page)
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

        self.reauthorize_button = QPushButton(
            "Reauthorize Google Account"
        )
        self.reauthorize_button.clicked.connect(
            self.reauthorize_youtube_account
        )
        card_layout.addWidget(self.reauthorize_button)

        layout.addWidget(account_card)

        data_card = QFrame()
        data_card.setObjectName("SettingsCard")

        data_layout = QVBoxLayout(data_card)
        data_layout.setContentsMargins(22, 22, 22, 22)
        data_layout.setSpacing(12)

        data_title = QLabel("Database and Backups")
        data_title.setStyleSheet(
            "font-size: 16pt; font-weight: bold;"
        )
        data_layout.addWidget(data_title)

        self.database_path_label = QLabel(
            f"Database: {self.database.db_path}"
        )
        self.database_path_label.setObjectName("SettingValue")
        self.database_path_label.setWordWrap(True)
        data_layout.addWidget(self.database_path_label)

        backup_description = QLabel(
            "Create a verified SQLite backup without changing the live database."
        )
        backup_description.setStyleSheet("color: #999999;")
        backup_description.setWordWrap(True)
        data_layout.addWidget(backup_description)

        self.backup_button = QPushButton("Create Database Backup")
        self.backup_button.setObjectName("ConnectButton")
        self.backup_button.clicked.connect(self.create_database_backup)
        data_layout.addWidget(self.backup_button)

        self.restore_button = QPushButton("Restore Database Backup")
        self.restore_button.clicked.connect(self.restore_database_backup)
        data_layout.addWidget(self.restore_button)

        layout.addWidget(data_card)
        layout.addStretch()
        return page

    def create_database_backup(self):
        self.backup_button.setEnabled(False)
        self.backup_button.setText("Creating Backup...")

        try:
            backup_path = self.database.backup_database()
            QMessageBox.information(
                self,
                "Backup Created",
                (
                    "The database backup was created and passed "
                    "SQLite integrity verification.\n\n"
                    f"Location:\n{backup_path}"
                )
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Backup Failed",
                f"The database backup could not be created:\n{error}"
            )
        finally:
            self.backup_button.setEnabled(True)
            self.backup_button.setText("Create Database Backup")

    def restore_database_backup(self):
        queue_worker = getattr(self.queue_page, "worker", None)
        if self.upload_worker is not None or queue_worker is not None:
            QMessageBox.warning(
                self,
                "Upload Running",
                "Wait until all uploads have stopped before restoring a database."
            )
            return

        source_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select YouTube Manager AI Database Backup",
            "",
            "SQLite Database (*.sqlite3 *.db *.sqlite);;All Files (*)"
        )

        if not source_path:
            return

        confirmation = QMessageBox.question(
            self,
            "Confirm Database Restore",
            (
                "This will replace the current application database.\n\n"
                "A verified safety backup of the current database will be "
                "created automatically before the restore.\n\n"
                f"Selected backup:\n{source_path}\n\n"
                "Continue?"
            ),
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if confirmation != QMessageBox.StandardButton.Yes:
            return

        self.restore_button.setEnabled(False)
        self.restore_button.setText("Restoring Database...")

        try:
            safety_backup = self.database.restore_database(source_path)
            self.refresh_dashboard()
            self.refresh_history()
            self.queue_page.refresh_queue()

            QMessageBox.information(
                self,
                "Database Restored",
                (
                    "The selected database backup was restored.\n\n"
                    "A safety backup of the previous database is available at:\n"
                    f"{safety_backup}"
                )
            )
        except Exception as error:
            QMessageBox.critical(
                self,
                "Database Restore Failed",
                (
                    "The database could not be restored. The previous "
                    "database was preserved.\n\n"
                    f"Details: {error}"
                )
            )
        finally:
            self.restore_button.setEnabled(True)
            self.restore_button.setText("Restore Database Backup")

    def refresh_token_status(self):
        token_path = get_token_path()

        if os.path.exists(token_path):
            self.token_status_label.setText("OAuth token: Found")
        else:
            self.token_status_label.setText(
                "OAuth token: Not found"
            )

    def connect_youtube_account(self):
        if self.connection_worker is not None:
            return

        uploader = YouTubeUploader()
        client_secret_file = None

        if not os.path.isfile(uploader.token_file):
            client_secret_file, _ = QFileDialog.getOpenFileName(
                self,
                "Select Google OAuth Desktop Client",
                "",
                "JSON Files (*.json);;All Files (*)"
            )

            if not client_secret_file:
                return

        self.start_youtube_connection(
            client_secret_file=client_secret_file,
            force_authorization=False
        )

    def reauthorize_youtube_account(self):
        if self.connection_worker is not None:
            return

        client_secret_file, _ = QFileDialog.getOpenFileName(
            self,
            "Select Google OAuth Desktop Client",
            "",
            "JSON Files (*.json);;All Files (*)"
        )

        if not client_secret_file:
            return

        self.start_youtube_connection(
            client_secret_file=client_secret_file,
            force_authorization=True
        )

    def start_youtube_connection(
        self,
        client_secret_file=None,
        force_authorization=False
    ):
        self.connect_button.setEnabled(False)
        self.reauthorize_button.setEnabled(False)
        self.connect_button.setText("Connecting...")

        if force_authorization or not os.path.isfile(get_token_path()):
            self.connection_status_label.setText(
                "Connection: Waiting for Google browser authorization..."
            )
        else:
            self.connection_status_label.setText(
                "Connection: Testing saved credentials..."
            )

        needs_authorization = (
            force_authorization
            or not os.path.isfile(get_token_path())
        )

        self.connection_worker = YouTubeConnectionWorker(
            client_secret_file=client_secret_file,
            force_authorization=force_authorization
        )
        self.connection_worker.connected.connect(
            self.handle_youtube_connection_success
        )
        self.connection_worker.failed.connect(
            self.handle_youtube_connection_failure
        )
        self.connection_worker.finished.connect(
            self.youtube_connection_worker_finished
        )

        if needs_authorization:
            self.authorization_dialog = GoogleAuthorizationDialog(
                self.connection_worker,
                self
            )
            self.authorization_dialog.show()
            self.authorization_dialog.raise_()
            self.authorization_dialog.activateWindow()

        self.connection_worker.start()

    def handle_youtube_connection_success(self, channel):
        self.connection_status_label.setText(
            "Connection: Successfully connected"
        )
        self.channel_name_label.setText(
            f"Channel name: {channel['name']}"
        )
        self.channel_id_label.setText(
            f"Channel ID: {channel['id']}"
        )
        self.refresh_token_status()

    def handle_youtube_connection_failure(self, error):
        if error == "Google authorization was cancelled.":
            self.connection_status_label.setText(
                "Connection: Authorization cancelled"
            )
        else:
            self.connection_status_label.setText(
                f"Connection failed: {error}"
            )

        self.channel_name_label.setText(
            "Channel name: Not available"
        )
        self.channel_id_label.setText(
            "Channel ID: Not available"
        )

    def youtube_connection_worker_finished(self):
        self.connection_worker = None

        if self.authorization_dialog is not None:
            self.authorization_dialog.finish()
            self.authorization_dialog = None

        self.connect_button.setEnabled(True)
        self.reauthorize_button.setEnabled(True)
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

    def copy_selected_history(self):
        row = self.history_table.currentRow()

        if row < 0:
            QMessageBox.warning(
                self,
                "No History Record Selected",
                "Select a history record before copying its details."
            )
            return

        id_item = self.history_table.item(row, 0)
        if id_item is None:
            return

        try:
            upload_id = int(id_item.text())
            upload = self.upload_history.get_upload(upload_id)
            queue_job = None

            queue_job_id = upload.get("queue_job_id")
            if queue_job_id:
                queue_job = self.database.get_queue_job(queue_job_id)

            video_id = upload.get("video_id") or ""
            details = [
                f"Upload History ID: {upload.get('id', '')}",
                f"Title: {upload.get('title') or ''}",
                f"Description: {upload.get('description') or ''}",
                f"Video File: {upload.get('file_path') or ''}",
                f"Channel ID: {upload.get('channel_id') or ''}",
                f"Privacy: {upload.get('privacy') or ''}",
                f"Status: {upload.get('status') or ''}",
                f"Progress: {upload.get('progress') if upload.get('progress') is not None else ''}",
                f"YouTube Video ID: {video_id}",
                (
                    "YouTube URL: "
                    f"https://www.youtube.com/watch?v={video_id}"
                    if video_id else "YouTube URL: "
                ),
                f"Error: {upload.get('error') or ''}",
                f"Created At: {upload.get('created_at') or ''}",
                f"Updated At: {upload.get('updated_at') or ''}",
                f"Queue Job ID: {queue_job_id or ''}",
            ]

            if queue_job is not None:
                tags = queue_job.get("tags") or []
                details.extend([
                    f"Category ID: {queue_job.get('category_id') or ''}",
                    f"Tags: {', '.join(str(tag) for tag in tags)}",
                ])

            QApplication.clipboard().setText("\n".join(details))
            QMessageBox.information(
                self,
                "Upload Details Copied",
                "All available details for the selected history record "
                "have been copied to the clipboard."
            )

        except Exception as error:
            QMessageBox.warning(
                self,
                "Could Not Copy Upload Details",
                str(error)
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
                    status,
                    f"{progress}%",
                    privacy,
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
        active_workers = []

        for worker in (
            self.upload_worker,
            self.connection_worker,
            getattr(self.queue_page, "worker", None),
        ):
            if worker is not None and worker.isRunning():
                active_workers.append(worker)

        if active_workers:
            if (
                self.connection_worker is not None
                and self.connection_worker.isRunning()
                and self.authorization_dialog is not None
                and self.authorization_dialog.isVisible()
            ):
                message = (
                    "Google authorization is still running. Close the "
                    "Google Authorization window to cancel it, then close "
                    "the application after cancellation finishes."
                )
            else:
                message = (
                    "A background task is still running. Wait for it to "
                    "finish before closing the application."
                )

            QMessageBox.warning(
                self,
                "Background Task Running",
                message
            )
            event.ignore()
            return

        self.refresh_timer.stop()
        self.queue_page.refresh_timer.stop()
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("YouTube Manager AI")

    server_name = "YouTubeManagerAI.Desktop.SingleInstance"
    instance_server, is_primary = acquire_single_instance(server_name)
    if not is_primary:
        return

    window = YouTubeManagerWindow()

    def activate_existing_window():
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()

    connect_activation_handler(instance_server, activate_existing_window)

    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
