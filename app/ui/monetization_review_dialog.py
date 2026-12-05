"""Human review dialog for the local monetization-risk checklist."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from app.core.monetization_risk_checker import MonetizationRiskChecker


class MonetizationReviewDialog(QDialog):
    """Collect per-video rights/context declarations and require approval for high/unknown risk."""

    def __init__(self, job, parent=None):
        super().__init__(parent)
        self.job = dict(job)
        self.review_result = None
        self.checker = MonetizationRiskChecker()
        self.current_report = None
        self.current_inputs = {}

        self.setWindowTitle("Monetization Risk Review")
        self.setMinimumWidth(620)
        self.resize(700, 620)

        layout = QVBoxLayout(self)
        heading = QLabel(f"Review video: {self.job.get('title', '')}")
        heading.setWordWrap(True)
        heading.setStyleSheet("font-size: 15pt; font-weight: bold;")
        layout.addWidget(heading)

        explanation = QLabel(
            "Declare the source and rights context as accurately as possible. "
            "High and unknown risk require an explicit manual approval. "
            "This offline checklist cannot guarantee YouTube monetization."
        )
        explanation.setWordWrap(True)
        explanation.setStyleSheet("color: #bbbbbb;")
        layout.addWidget(explanation)

        form = QFormLayout()
        previous = self.job.get("monetization_inputs") or {}

        self.footage_source = QComboBox()
        self.footage_source.addItem("Unknown / not verified", "unknown")
        self.footage_source.addItem("Original footage", "original")
        self.footage_source.addItem("Third-party footage", "third_party")
        self.footage_source.addItem("Reused footage / compilation", "reused")
        self._set_combo_data(
            self.footage_source,
            previous.get("footage_source", "unknown"),
        )

        self.transformative_commentary = QCheckBox(
            "Substantial original commentary, criticism, or analysis is present"
        )
        self.transformative_commentary.setChecked(
            bool(previous.get("has_transformative_commentary", False))
        )

        self.music_rights = QCheckBox(
            "Music/audio usage rights are confirmed and documented"
        )
        self.music_rights.setChecked(
            bool(previous.get("music_rights_confirmed", False))
        )

        self.reused_content = QCheckBox("The video includes reused/third-party content")
        self.reused_content.setChecked(
            bool(previous.get("reused_content", False))
        )

        self.synthetic_disclosure = QCheckBox(
            "Altered or synthetic media disclosure may be required"
        )
        self.synthetic_disclosure.setChecked(
            bool(previous.get("synthetic_media_disclosure_needed", False))
        )

        self.policy_sensitive = QCheckBox(
            "The topic may require advertiser-friendly policy review"
        )
        self.policy_sensitive.setChecked(
            bool(previous.get("known_policy_sensitive_topic", False))
        )

        form.addRow("Footage source", self.footage_source)
        form.addRow(self.transformative_commentary)
        form.addRow(self.music_rights)
        form.addRow(self.reused_content)
        form.addRow(self.synthetic_disclosure)
        form.addRow(self.policy_sensitive)
        layout.addLayout(form)

        self.risk_label = QLabel()
        self.risk_label.setWordWrap(True)
        self.risk_label.setStyleSheet("font-size: 12pt; font-weight: bold;")
        layout.addWidget(self.risk_label)

        self.findings_view = QTextEdit()
        self.findings_view.setReadOnly(True)
        self.findings_view.setMinimumHeight(190)
        layout.addWidget(self.findings_view)

        notes_label = QLabel("Reviewer notes (optional)")
        layout.addWidget(notes_label)
        self.notes_input = QTextEdit()
        self.notes_input.setMaximumHeight(65)
        self.notes_input.setPlaceholderText(
            "Record license details, source notes, or reasons for approval..."
        )
        layout.addWidget(self.notes_input)

        buttons = QHBoxLayout()
        self.clear_button = QPushButton("Clear & Queue")
        self.clear_button.clicked.connect(self._clear_and_queue)
        self.approve_button = QPushButton("Approve High/Unknown Risk")
        self.approve_button.clicked.connect(self._approve_and_queue)
        self.reject_button = QPushButton("Reject Video")
        self.reject_button.clicked.connect(self._reject_video)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.clear_button)
        buttons.addWidget(self.approve_button)
        buttons.addWidget(self.reject_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

        self.footage_source.currentIndexChanged.connect(self.refresh_report)
        self.transformative_commentary.stateChanged.connect(self.refresh_report)
        self.music_rights.stateChanged.connect(self.refresh_report)
        self.reused_content.stateChanged.connect(self.refresh_report)
        self.synthetic_disclosure.stateChanged.connect(self.refresh_report)
        self.policy_sensitive.stateChanged.connect(self.refresh_report)

        self.refresh_report()

    @staticmethod
    def _set_combo_data(combo, value):
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _collect_inputs(self):
        return {
            "footage_source": self.footage_source.currentData(),
            "has_transformative_commentary": self.transformative_commentary.isChecked(),
            "music_rights_confirmed": self.music_rights.isChecked(),
            "reused_content": self.reused_content.isChecked(),
            "synthetic_media_disclosure_needed": self.synthetic_disclosure.isChecked(),
            "known_policy_sensitive_topic": self.policy_sensitive.isChecked(),
        }

    def refresh_report(self, *_):
        self.current_inputs = self._collect_inputs()
        report = self.checker.evaluate(
            title=self.job.get("title", ""),
            description=self.job.get("description") or "",
            **self.current_inputs,
        )
        self.current_report = report
        level = report.overall_level.value.upper()
        self.risk_label.setText(f"Overall heuristic risk: {level}")

        lines = []
        for finding in report.findings:
            lines.append(
                f"[{finding.level.value.upper()}] {finding.message}\n"
                f"Recommendation: {finding.recommendation}"
            )
        lines.append(report.disclaimer)
        self.findings_view.setPlainText("\n\n".join(lines))

        requires_approval = level in {"HIGH", "UNKNOWN"}
        self.clear_button.setVisible(not requires_approval)
        self.approve_button.setVisible(requires_approval)

    def _result(self, review_status):
        report = self.current_report
        report_data = {
            "overall_level": report.overall_level.value,
            "findings": [
                {
                    "key": item.key,
                    "level": item.level.value,
                    "message": item.message,
                    "recommendation": item.recommendation,
                }
                for item in report.findings
            ],
            "disclaimer": report.disclaimer,
        }
        self.review_result = {
            "risk_level": report.overall_level.value,
            "report": report_data,
            "inputs": dict(self.current_inputs),
            "review_status": review_status,
            "notes": self.notes_input.toPlainText().strip(),
        }
        self.accept()

    def _clear_and_queue(self):
        self._result("cleared")

    def _approve_and_queue(self):
        confirmation = QMessageBox.warning(
            self,
            "Approve high/unknown risk",
            (
                "This video has a HIGH or UNKNOWN heuristic monetization risk. "
                "Approving it allows the upload to proceed, but does not confirm "
                "copyright permission or guarantee monetization. Continue?"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation == QMessageBox.StandardButton.Yes:
            self._result("approved")

    def _reject_video(self):
        confirmation = QMessageBox.question(
            self,
            "Reject video",
            "Reject this video from the upload queue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation == QMessageBox.StandardButton.Yes:
            self._result("rejected")
