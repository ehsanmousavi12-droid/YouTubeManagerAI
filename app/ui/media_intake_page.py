"""Qt page for registering Instagram sources and routing local media by channel."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QComboBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView,
)

from app.core.channel_registry import ChannelRegistry
from app.core.media_intake import MediaIntakeService
from app.core.instagram_downloader import InstagramDownloader


class InstagramDownloadWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(int, str)

    def __init__(self, service, intake_id: int, url: str, output_dir: Path):
        super().__init__()
        self.service = service
        self.intake_id = int(intake_id)
        self.url = url
        self.output_dir = output_dir

    def run(self):
        try:
            downloaded_path = InstagramDownloader().download(self.url, self.output_dir)
            item = self.service.mark_downloaded(self.intake_id, downloaded_path)
            self.succeeded.emit(item)
        except Exception as error:
            error_text = str(error)
            try:
                self.service.mark_download_failed(self.intake_id, error_text)
            except Exception as persistence_error:
                error_text += (
                    " (The failure state could not be saved: "
                    f"{persistence_error})"
                )
            self.failed.emit(self.intake_id, error_text)


class MediaIntakePage(QWidget):
    """Intake UI; acquisition/download workers are separate from registration."""

    send_to_upload = Signal(str, str, str, str)

    def __init__(self, database_path: str | Path, parent=None):
        super().__init__(parent)
        self.database_path = Path(database_path)
        self.channels = ChannelRegistry(self.database_path)
        self.service = MediaIntakeService(self.database_path, self.channels)
        self.selected_file = ""
        self.download_worker = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(14)

        title = QLabel("Media Intake")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        description = QLabel(
            "Register Instagram post/reel URLs for a selected channel or import "
            "local video files into that channel's incoming workspace. URL registration is separate; select a registered row and press Download Selected Instagram."
        )
        description.setWordWrap(True)
        description.setStyleSheet("color: #999999;")
        layout.addWidget(description)

        form = QFormLayout()
        self.channel_combo = QComboBox()
        form.addRow("Destination channel", self.channel_combo)

        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("https://www.instagram.com/reel/…")
        form.addRow("Instagram URL", self.url_input)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.register_url_button = QPushButton("Register Instagram URL")
        self.register_url_button.setObjectName("PrimaryButton")
        self.register_url_button.clicked.connect(self.register_url)
        self.browse_file_button = QPushButton("Choose Local Video")
        self.browse_file_button.clicked.connect(self.choose_file)
        self.import_file_button = QPushButton("Import Local Video")
        self.import_file_button.setObjectName("PrimaryButton")
        self.import_file_button.clicked.connect(self.import_file)
        self.send_to_upload_button = QPushButton("Send Selected to Upload")
        self.send_to_upload_button.setObjectName("PrimaryButton")
        self.send_to_upload_button.clicked.connect(self.send_selected_to_upload)
        self.download_button = QPushButton("Download Selected Instagram")
        self.download_button.setObjectName("PrimaryButton")
        self.download_button.clicked.connect(self.download_selected)
        self.refresh_button = QPushButton("Refresh List")
        self.refresh_button.clicked.connect(self.refresh_items)
        actions.addWidget(self.register_url_button)
        actions.addWidget(self.browse_file_button)
        actions.addWidget(self.import_file_button)
        actions.addWidget(self.send_to_upload_button)
        actions.addWidget(self.download_button)
        actions.addWidget(self.refresh_button)
        layout.addLayout(actions)

        self.file_label = QLabel("No local file selected")
        self.file_label.setWordWrap(True)
        self.file_label.setStyleSheet("color: #aaaaaa;")
        layout.addWidget(self.file_label)

        self.status_label = QLabel("Ready.")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #aaaaaa;")
        layout.addWidget(self.status_label)

        self.table = QTableWidget()
        self.table.setColumnCount(9)
        self.table.setHorizontalHeaderLabels([
            "Intake ID", "Source", "Reference", "Channel Profile",
            "Category", "Status", "Media File", "Last Error", "Duplicate Of",
        ])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        layout.addWidget(self.table, 1)

        self.refresh_channels()
        self.refresh_items()

    def refresh_channels(self):
        previous_profile_id = self.channel_combo.currentData()
        self.channel_combo.clear()
        for channel in self.channels.list_channels(enabled_only=True):
            self.channel_combo.addItem(
                f"{channel.profile.display_name} — {channel.workspace.category_label}",
                channel.profile.profile_id,
            )
        if previous_profile_id is not None:
            preserved_index = self.channel_combo.findData(previous_profile_id)
            if preserved_index >= 0:
                self.channel_combo.setCurrentIndex(preserved_index)
        if not self.channel_combo.count():
            self.status_label.setText(
                "No enabled channel profiles. Connect a channel and assign its category "
                "in Settings → Channel Workspaces first."
            )

    def selected_profile_id(self) -> int:
        value = self.channel_combo.currentData()
        if value is None:
            raise ValueError("Select an enabled destination channel.")
        return int(value)

    def register_url(self):
        url = self.url_input.text().strip()
        try:
            item = self.service.register_instagram_url(
                url, profile_id=self.selected_profile_id(),
            )
            self.status_label.setText(
                f"Registered intake #{item.intake_id} as {item.status}. "
                "The source is registered. Use Download Selected Instagram to attempt acquisition."
            )
            self.url_input.clear()
            self.refresh_items()
            if item.status in {"pending_download", "download_failed"}:
                source_url = item.source_reference.split("|", 1)[1]
                self.start_download_item(item, source_url)
            elif item.status == "duplicate":
                self.status_label.setText(
                    f"This URL is already marked as duplicate of intake #{item.duplicate_of_intake_id}."
                )
        except Exception as error:
            QMessageBox.warning(self, "Could not register URL", str(error))

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose media file", "",
            "Supported Video Files (*.mp4 *.mov *.mkv *.webm *.m4v)",
        )
        if path:
            self.selected_file = path
            self.file_label.setText(path)

    def import_file(self):
        if not self.selected_file:
            QMessageBox.information(self, "Choose a file", "Select a local video first.")
            return
        try:
            item = self.service.intake_local_file(
                self.selected_file, profile_id=self.selected_profile_id(),
            )
            self.status_label.setText(
                f"Imported media as intake #{item.intake_id}; status: {item.status}. "
                f"Workspace copy: {item.media_path}"
            )
            self.selected_file = ""
            self.file_label.setText("No local file selected")
            self.refresh_items()
        except Exception as error:
            QMessageBox.warning(self, "Could not import local media", str(error))

    def send_selected_to_upload(self):
        selected = self.table.selectionModel().selectedRows()
        if not selected:
            QMessageBox.information(
                self, "Select an intake item",
                "Select a media item with status received first.",
            )
            return
        row_index = selected[0].row()
        id_cell = self.table.item(row_index, 0)
        if id_cell is None:
            return
        try:
            intake_id = int(id_cell.text())
            item = next(
                record for record in self.service.list_items()
                if record.intake_id == intake_id
            )
            if item.status != "received" or not item.media_path:
                raise ValueError(
                    "The selected source has not been downloaded/imported into a workspace."
                )
            channel = self.channels.get_channel(item.profile_id)
            if channel is None or not channel.profile.enabled:
                raise ValueError("The destination channel is missing or disabled.")
            media_path = Path(item.media_path).expanduser().resolve()
            if not media_path.is_file():
                raise ValueError("The intake media file is no longer available.")
            title = media_path.stem
            self.send_to_upload.emit(
                str(media_path), title, channel.profile.youtube_channel_id,
                item.category_key,
            )
            self.status_label.setText(
                f"Sent intake #{intake_id} to the Upload page. Review metadata and "
                "complete the existing monetization approval gate before uploading."
            )
        except Exception as error:
            QMessageBox.warning(self, "Could not send media to Upload", str(error))

    def start_download_item(self, item, url: str):
        if self.download_worker is not None:
            self.status_label.setText(
                "Another Instagram download is active. This item remains available for retry."
            )
            return
        channel = self.channels.get_channel(item.profile_id)
        if channel is None or not channel.profile.enabled:
            raise ValueError("The destination channel is missing or disabled.")
        incoming_dir = Path(channel.workspace.workspace_dir).expanduser() / "incoming"
        self.download_button.setEnabled(False)
        self.status_label.setText(
            f"Acquiring Instagram intake #{item.intake_id} anonymously…"
        )
        self.download_worker = InstagramDownloadWorker(
            self.service, item.intake_id, url, incoming_dir,
        )
        self.download_worker.succeeded.connect(self.handle_download_success)
        self.download_worker.failed.connect(self.handle_download_failure)
        self.download_worker.finished.connect(self.download_worker_finished)
        self.download_worker.start()

    def download_selected(self):
        if self.download_worker is not None:
            QMessageBox.information(
                self, "Download in progress",
                "Wait for the current Instagram acquisition to finish.",
            )
            return
        selected = self.table.selectionModel().selectedRows()
        if not selected:
            QMessageBox.information(
                self, "Select an intake item",
                "Select a registered Instagram URL row to download.",
            )
            return
        row_index = selected[0].row()
        id_cell = self.table.item(row_index, 0)
        source_cell = self.table.item(row_index, 1)
        reference_cell = self.table.item(row_index, 2)
        if any(cell is None for cell in (id_cell, source_cell, reference_cell)):
            return
        if source_cell.text() != "instagram":
            QMessageBox.information(
                self, "Not an Instagram source",
                "Only registered Instagram URL items can use this downloader.",
            )
            return
        try:
            intake_id = int(id_cell.text())
            reference = reference_cell.text()
            if "|" not in reference:
                raise ValueError("This intake URL reference has an unsupported format.")
            url = reference.split("|", 1)[1]
            item = next(
                record for record in self.service.list_items()
                if record.intake_id == intake_id
            )
            if item.status == "duplicate":
                self.status_label.setText(
                    f"Intake #{intake_id} duplicates existing intake #{item.duplicate_of_intake_id}."
                )
                return
            if item.status == "received" and item.media_path:
                self.status_label.setText(
                    f"Intake #{intake_id} already has received media. "
                    "Use Send Selected to Upload instead."
                )
                return
            self.start_download_item(item, url)
        except Exception as error:
            QMessageBox.warning(self, "Could not start download", str(error))

    def handle_download_success(self, item):
        self.status_label.setText(
            f"Download complete for intake #{item.intake_id}; status: {item.status}. "
            f"Saved media: {item.media_path}"
        )
        self.refresh_items()

    def handle_download_failure(self, intake_id, error):
        self.status_label.setText(
            f"Instagram acquisition failed for intake #{intake_id}: {error}"
        )
        self.refresh_items()
        QMessageBox.warning(self, "Instagram download failed", str(error))

    def download_worker_finished(self):
        self.download_button.setEnabled(True)
        self.download_worker = None

    def refresh_items(self):
        self.refresh_channels()
        items = self.service.list_items()
        profiles = {
            channel.profile.profile_id: channel.profile.display_name
            for channel in self.channels.list_channels(enabled_only=False)
        }
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            values = [
                str(item.intake_id), item.source_kind, item.source_reference,
                profiles.get(item.profile_id, f"Profile {item.profile_id}"),
                item.category_key, item.status, item.media_path or "",
                item.error_message or "",
                str(item.duplicate_of_intake_id) if item.duplicate_of_intake_id else "",
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column in {2, 6, 7, 8}:
                    cell.setToolTip(str(value))
                self.table.setItem(row, column, cell)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
