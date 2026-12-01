"""SafeFileOrganizer companion HUD entry point."""

from __future__ import annotations

import argparse
import os
import runpy
import sys
from pathlib import Path
from typing import Callable

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QModelIndex, QThread, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from companion.bridge import (
    BridgeError,
    CliResult,
    CoreBridge,
    ManifestInfo,
    parse_manifest,
)
from companion.overlay import (
    ArmyOverlay,
    discover_themes,
    find_explorer_rect,
    load_theme,
)
from companion.review import describe_operation
from companion.sandbox import create_demo_sandbox
from companion.simulation import ArmySimulation


class ReviewCardDelegate(QStyledItemDelegate):
    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        title, _, detail = str(
            index.data(Qt.ItemDataRole.DisplayRole) or ""
        ).partition("\n")
        card = option.rect.adjusted(2, 2, -2, -2)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#dce4ef"), 1))
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(card, 8, 8)

        title_font = QFont(option.font)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor("#1e293b"))
        title = option.fontMetrics.elidedText(
            title, Qt.TextElideMode.ElideMiddle, card.width() - 24
        )
        painter.drawText(
            card.adjusted(12, 5, -10, -31),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title,
        )

        detail_font = QFont(option.font)
        detail_font.setPointSize(max(8, detail_font.pointSize() - 1))
        painter.setFont(detail_font)
        painter.setPen(QColor("#52627a"))
        detail = option.fontMetrics.elidedText(
            detail, Qt.TextElideMode.ElideRight, card.width() - 24
        )
        painter.drawText(
            card.adjusted(12, 28, -10, -5),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            detail,
        )
        painter.restore()

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QSize:
        del index
        return QSize(option.rect.width(), 62)


class ConfirmationDialog(QDialog):
    def __init__(self, phrase: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Confirm file changes")
        self.setModal(True)
        self.phrase = phrase
        layout = QVBoxLayout(self)
        if phrase == "MOVE FILES":
            message = (
                "This will move the files listed in your preview into folders. "
                "It will not delete them.\n"
                "To continue, type the exact words shown below."
            )
        else:
            message = (
                "This will restore files listed in your restore preview.\n"
                "To continue, type the exact words shown below."
            )
        layout.addWidget(QLabel(message))
        self.entry = QLineEdit(self)
        self.entry.setPlaceholderText(phrase)
        layout.addWidget(self.entry)
        buttons = QHBoxLayout()
        self.confirm = QPushButton("Continue", self)
        self.confirm.setEnabled(False)
        cancel = QPushButton("Cancel", self)
        self.entry.textChanged.connect(
            lambda value: self.confirm.setEnabled(value == self.phrase)
        )
        self.confirm.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        buttons.addWidget(self.confirm)
        layout.addLayout(buttons)


class CliWorker(QThread):
    completed = Signal(str, object)
    failed = Signal(str, str)

    def __init__(self, operation: str, work: Callable[[], CliResult]) -> None:
        super().__init__()
        self.operation = operation
        self.work = work

    def run(self) -> None:
        try:
            result = self.work()
        except BridgeError as exc:
            self.failed.emit(self.operation, str(exc))
            return
        self.completed.emit(self.operation, result)


class ControlWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.bridge = CoreBridge()
        self.simulation = ArmySimulation()
        self.theme_paths = discover_themes(
            self.bridge.resource_root() / "companion" / "themes"
        )
        self.selected_manifest: Path | None = None
        self.last_preview: ManifestInfo | None = None
        self.preview_root: str | None = None
        self.last_undo_preview: Path | None = None
        self.worker: CliWorker | None = None
        self.overlay: ArmyOverlay | None = None
        self.setWindowTitle("SafeFileOrganizer Companion")
        self.setMinimumSize(600, 620)
        self.resize(740, 800)
        self._build_ui()
        self._start_overlay()

    def _build_ui(self) -> None:
        self.setStyleSheet("""
            QMainWindow, QScrollArea { background: #f4f7fb; color: #172033;
                border: none; }
            QWidget#mainContent { background: #f4f7fb; }
            QLabel { color: #334155; }
            QLabel#pageTitle { color: #13213a; font-size: 23px; font-weight: 700; }
            QLabel#intro { color: #52627a; font-size: 13px; }
            QLabel#sectionHint { color: #52627a; }
            QLabel#resultSummary { color: #173b2a; background: #e8f7ee;
                border: 1px solid #b7e4c7; border-radius: 8px; padding: 10px; }
            QGroupBox { background: #ffffff; border: 1px solid #dce4ef;
                border-radius: 10px; margin-top: 12px; padding: 16px 14px 12px;
                font-size: 14px; font-weight: 650; color: #1e2d45; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px;
                padding: 0 5px; background: #ffffff; }
            QLineEdit, QPlainTextEdit { background: #ffffff; color: #1e293b;
                border: 1px solid #cbd5e1; border-radius: 7px; padding: 9px; }
            QLineEdit { min-height: 24px; }
            QPlainTextEdit { font-size: 13px; }
            QListWidget { background: transparent; border: none; }
            QPushButton { background: #ffffff; color: #24334b;
                border: 1px solid #cbd5e1; border-radius: 7px;
                min-height: 40px; padding: 0 14px; font-weight: 600; }
            QPushButton:hover { background: #f1f5f9; border-color: #94a3b8; }
            QPushButton:disabled { color: #94a3b8; background: #edf1f6;
                border-color: #e2e8f0; }
            QPushButton#primaryAction { background: #2563eb; color: #ffffff;
                border-color: #2563eb; font-size: 15px; }
            QPushButton#primaryAction:hover { background: #1d4ed8; }
            QPushButton#primaryAction:disabled { background: #a9bfdc;
                border-color: #a9bfdc; color: #f8fafc; }
            QToolButton { color: #315b91; border: none; text-align: left;
                padding: 8px 2px; font-weight: 600; }
            QToolButton:hover { color: #1d4ed8; }
        """)
        central = QWidget(self)
        central.setObjectName("mainContent")
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(10)

        title = QLabel("Organize your files")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        intro = QLabel(
            "Choose a folder and preview the plan. Your files stay where they "
            "are until you review the results and confirm."
        )
        intro.setObjectName("intro")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        folder_group = QGroupBox("1  Choose a folder", central)
        folder_layout = QVBoxLayout(folder_group)
        folder_hint = QLabel(
            "Pick one folder to review. SafeFileOrganizer will check its files "
            "and suggest folders for them."
        )
        folder_hint.setWordWrap(True)
        folder_layout.addWidget(folder_hint)
        root_row = QHBoxLayout()
        self.root_entry = QLineEdit(self)
        self.root_entry.setReadOnly(True)
        self.root_entry.setPlaceholderText("No folder selected")
        self.root_entry.textChanged.connect(self._root_changed)
        browse_root = QPushButton("Choose folder…", self)
        self.browse_root_button = browse_root
        browse_root.clicked.connect(self._browse_root)
        root_row.addWidget(self.root_entry)
        root_row.addWidget(browse_root)
        folder_layout.addLayout(root_row)
        practice_row = QHBoxLayout()
        practice_hint = QLabel(
            "Try made-up files, including duplicates, an empty folder, and "
            "large size examples."
        )
        practice_hint.setObjectName("sectionHint")
        practice_hint.setWordWrap(True)
        practice_row.addWidget(practice_hint, 1)
        self.sandbox_button = QPushButton("Generate Test Sandbox", self)
        self.sandbox_button.clicked.connect(self._create_sandbox)
        practice_row.addWidget(self.sandbox_button)
        folder_layout.addLayout(practice_row)
        layout.addWidget(folder_group)

        preview_group = QGroupBox("2  Preview the plan", central)
        preview_layout = QVBoxLayout(preview_group)
        preview_hint = QLabel(
            "Preview only reads and reports. It does not move or remove files."
        )
        preview_hint.setWordWrap(True)
        preview_layout.addWidget(preview_hint)
        self.preview_button = QPushButton("Preview this folder", self)
        self.preview_button.setObjectName("primaryAction")
        self.preview_button.setEnabled(False)
        self.preview_button.clicked.connect(self._preview)
        preview_layout.addWidget(self.preview_button)
        layout.addWidget(preview_group)

        result_group = QGroupBox("Your file review tray", central)
        result_layout = QVBoxLayout(result_group)
        self.result_summary = QLabel(
            "Your results will appear here. Cards are virtual previews; your "
            "files stay in their folder."
        )
        self.result_summary.setObjectName("resultSummary")
        self.result_summary.setWordWrap(True)
        result_layout.addWidget(self.result_summary)
        review_hint = QLabel(
            "Cards help you review the full plan. They do not select individual "
            "files; Organize applies the complete preview."
        )
        review_hint.setObjectName("sectionHint")
        review_hint.setWordWrap(True)
        result_layout.addWidget(review_hint)
        self.output = QListWidget(self)
        self.output.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.output.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        self.output.setItemDelegate(ReviewCardDelegate(self.output))
        self.output.setSpacing(3)
        self.output.setMinimumHeight(190)
        result_layout.addWidget(self.output)
        self.technical_toggle = QToolButton(self)
        self.technical_toggle.setText("Show technical details")
        self.technical_toggle.setCheckable(True)
        self.technical_toggle.setEnabled(False)
        self.technical_toggle.toggled.connect(self._toggle_technical_details)
        result_layout.addWidget(self.technical_toggle)
        self.technical_output = QPlainTextEdit(self)
        self.technical_output.setReadOnly(True)
        self.technical_output.setMaximumHeight(150)
        self.technical_output.hide()
        result_layout.addWidget(self.technical_output)
        layout.addWidget(result_group, 1)

        organize_group = QGroupBox("3  Organize (optional)", central)
        organize_layout = QVBoxLayout(organize_group)
        organize_layout.addWidget(QLabel(
            "Only continue after reviewing the preview. You will be asked to "
            "confirm before any files move."
        ))
        self.apply_button = QPushButton("Organize these files…", self)
        self.apply_button.setObjectName("primaryAction")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._apply)
        organize_layout.addWidget(self.apply_button)
        layout.addWidget(organize_group)

        self.advanced_toggle = QToolButton(self)
        self.advanced_toggle.setText("Advanced: restore a previous run")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        layout.addWidget(self.advanced_toggle)
        self.advanced_panel = QWidget(self)
        undo_layout = QVBoxLayout(self.advanced_panel)
        undo_layout.setContentsMargins(0, 0, 0, 0)
        undo_layout.addWidget(QLabel(
            "Choose a previous successful run, preview what can be restored, "
            "then confirm the restore."
        ))
        undo_row = QHBoxLayout()
        self.browse_manifest_button = QPushButton("Choose previous run…", self)
        self.browse_manifest_button.clicked.connect(self._browse_manifest)
        self.manifest_label = QLabel("No previous run selected", self)
        self.manifest_label.setWordWrap(True)
        undo_row.addWidget(self.browse_manifest_button)
        undo_row.addWidget(self.manifest_label, 1)
        undo_layout.addLayout(undo_row)
        undo_buttons = QHBoxLayout()
        self.undo_preview_button = QPushButton("Preview restore", self)
        self.undo_preview_button.setEnabled(False)
        self.undo_preview_button.clicked.connect(self._preview_undo)
        self.undo_apply_button = QPushButton("Restore files…", self)
        self.undo_apply_button.setEnabled(False)
        self.undo_apply_button.clicked.connect(self._apply_undo)
        undo_buttons.addWidget(self.undo_preview_button)
        undo_buttons.addWidget(self.undo_apply_button)
        undo_layout.addLayout(undo_buttons)
        self.advanced_panel.hide()
        layout.addWidget(self.advanced_panel)

        controls = QGroupBox("Cute Army desktop overlay", central)
        controls_layout = QVBoxLayout(controls)
        controls_hint = QLabel(
            "The characters are visual only. Tap a crate to rally helpers, "
            "poke an idle agent, or drag the review portal."
        )
        controls_hint.setWordWrap(True)
        controls_layout.addWidget(controls_hint)
        overlay_controls = QHBoxLayout()
        self.overlay_toggle = QCheckBox("Show interactive overlay", self)
        self.overlay_toggle.setChecked(True)
        self.overlay_toggle.toggled.connect(self._toggle_overlay)
        overlay_controls.addWidget(self.overlay_toggle)
        self.intensity_toggle = QCheckBox("Swarm intensity", self)
        self.intensity_toggle.setChecked(True)
        self.intensity_toggle.toggled.connect(self._set_intensity)
        overlay_controls.addWidget(self.intensity_toggle)
        self.tap_boost_toggle = QCheckBox("Tap-Boost reticle", self)
        self.tap_boost_toggle.toggled.connect(self._set_tap_boost)
        overlay_controls.addWidget(self.tap_boost_toggle)
        controls_layout.addLayout(overlay_controls)
        theme_row = QHBoxLayout()
        theme_row.addWidget(QLabel("Offline theme", self))
        self.theme_selector = QComboBox(self)
        self.theme_selector.addItems(list(self.theme_paths))
        self.theme_selector.currentTextChanged.connect(self._change_theme)
        theme_row.addWidget(self.theme_selector, 1)
        self.explorer_button = QPushButton("Align portal to File Explorer", self)
        self.explorer_button.clicked.connect(self._align_to_explorer)
        theme_row.addWidget(self.explorer_button)
        controls_layout.addLayout(theme_row)
        layout.addWidget(controls)
        self.status = QLabel("Ready. Your files have not been changed.", self)
        self.status.setObjectName("sectionHint")
        layout.addWidget(self.status)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(central)
        self.setCentralWidget(scroll)

    def _start_overlay(self) -> None:
        theme_file = self.theme_paths[self.theme_selector.currentText()]
        theme = load_theme(theme_file)
        self.overlay = ArmyOverlay(self.simulation, theme["colors"])
        screen = QApplication.primaryScreen()
        if screen is not None:
            area = screen.virtualGeometry()
            self.overlay.setGeometry(area)
            self.simulation.set_viewport(area.width(), area.height())
            self.simulation.begin_operations([], area.width(), area.height())
        self.overlay.show()

    def _animate_operations(self, operations) -> None:
        self.simulation.begin_operations(operations)

    def _change_theme(self, name: str) -> None:
        if self.overlay is None or name not in self.theme_paths:
            return
        try:
            theme = load_theme(self.theme_paths[name])
            self.overlay.set_theme(theme["colors"])
        except RuntimeError as exc:
            self._show_error(str(exc))

    def _set_intensity(self, swarm: bool) -> None:
        self.simulation.set_intensity("swarm" if swarm else "chill")

    def _set_tap_boost(self, enabled: bool) -> None:
        if self.overlay is not None:
            self.overlay.set_tap_boost(enabled)

    def _align_to_explorer(self) -> None:
        if self.overlay is None:
            return
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if screen is None:
            self._show_error("No desktop screen is available.")
            return
        try:
            explorer = find_explorer_rect(screen.devicePixelRatio())
        except (OSError, ValueError) as exc:
            self._show_error("File Explorer alignment failed: %s" % exc)
            return
        if explorer is None:
            QMessageBox.information(
                self, "File Explorer not found",
                "Open a File Explorer window, then try alignment again.",
            )
            return
        origin = self.overlay.geometry().topLeft()
        self.simulation.portal_x = min(
            max(75.0, explorer.right() - origin.x() - 90.0),
            self.overlay.width() - 75.0,
        )
        self.simulation.portal_y = min(
            max(80.0, explorer.bottom() - origin.y() - 74.0),
            self.overlay.height() - 60.0,
        )
        self.overlay.refresh_interaction_mask()
        self.status.setText(
            "The visual review portal is aligned to File Explorer. "
            "No files were changed."
        )

    def _browse_root(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Choose a folder to preview"
        )
        if directory:
            self.root_entry.setText(directory)
            self.apply_button.setEnabled(False)
            self.last_preview = None
            self.preview_root = None

    def _root_changed(self, value: str) -> None:
        self.preview_button.setEnabled(bool(value.strip()))
        self.last_preview = None
        self.preview_root = None
        self.apply_button.setEnabled(False)
        self.status.setText("Folder changed. Preview again before organizing.")
        self.result_summary.setText(
            "Choose a folder and preview it. Nothing changes during a preview."
        )
        self.output.clear()
        self.technical_output.clear()
        self.technical_toggle.setChecked(False)
        self.technical_toggle.setEnabled(False)

    def _browse_manifest(self) -> None:
        try:
            output_dir = self.bridge.output_directory()
        except BridgeError as exc:
            self._show_error(str(exc))
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Choose an apply manifest",
            str(output_dir),
            "SafeFileOrganizer manifests (manifest_*.json)",
        )
        if not filename:
            return
        try:
            path = self.bridge.validate_manifest_path(Path(filename))
            info = parse_manifest(path)
        except BridgeError as exc:
            self._show_error(str(exc))
            return
        if info.mode not in {"apply", "apply-interrupted",
                             "apply-aborted-journal-open-failure",
                             "apply-aborted-journal-write-failure"}:
            self._show_error("Choose a manifest produced by an apply run.")
            return
        self.selected_manifest = path
        self.last_undo_preview = None
        self.undo_preview_button.setEnabled(True)
        self.undo_apply_button.setEnabled(False)
        self.manifest_label.setText(
            "%s  (%d file(s) moved in that run)" %
            (path.name, info.count("Completed"))
        )

    def _preview(self) -> None:
        root_text = self.root_entry.text().strip()
        if not root_text:
            self._show_error("Choose a folder before previewing.")
            return
        root = Path(root_text)
        self.last_preview = None
        self.preview_root = None
        self.apply_button.setEnabled(False)
        self.result_summary.setText("Preparing a read-only preview…")
        self.output.clear()
        self._start_work("preview", lambda: self.bridge.preview(root))

    def _confirm(self, phrase: str) -> bool:
        dialog = ConfirmationDialog(phrase, self)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _apply(self) -> None:
        root_text = self.root_entry.text().strip()
        if (self.last_preview is None or not root_text
                or self.preview_root != root_text):
            self._show_error("Run a fresh dry-run for the selected folder first.")
            return
        root = Path(root_text)
        if not self._confirm("MOVE FILES"):
            return
        self.last_preview = None
        self.preview_root = None
        self.apply_button.setEnabled(False)
        self._start_work(
            "apply",
            lambda: self.bridge.apply(root, "MOVE FILES"),
        )

    def _preview_undo(self) -> None:
        if self.selected_manifest is None:
            self._show_error("Choose a previous run first.")
            return
        self.last_undo_preview = None
        self.undo_apply_button.setEnabled(False)
        manifest = self.selected_manifest
        self._start_work(
            "undo-preview",
            lambda: self.bridge.preview_undo(manifest),
        )

    def _apply_undo(self) -> None:
        if self.selected_manifest is None:
            self._show_error("Choose a previous run first.")
            return
        if self.last_undo_preview != self.selected_manifest:
            self._show_error("Preview the restore for this run before continuing.")
            return
        if not self._confirm("RESTORE FILES"):
            return
        manifest = self.selected_manifest
        self.last_undo_preview = None
        self.undo_apply_button.setEnabled(False)
        self._start_work(
            "undo-apply",
            lambda: self.bridge.apply_undo(manifest, "RESTORE FILES"),
        )

    def _start_work(self, operation: str, work: Callable[[], CliResult]) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        self._set_busy(True)
        self.status.setText("Running core CLI — this may take a while.")
        self.worker = CliWorker(operation, work)
        self.worker.completed.connect(self._work_completed)
        self.worker.failed.connect(self._work_failed)
        self.worker.finished.connect(lambda: self._set_busy(False))
        self.worker.start()

    def _work_completed(self, operation: str, result: CliResult) -> None:
        text = result.stdout
        if result.stderr:
            text += ("\n" if text else "") + result.stderr
        self.technical_output.setPlainText(
            text or "(The core CLI produced no technical details.)"
        )
        self.technical_toggle.setChecked(False)
        self.technical_toggle.setEnabled(bool(text))
        self.output.clear()
        if operation in {"preview", "undo-preview"} and result.returncode == 0:
            self.status.setText("Preview finished. Your files have not changed.")
        elif result.returncode == 0:
            self.status.setText("The operation finished successfully.")
        else:
            self.status.setText(
                "The operation could not be completed. Review the details below."
            )
        self.apply_button.setEnabled(False)
        if operation == "preview" and result.returncode == 0:
            if len(result.new_manifests) != 1:
                self.status.setText("The preview could not be verified.")
                self.result_summary.setText(
                    "We couldn't verify the preview. No files have been moved."
                )
                self._show_error(
                    "Preview completed, but no unique new manifest was found. "
                    "Inspect the CLI output before continuing."
                )
                return
            try:
                self.last_preview = parse_manifest(result.new_manifests[0])
            except BridgeError as exc:
                self.status.setText("The preview could not be verified.")
                self.result_summary.setText(
                    "We couldn't verify the preview. No files have been moved."
                )
                self._show_error(str(exc))
                return
            if self.last_preview.mode != "dry-run":
                self.last_preview = None
                self.status.setText("The preview could not be verified.")
                self.result_summary.setText(
                    "We couldn't verify the preview. No files have been moved."
                )
                self._show_error(
                    "The core did not return a dry-run preview. Review the "
                    "technical details before continuing."
                )
                return
            self.preview_root = self.root_entry.text().strip()
            planned = self.last_preview.count("Planned")
            skipped = self.last_preview.count("Skipped")
            self.result_summary.setText(
                "We found %d file(s) to organize and %d to leave as they are. "
                "Nothing has moved." % (planned, skipped)
                if planned else
                "No files need organizing in this folder. Nothing has changed."
            )
            self._populate_review_cards(self.last_preview)
            self.apply_button.setEnabled(
                planned > 0 and bool(self.preview_root)
            )
            self._animate_operations(
                operation for operation in self.last_preview.operations
                if operation.status == "Planned"
            )
            self.status.setText(
                "Preview ready. Your files have not been changed."
            )
        elif operation == "undo-preview" and result.returncode == 0:
            if len(result.new_manifests) != 1:
                self.status.setText("The restore preview could not be verified.")
                self._show_error(
                    "The restore preview did not produce one clear result. "
                    "Review the technical details before continuing."
                )
                return
            try:
                preview = parse_manifest(result.new_manifests[0])
            except BridgeError as exc:
                self.status.setText("The restore preview could not be verified.")
                self._show_error(str(exc))
                return
            if preview.mode != "undo-preview":
                self.status.setText("The restore preview could not be verified.")
                self._show_error(
                    "The core did not return a restore preview. "
                    "Review the technical details before continuing."
                )
                return
            restorable = preview.count("Completed")
            self.last_undo_preview = (
                self.selected_manifest if restorable > 0 else None
            )
            self.result_summary.setText(
                "%d file(s) can be restored. Nothing has been changed yet."
                % restorable
                if restorable else
                "There are no files available to restore from this run."
            )
            self._populate_review_cards(preview)
            self.undo_apply_button.setEnabled(restorable > 0)
            self._animate_operations(
                operation for operation in preview.operations
                if operation.status == "Completed"
            )
        elif operation in {"apply", "undo-apply"} and result.returncode == 0:
            expected_mode = "apply" if operation == "apply" else "undo"
            if len(result.new_manifests) != 1:
                self.result_summary.setText(
                    "The operation finished, but its result could not be "
                    "verified. Check the technical details."
                )
                self._show_error(
                    "The core did not produce one clear result manifest. "
                    "Do not assume the operation completed as expected."
                )
                return
            try:
                manifest = parse_manifest(result.new_manifests[0])
            except BridgeError as exc:
                self._show_error(str(exc))
                return
            if manifest.mode != expected_mode:
                self._show_error(
                    "The operation result could not be verified. "
                    "Review the technical details before continuing."
                )
                return
            completed = manifest.count(
                "Completed" if operation == "apply" else "Reversed"
            )
            label = "moved" if operation == "apply" else "restored"
            self.result_summary.setText(
                "%d file(s) %s. The operation has finished." %
                (completed, label)
            )
            self._populate_review_cards(manifest)
            target_status = "Completed" if operation == "apply" else "Reversed"
            self._animate_operations(
                action for action in manifest.operations
                if action.status == target_status
            )
        elif result.returncode != 0:
            if operation in {"preview", "undo-preview"}:
                message = (
                    "The preview could not be completed. Preview does not "
                    "change files; review the details before trying again."
                )
            else:
                message = (
                    "The operation reported a problem. Some files may have "
                    "been changed; check the report before trying again."
                )
            self.result_summary.setText(message)
            self.output.clear()
            QMessageBox.warning(
                self,
                "SafeFileOrganizer needs your attention",
                "SafeFileOrganizer reported a problem. Review the details "
                "below before trying again.",
            )

    def _populate_review_cards(self, manifest: ManifestInfo) -> None:
        self.output.clear()
        for operation in manifest.operations:
            title, detail = describe_operation(operation, manifest.mode)
            item = QListWidgetItem("%s\n%s" % (title, detail))
            item.setSizeHint(QSize(0, 62))
            item.setToolTip(operation.source)
            self.output.addItem(item)

    def _toggle_technical_details(self, expanded: bool) -> None:
        self.technical_output.setVisible(expanded)
        self.technical_toggle.setText(
            "Hide technical details" if expanded else "Show technical details"
        )

    def _toggle_advanced(self, expanded: bool) -> None:
        self.advanced_panel.setVisible(expanded)
        self.advanced_toggle.setText(
            "Advanced: hide restore options"
            if expanded else "Advanced: restore a previous run"
        )

    def _work_failed(self, operation: str, message: str) -> None:
        self.status.setText("%s could not be completed." % operation)
        self._show_error(message)

    def _set_busy(self, busy: bool) -> None:
        for widget in (
            self.preview_button,
            self.apply_button,
            self.undo_preview_button,
            self.undo_apply_button,
            self.browse_manifest_button,
            self.advanced_toggle,
            self.sandbox_button,
            self.root_entry,
            self.browse_root_button,
            self.intensity_toggle,
            self.tap_boost_toggle,
            self.theme_selector,
            self.explorer_button,
        ):
            widget.setEnabled(not busy)
        if not busy and self.last_preview is not None:
            self.apply_button.setEnabled(
                self.last_preview.count("Planned") > 0
                and self.preview_root == self.root_entry.text().strip()
            )
        if not busy:
            self.preview_button.setEnabled(bool(self.root_entry.text().strip()))
            self.undo_preview_button.setEnabled(
                self.selected_manifest is not None
            )
            self.undo_apply_button.setEnabled(
                self.selected_manifest is not None
                and self.last_undo_preview == self.selected_manifest
            )

    def _toggle_overlay(self, enabled: bool) -> None:
        if self.overlay is not None:
            self.overlay.setVisible(enabled)

    def _create_sandbox(self) -> None:
        try:
            sandbox = create_demo_sandbox()
        except (OSError, RuntimeError, ValueError) as exc:
            self._show_error("Sandbox could not be created: %s" % exc)
            return
        self.root_entry.setText(str(sandbox))
        self.status.setText(
            "Safe demo data created in a new folder. Starting dry-run preview…"
        )
        QTimer.singleShot(150, self._preview)

    def start_demo(self) -> None:
        self._create_sandbox()

    def _show_error(self, message: str) -> None:
        QMessageBox.warning(self, "SafeFileOrganizer Companion", message)

    def closeEvent(self, event) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(
                self,
                "CLI operation in progress",
                "Wait for the SafeFileOrganizer CLI operation to finish "
                "before closing this window.",
            )
            event.ignore()
            return
        if self.overlay is not None:
            self.overlay.close()
        super().closeEvent(event)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--core-cli":
        engine_path = CoreBridge.resource_root() / "organize_cleanup.py"
        if not engine_path.is_file():
            raise RuntimeError("Bundled organize_cleanup.py was not found.")
        sys.argv = [str(engine_path), *sys.argv[2:]]
        if sys.stdout is None:
            sys.stdout = os.fdopen(
                1, "w", encoding="utf-8", errors="replace", closefd=False
            )
        if sys.stderr is None:
            sys.stderr = os.fdopen(
                2, "w", encoding="utf-8", errors="replace", closefd=False
            )
        runpy.run_path(str(engine_path), run_name="__main__")
        return 0

    parser = argparse.ArgumentParser(description="SafeFileOrganizer Companion")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="create a fresh safe sandbox and start a dry-run preview",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="verify packaged resources and themes, then exit",
    )
    args = parser.parse_args()
    if args.smoke:
        return smoke_check()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("SafeFileOrganizer Companion")
    window = ControlWindow()
    window.show()
    if args.demo:
        QTimer.singleShot(150, window.start_demo)
    return app.exec()


def smoke_check() -> int:
    resource_root = CoreBridge.resource_root()
    theme_root = resource_root / "companion" / "themes"
    discover_themes(theme_root)
    if not (resource_root / "organize_cleanup.py").is_file():
        raise RuntimeError("Bundled organize_cleanup.py was not found.")
    if not (resource_root / "config.json").is_file():
        raise RuntimeError("Bundled config.json was not found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
