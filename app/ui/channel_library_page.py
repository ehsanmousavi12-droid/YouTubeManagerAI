"""Channel media library and explicit cloud-sync controls."""
from __future__ import annotations

import json

from PySide6.QtCore import QThread, Signal, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QFileDialog,
    QInputDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
)

import keyring

from app.core.app_paths import get_data_directory
from app.core.channel_media_library import ChannelMediaLibrary
from app.core.channel_profiles import ChannelProfileRegistry
from app.core.channel_workspaces import ChannelWorkspaceRegistry
from app.core.s3_storage import S3CompatibleStorageClient, S3StorageConfig
from app.database.database import Database


class CloudSyncWorker(QThread):
    finished_jobs = Signal(object)

    def __init__(self, database_path, library_root, config, job_ids):
        super().__init__()
        self.database_path = str(database_path)
        self.library_root = str(library_root)
        self.config = dict(config)
        self.job_ids = [int(value) for value in job_ids]

    def run(self):
        outcomes = []
        try:
            storage_config = S3StorageConfig(**self.config)
            client = S3CompatibleStorageClient(storage_config)
            library = ChannelMediaLibrary(
                self.database_path, self.library_root
            )
            for job_id in self.job_ids:
                result = library.process_sync_job(job_id, client)
                outcomes.append({
                    "job_id": job_id,
                    "status": result.status,
                    "error": result.error,
                })
        except Exception as error:
            outcomes.append({"status": "worker_error", "error": str(error)})
        self.finished_jobs.emit(outcomes)


class ChannelLibraryPage(QWidget):
    """Shows local channel libraries and sync status; never syncs without opt-in."""

    def __init__(self, database_path):
        super().__init__()
        self.database_path = str(database_path)
        self.database = Database(self.database_path)
        self.profiles = ChannelProfileRegistry(self.database_path)
        self.workspaces = ChannelWorkspaceRegistry(self.database_path)
        self.library_root = get_data_directory() / "channels"
        self.library = ChannelMediaLibrary(
            self.database_path, self.library_root
        )
        self.library.recover_interrupted_sync_jobs()
        self.sync_worker = None
        self.pending_sync_batches = []
        self._build_ui()
        self.refresh_profiles()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(14)

        title = QLabel("Channel Media Library")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        description = QLabel(
            "Each channel has an isolated local library. Only videos with a "
            "current Monetization Guardian clearance/approval become eligible "
            "for cloud sync. Cloud transfer requires saved credentials and "
            "either workspace auto-sync opt-in or an explicit manual sync."
        )
        description.setWordWrap(True)
        description.setStyleSheet("color: #999999;")
        layout.addWidget(description)

        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self.refresh_items)
        layout.addWidget(self.profile_combo)

        self.items_table = QTableWidget()
        self.items_table.setColumnCount(6)
        self.items_table.setHorizontalHeaderLabels([
            "ID", "Type", "Library File", "Size", "Guardian Status", "Cloud Sync",
        ])
        self.items_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.items_table.setSelectionMode(
            QTableWidget.SelectionMode.ExtendedSelection
        )
        self.items_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.items_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        layout.addWidget(self.items_table, 1)

        actions = QHBoxLayout()
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_items)
        actions.addWidget(self.refresh_button)

        self.add_asset_button = QPushButton("Add Local Asset")
        self.add_asset_button.clicked.connect(self.add_local_asset)
        actions.addWidget(self.add_asset_button)

        self.import_button = QPushButton("Import Guardian-Cleared Queue Media")
        self.import_button.setObjectName("PrimaryButton")
        self.import_button.clicked.connect(self.import_reviewed_media)
        actions.addWidget(self.import_button)

        self.sync_button = QPushButton("Sync Selected to Cloud")
        self.sync_button.clicked.connect(self.sync_selected)
        actions.addWidget(self.sync_button)
        self.retry_button = QPushButton("Retry Failed Sync")
        self.retry_button.clicked.connect(self.retry_failed)
        actions.addWidget(self.retry_button)
        layout.addLayout(actions)

        self.status_label = QLabel(
            "Cloud sync is idle. No files are transferred automatically unless "
            "the selected workspace has auto-sync enabled."
        )
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #aaaaaa;")
        layout.addWidget(self.status_label)

    def _selected_profile(self):
        profile_id = self.profile_combo.currentData()
        if profile_id is None:
            return None
        return self.profiles.get(int(profile_id))

    def _workspace(self, profile):
        default_dir = (
            get_data_directory()
            / "channels"
            / profile.youtube_channel_id
            / "workspace"
        )
        return self.workspaces.ensure_workspace(
            profile.profile_id,
            workspace_dir=default_dir,
        )

    def refresh_profiles(self):
        selected = self.profile_combo.currentData()
        profiles = self.profiles.list_profiles(enabled_only=False)
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for profile in profiles:
            self.profile_combo.addItem(
                f"{profile.display_name} ({profile.youtube_channel_id})",
                profile.profile_id,
            )
        if selected is not None:
            index = self.profile_combo.findData(selected)
            if index >= 0:
                self.profile_combo.setCurrentIndex(index)
        self.profile_combo.blockSignals(False)
        self.refresh_items()

    def refresh_items(self):
        profile = self._selected_profile()
        self.items_table.setRowCount(0)
        if profile is None:
            self.status_label.setText(
                "No channel profiles are registered. Connect a channel first."
            )
            return
        try:
            workspace = self._workspace(profile)
            directories = self.library.ensure_workspace(
                profile.profile_id,
                channel_id=profile.youtube_channel_id,
                display_name=profile.display_name,
                workspace_dir=workspace.workspace_dir,
            )
            items = self.library.list_items(profile.profile_id)
            jobs = self.library.list_sync_jobs(profile.profile_id)
            status_by_item = {}
            for job in jobs:
                status_by_item.setdefault(job.item_id, job.status)
            self.items_table.setRowCount(len(items))
            for row, item in enumerate(items):
                values = [
                    str(item.item_id),
                    item.media_kind,
                    item.library_path,
                    f"{item.size_bytes:,} bytes",
                    "Cleared / approved" if item.sync_eligible else "Not eligible",
                    status_by_item.get(item.item_id, "Not queued"),
                ]
                for column, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if column in {2, 5}:
                        cell.setToolTip(value)
                    if column == 0:
                        cell.setData(Qt.ItemDataRole.UserRole, item.item_id)
                    self.items_table.setItem(row, column, cell)
            self.status_label.setText(
                f"{len(items)} library item(s). Local folders ready at {directories['root']}. "
                f"Cloud auto-sync: {'enabled' if workspace.auto_sync_enabled else 'off'}."
            )
        except Exception as error:
            self.status_label.setText(f"Could not load channel library: {error}")

    def _storage_config(self, profile, workspace):
        if not workspace.storage_provider_key or not workspace.storage_bucket:
            raise ValueError("Assign a cloud provider and bucket in Channel Workspaces first.")
        service_name = f"YouTubeManagerAI.ChannelStorage.{profile.profile_id}"
        saved = keyring.get_password(service_name, "config")
        config_data = json.loads(saved) if saved else {}
        if config_data.get("provider_key") != workspace.storage_provider_key:
            raise ValueError(
                "Saved cloud credentials do not match the provider assigned to this channel."
            )
        required = ("endpoint_url", "region", "access_key", "secret_key")
        missing = [key for key in required if not config_data.get(key)]
        if missing:
            raise ValueError(
                "Cloud credentials are incomplete. Save the endpoint, region, "
                "access key, and secret key in Channel Workspaces."
            )
        return {
            "provider_key": workspace.storage_provider_key,
            "endpoint_url": config_data["endpoint_url"],
            "region": config_data["region"],
            "bucket": workspace.storage_bucket,
            "access_key": config_data["access_key"],
            "secret_key": config_data["secret_key"],
            "key_prefix": "",
        }

    def _enqueue_item(self, item, profile, workspace, *, manual=False):
        config = self._storage_config(profile, workspace)
        return self.library.enqueue_sync(
            item.item_id,
            provider_key=workspace.storage_provider_key,
            bucket=workspace.storage_bucket,
            object_prefix=workspace.storage_prefix,
            auto_sync_enabled=workspace.auto_sync_enabled,
            explicitly_requested=manual,
        )

    def add_local_asset(self):
        profile = self._selected_profile()
        if profile is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Add media asset to this channel library",
            "",
            "Media and project files (*.*)",
        )
        if not path:
            return
        kinds = ["videos", "thumbnails", "subtitles", "project_files"]
        kind, accepted = QInputDialog.getItem(
            self,
            "Library asset type",
            "Choose the destination library folder:",
            kinds,
            0,
            False,
        )
        if not accepted:
            return
        workspace = self._workspace(profile)
        try:
            item = self.library.add_media(
                profile.profile_id,
                path,
                media_kind=kind,
                workspace_dir=workspace.workspace_dir,
                channel_id=profile.youtube_channel_id,
                display_name=profile.display_name,
            )
            self.refresh_items()
            self.status_label.setText(
                f"Added local asset #{item.item_id}. It is stored locally and is not cloud-sync eligible "
                "until it is associated with a current Guardian-cleared/approved upload."
            )
        except Exception as error:
            QMessageBox.warning(
                self, "Could not add library asset", str(error)
            )

    def import_reviewed_media(self, profile_id=None):
        if profile_id is not None:
            index = self.profile_combo.findData(int(profile_id))
            if index >= 0:
                self.profile_combo.setCurrentIndex(index)
        profile = self._selected_profile()
        if profile is None:
            return
        workspace = self._workspace(profile)
        if not profile.enabled and workspace.auto_sync_enabled:
            self.status_label.setText(
                "This channel profile is disabled. Automatic cloud sync is blocked."
            )
            return
        jobs = self.database.get_all_queue_jobs(limit=5000)
        imported = 0
        queued = []
        errors = []
        for job in jobs:
            if job.get("channel_id") != profile.youtube_channel_id:
                continue
            if job.get("monetization_review_status") not in {"cleared", "approved"}:
                continue
            try:
                item = self.library.import_reviewed_queue_job(
                    int(job["id"]),
                    workspace_dir=workspace.workspace_dir,
                    channel_id=profile.youtube_channel_id,
                    display_name=profile.display_name,
                )
                imported += 1
                if workspace.auto_sync_enabled:
                    queued.append(
                        self._enqueue_item(item, profile, workspace, manual=False)
                    )
            except Exception as error:
                errors.append(f"Job {job.get('id')}: {error}")
        self.refresh_items()
        if queued:
            self._start_sync([job.job_id for job in queued])
        message = f"Imported {imported} Guardian-cleared/approved queue item(s)."
        if workspace.auto_sync_enabled and not queued:
            message += " Auto-sync is enabled, but no eligible items needed syncing."
        if errors:
            message += " Some items were skipped: " + "; ".join(errors[:3])
        self.status_label.setText(message)

    def sync_selected(self):
        profile = self._selected_profile()
        if profile is None:
            return
        selected_rows = sorted({
            index.row() for index in self.items_table.selectionModel().selectedRows()
        })
        if not selected_rows:
            QMessageBox.information(
                self, "Select library items",
                "Select one or more Guardian-cleared/approved library items first.",
            )
            return
        if not profile.enabled:
            self.status_label.setText(
                "This channel profile is disabled. Cloud sync is blocked."
            )
            return
        workspace = self._workspace(profile)
        job_ids = []
        errors = []
        for row in selected_rows:
            cell = self.items_table.item(row, 0)
            if cell is None:
                continue
            item_id = cell.data(Qt.ItemDataRole.UserRole)
            item = next(
                (entry for entry in self.library.list_items(profile.profile_id)
                 if entry.item_id == int(item_id)),
                None,
            )
            if item is None:
                continue
            try:
                job = self._enqueue_item(
                    item, profile, workspace, manual=True
                )
                job_ids.append(job.job_id)
            except Exception as error:
                errors.append(str(error))
        if job_ids:
            self._start_sync(job_ids)
        if errors:
            self.status_label.setText("Some items were not queued: " + "; ".join(errors[:3]))

    def retry_failed(self):
        profile = self._selected_profile()
        if profile is None:
            return
        selected_rows = sorted({
            index.row() for index in self.items_table.selectionModel().selectedRows()
        })
        if not selected_rows:
            QMessageBox.information(
                self, "Select library items",
                "Select the library items whose failed cloud syncs should be retried.",
            )
            return
        workspace = self._workspace(profile)
        selected_ids = set()
        for row in selected_rows:
            cell = self.items_table.item(row, 0)
            if cell is not None:
                selected_ids.add(int(cell.data(Qt.ItemDataRole.UserRole)))
        job_ids = []
        for job in self.library.list_sync_jobs(profile.profile_id):
            if job.item_id not in selected_ids or job.status != "failed":
                continue
            if (
                job.provider_key != workspace.storage_provider_key
                or job.bucket != workspace.storage_bucket
            ):
                continue
            try:
                self.library.retry_failed_sync(job.job_id)
                job_ids.append(job.job_id)
            except Exception:
                continue
        if not job_ids:
            self.status_label.setText(
                "No failed cloud-sync jobs were found for the selected items."
            )
            return
        self._start_sync(job_ids)

    def _start_sync(self, job_ids, profile_id=None):
        profile = (
            self.profiles.get(int(profile_id))
            if profile_id is not None
            else self._selected_profile()
        )
        if profile is None:
            return
        if not profile.enabled:
            self.status_label.setText(
                "This channel profile is disabled. Cloud sync is blocked."
            )
            return
        if self.sync_worker is not None and self.sync_worker.isRunning():
            for queued_profile_id, queued_ids in self.pending_sync_batches:
                if queued_profile_id == profile.profile_id:
                    queued_ids.extend(
                        job_id for job_id in job_ids if job_id not in queued_ids
                    )
                    break
            else:
                self.pending_sync_batches.append(
                    (profile.profile_id, list(dict.fromkeys(job_ids)))
                )
            self.status_label.setText(
                f"Queued {len(job_ids)} additional cloud-sync job(s) behind the active transfer."
            )
            return
        workspace = self._workspace(profile)
        try:
            config = self._storage_config(profile, workspace)
        except Exception as error:
            self.status_label.setText(f"Cloud sync not started: {error}")
            return
        self.sync_worker = CloudSyncWorker(
            self.database_path,
            self.library_root,
            config,
            job_ids,
        )
        self.sync_worker.finished_jobs.connect(self._sync_finished)
        self.sync_button.setEnabled(False)
        self.retry_button.setEnabled(False)
        self.import_button.setEnabled(False)
        self.status_label.setText(
            f"Synchronizing {len(job_ids)} item(s). Files are checksum-verified after upload."
        )
        self.sync_worker.start()

    def _sync_finished(self, outcomes):
        self.sync_button.setEnabled(True)
        self.retry_button.setEnabled(True)
        self.import_button.setEnabled(True)
        succeeded = sum(1 for item in outcomes if item.get("status") == "synced")
        failed = [item for item in outcomes if item.get("status") not in {"synced"}]
        self.refresh_items()
        self.status_label.setText(
            f"Cloud sync finished: {succeeded} verified; {len(failed)} failed. "
            + ("; ".join(str(item.get("error")) for item in failed[:3]) if failed else "")
        )
        if self.pending_sync_batches:
            pending_profile_id, pending_ids = self.pending_sync_batches.pop(0)
            QTimer.singleShot(
                0,
                lambda profile_id=pending_profile_id, job_ids=pending_ids:
                self._start_sync(job_ids, profile_id),
            )
