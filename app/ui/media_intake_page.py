"""Qt page for registering Instagram sources and routing local media by channel."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QComboBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView,
)

from app.core.channel_registry import ChannelRegistry
from app.core.media_intake import MediaIntakeService


class MediaIntakePage(QWidget):
    """Intake UI; acquisition/download workers are separate from registration."""

    def __init__(self, database_path: str | Path, parent=None):
        super().__init__(parent)
        self.database_path = Path(database_path)
        self.channels = ChannelRegistry(self.database_path)
        self.service = MediaIntakeService(self.database_path, self.channels)
        self.selected_file = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(14)

        title = QLabel("Media Intake")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        description = QLabel(
            "Register Instagram post/reel URLs for a selected channel or import "
            "local video files into that channel's incoming workspace. URL registration "
            "does not download the media yet."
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
        self.refresh_button = QPushButton("Refresh List")
        self.refresh_button.clicked.connect(self.refresh_items)
        actions.addWidget(self.register_url_button)
        actions.addWidget(self.browse_file_button)
        actions.addWidget(self.import_file_button)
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
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels([
            "Intake ID", "Source", "Reference", "Channel Profile",
            "Category", "Status", "Media File",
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
        self.channel_combo.clear()
        for channel in self.channels.list_channels(enabled_only=True):
            self.channel_combo.addItem(
                f"{channel.profile.display_name} — {channel.workspace.category_label}",
                channel.profile.profile_id,
            )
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
                "The source is queued for acquisition; no download was performed."
            )
            self.url_input.clear()
            self.refresh_items()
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
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column in {2, 6}:
                    cell.setToolTip(str(value))
                self.table.setItem(row, column, cell)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
