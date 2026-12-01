"""Procedural, selectively interactive Qt overlay for the virtual courier army."""

from __future__ import annotations

import ctypes
import json
import math
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QRegion
from PySide6.QtWidgets import QWidget

from companion.simulation import ArmySimulation, UnitState


DEFAULT_COLORS = {
    "soldier": "#A7F3D0",
    "outline": "#14532D",
    "item": "#FEF3C7",
    "caption": "#F9FAFB",
    "portal": "#93C5FD",
    "base": "#FDE68A",
    "crate": "#FCD34D",
    "heavy": "#F59E0B",
    "boss": "#EF4444",
    "sparkle": "#FDE047",
    "dust": "#D6D3D1",
    "emote": "#2563EB",
    "ribbon_pdf": "#EF4444",
    "ribbon_image": "#A855F7",
    "ribbon_video": "#F97316",
    "ribbon_archive": "#14B8A6",
    "ribbon_text": "#3B82F6",
    "ribbon_default": "#64748B",
    "badge": "#DC2626",
}


def load_theme(theme_path: Path) -> dict[str, Any]:
    try:
        theme = json.loads(theme_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("Cannot read the offline theme: %s" % exc) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("Offline theme is invalid JSON: %s" % exc) from exc
    if not isinstance(theme, dict) or not isinstance(theme.get("colors"), dict):
        raise RuntimeError("Offline theme must define a colors object.")
    if not isinstance(theme.get("name"), str) or not theme["name"].strip():
        raise RuntimeError("Offline theme must define a non-empty name.")
    if not isinstance(theme.get("version"), int) or isinstance(theme["version"], bool):
        raise RuntimeError("Offline theme version must be an integer.")
    colors = dict(DEFAULT_COLORS)
    for key, value in theme["colors"].items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise RuntimeError("Offline theme colors must be named strings.")
        colors[key] = value
    if any(not isinstance(colors.get(key), str) for key in ("soldier", "outline", "item", "caption")):
        raise RuntimeError("Offline theme is missing required color values.")
    if any(not QColor(value).isValid() for value in colors.values()):
        raise RuntimeError("Offline theme contains an invalid color.")
    result = dict(theme)
    result["colors"] = colors
    return result


def discover_themes(theme_root: Path) -> dict[str, Path]:
    themes: dict[str, Path] = {}
    try:
        directories = sorted(theme_root.iterdir(), key=lambda path: path.name.casefold())
    except OSError as exc:
        raise RuntimeError("Cannot list offline themes: %s" % exc) from exc
    for directory in directories:
        if not directory.is_dir() or directory.is_symlink():
            continue
        theme_file = directory / "theme.json"
        if not theme_file.is_file() or theme_file.is_symlink():
            continue
        theme = load_theme(theme_file)
        name = theme["name"]
        if name in themes:
            raise RuntimeError("Offline theme names must be unique: %s" % name)
        themes[name] = theme_file
    if not themes:
        raise RuntimeError("No valid offline themes were found.")
    return themes


def find_explorer_rect(device_pixel_ratio: float) -> QRect | None:
    """Return a File Explorer window rect in Qt logical pixels on Windows."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    if not math.isfinite(device_pixel_ratio) or device_pixel_ratio <= 0:
        raise ValueError("device_pixel_ratio must be a positive finite number")

    class WinRect(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    user32 = windll.user32
    find_window = user32.FindWindowW
    find_window.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    find_window.restype = ctypes.c_void_p
    hwnd = find_window("CabinetWClass", None)
    if not hwnd:
        return None
    rect = WinRect()
    get_rect = user32.GetWindowRect
    get_rect.argtypes = [ctypes.c_void_p, ctypes.POINTER(WinRect)]
    get_rect.restype = ctypes.c_int
    if not get_rect(hwnd, ctypes.byref(rect)):
        raise OSError("Windows could not read the File Explorer window bounds.")
    return normalize_window_rect(
        rect.left, rect.top, rect.right, rect.bottom, device_pixel_ratio
    )


def normalize_window_rect(
    left: int,
    top: int,
    right: int,
    bottom: int,
    device_pixel_ratio: float,
) -> QRect:
    if not math.isfinite(device_pixel_ratio) or device_pixel_ratio <= 0:
        raise ValueError("device_pixel_ratio must be a positive finite number")
    logical_left = round(left / device_pixel_ratio)
    logical_top = round(top / device_pixel_ratio)
    logical_right = round(right / device_pixel_ratio)
    logical_bottom = round(bottom / device_pixel_ratio)
    return QRect(
        logical_left,
        logical_top,
        max(0, logical_right - logical_left),
        max(0, logical_bottom - logical_top),
    )


class ArmyOverlay(QWidget):
    def __init__(
        self,
        simulation: ArmySimulation,
        colors: dict[str, str],
    ) -> None:
        super().__init__(None)
        self.simulation = simulation
        self.colors: dict[str, QColor] = {}
        self.set_theme(colors)
        self.tap_boost_enabled = False
        self._dragging_portal = False
        self._frame = 0
        self._cursor_pos: tuple[int, int] | None = None
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setMinimumSize(330, 170)
        self.resize(330, 170)
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._update_input_mask()

    def set_theme(self, colors: dict[str, str]) -> None:
        converted = {name: QColor(value) for name, value in colors.items()}
        if any(not color.isValid() for color in converted.values()):
            raise RuntimeError("Offline theme contains an invalid color.")
        self.colors = converted
        self.update()

    def set_tap_boost(self, enabled: bool) -> None:
        self.tap_boost_enabled = enabled
        if not enabled:
            self._cursor_pos = None
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if os.name == "nt":
            self._enable_native_window_style()

    def _enable_native_window_style(self) -> None:
        hwnd = int(self.winId())
        user32 = ctypes.windll.user32
        get_style = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_style = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_style.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_style.restype = ctypes.c_ssize_t
        set_style.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        set_style.restype = ctypes.c_ssize_t
        current = get_style(hwnd, -20)
        style = (current | 0x00080000 | 0x08000000) & ~0x00000020
        ctypes.set_last_error(0)
        result = set_style(hwnd, -20, style)
        if result == 0 and ctypes.get_last_error():
            raise OSError("Windows could not enable the shaped interactive overlay.")

    def _tick(self) -> None:
        self._frame += 1
        self.simulation.update(1.0 / 60.0)
        self._update_input_mask()
        self.update()

    def _item_rect(self, item_index: int) -> QRect:
        item = self.simulation.items[item_index]
        return QRect(round(item.x - 112), round(item.y - 78), 224, 88)

    def _soldier_rect(self, soldier_index: int) -> QRect:
        soldier = self.simulation.soldiers[soldier_index]
        return QRect(round(soldier.x - 22), round(soldier.y - 30), 46, 66)

    def _portal_rect(self) -> QRect:
        return QRect(
            round(self.simulation.portal_x - 70),
            round(self.simulation.portal_y - 76),
            140,
            104,
        )

    def _base_rect(self) -> QRect:
        return QRect(
            round(self.simulation.base_x - 42),
            round(self.simulation.base_y - 56),
            84,
            72,
        )

    def _status_rect(self) -> QRect:
        return QRect(
            round(self.simulation.base_x - 12),
            round(self.simulation.base_y + 47),
            250,
            22,
        )

    def _update_input_mask(self) -> None:
        region = QRegion(self._portal_rect())
        region = region.united(QRegion(self._base_rect()))
        region = region.united(QRegion(self._status_rect()))
        for index in range(len(self.simulation.items)):
            region = region.united(QRegion(self._item_rect(index)))
        for index in range(len(self.simulation.soldiers)):
            region = region.united(QRegion(self._soldier_rect(index)))
        self.setMask(region)

    def refresh_interaction_mask(self) -> None:
        self._update_input_mask()
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        point = event.position().toPoint()
        if self._portal_rect().contains(point):
            self._dragging_portal = True
            self._set_portal(point.x(), point.y())
            event.accept()
            return
        for index in reversed(range(len(self.simulation.items))):
            if self._item_rect(index).contains(point):
                self.simulation.rally(index)
                self._cursor_pos = (point.x(), point.y())
                event.accept()
                return
        for index in reversed(range(len(self.simulation.soldiers))):
            if self._soldier_rect(index).contains(point):
                self.simulation.cheer_agent(index)
                event.accept()
                return
        if self._base_rect().contains(point) or self._status_rect().contains(point):
            event.accept()
            return
        event.ignore()

    def mouseMoveEvent(self, event) -> None:
        point = event.position().toPoint()
        if self._dragging_portal:
            self._set_portal(point.x(), point.y())
        elif self.tap_boost_enabled:
            self._cursor_pos = (point.x(), point.y())
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging_portal = False
            event.accept()
            return
        event.ignore()

    def _set_portal(self, x: int, y: int) -> None:
        self.simulation.portal_x = min(max(75.0, x), self.width() - 75.0)
        self.simulation.portal_y = min(max(80.0, y), self.height() - 60.0)
        self._update_input_mask()
        self.update()

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._draw_base(painter)
        self._draw_portal(painter)
        for item_index, item in enumerate(self.simulation.items):
            if not item.delivered:
                self._draw_item(painter, item_index)
        for soldier_index in range(len(self.simulation.soldiers)):
            self._draw_soldier(painter, soldier_index)
        self._draw_status(painter)
        if self.tap_boost_enabled and self._cursor_pos is not None:
            self._draw_crosshair(painter, *self._cursor_pos)
        painter.end()

    def _color(self, key: str) -> QColor:
        return self.colors.get(key, QColor(DEFAULT_COLORS.get(key, "#FFFFFF")))

    def _draw_base(self, painter: QPainter) -> None:
        x, y = round(self.simulation.base_x), round(self.simulation.base_y)
        painter.setPen(QPen(self._color("outline"), 2))
        painter.setBrush(self._color("base"))
        painter.drawRoundedRect(x - 34, y - 28, 68, 42, 8, 8)
        painter.drawLine(x - 38, y - 28, x, y - 52)
        painter.drawLine(x, y - 52, x + 38, y - 28)
        painter.setPen(self._color("outline"))
        painter.drawText(x - 24, y - 5, "BASE HQ")

    def _draw_portal(self, painter: QPainter) -> None:
        x, y = round(self.simulation.portal_x), round(self.simulation.portal_y)
        painter.setPen(QPen(self._color("outline"), 2))
        painter.setBrush(self._color("portal"))
        painter.drawRoundedRect(x - 42, y - 34, 84, 40, 8, 8)
        painter.drawRoundedRect(x - 32, y - 45, 28, 12, 4, 4)
        painter.setPen(self._color("outline"))
        painter.drawText(x - 52, y + 22, "QUARANTINE / REVIEW")
        painter.drawText(x - 32, y - 10, "DROP ZONE")

    def _draw_item(self, painter: QPainter, item_index: int) -> None:
        item = self.simulation.items[item_index]
        bob = math.sin(self._frame * 0.12 + item_index) * 2.0
        x, y = item.x, item.y + bob
        if item.empty_folder:
            prop = QRectF(x - 24, y - 31, 48, 30)
            painter.setBrush(self._color("portal"))
            painter.setPen(QPen(self._color("outline"), 2))
            painter.drawRoundedRect(QRectF(x - 24, y - 31, 25, 8), 3, 3)
            painter.drawRoundedRect(prop, 4, 4)
        else:
            scale = 1.25 if item.required_crew >= 4 else 1.0
            width, height = 48.0 * scale, 34.0 * scale
            prop = QRectF(x - width / 2, y - height, width, height)
            color_key = (
                "boss" if item.required_crew >= 4
                else "heavy" if item.required_crew == 3
                else "crate" if item.required_crew == 2
                else "item"
            )
            painter.setPen(QPen(self._color("outline"), 2))
            painter.setBrush(self._color(color_key))
            painter.drawRoundedRect(prop, 5, 5)
            if item.required_crew >= 3:
                painter.drawLine(
                    round(x - width / 2 + 5), round(y - height + 5),
                    round(x + width / 2 - 5), round(y - 5),
                )
                painter.drawLine(
                    round(x + width / 2 - 5), round(y - height + 5),
                    round(x - width / 2 + 5), round(y - 5),
                )
            ribbon_key = self._ribbon_key(item.extension)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._color(ribbon_key))
            painter.drawRoundedRect(
                QRectF(x - width / 2 + 3, y - 16, width - 6, 12), 3, 3
            )
            painter.setPen(QPen(QColor("#FFFFFF"), 1))
            painter.drawText(
                QRectF(x - width / 2 + 3, y - 16, width - 6, 12),
                Qt.AlignmentFlag.AlignCenter,
                item.extension[:6],
            )
            if item.duplicate:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self._color("badge"))
                painter.drawEllipse(round(x + width / 2 - 4), round(y - height - 6), 30, 18)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(round(x + width / 2), round(y - height + 7), "2x")
        if item.required_crew > 1:
            crew = "%d/%d" % (len(item.attached_ids), item.required_crew)
            painter.setPen(QPen(self._color("outline"), 1))
            painter.setBrush(QColor(255, 255, 255, 230))
            painter.drawRoundedRect(QRectF(x - 22, y + 1, 44, 18), 6, 6)
            painter.drawText(QRectF(x - 22, y + 1, 44, 18),
                             Qt.AlignmentFlag.AlignCenter, crew)
        if item.attached_ids and len(item.attached_ids) < item.required_crew:
            painter.setPen(QPen(self._color("emote"), 2))
            painter.drawText(round(x + 24), round(y - 30), "!")
            painter.setBrush(self._color("emote"))
            painter.drawEllipse(round(x + 25), round(y - 19), 4, 7)
            painter.drawEllipse(round(x + 33), round(y - 23), 4, 7)
        if item.ping_remaining > 0:
            progress = 1.0 - item.ping_remaining / 0.7
            radius = 18 + progress * 35
            painter.setPen(QPen(self._color("sparkle"), 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(x - radius, y - radius, radius * 2, radius * 2))
            self._draw_crosshair(painter, round(x), round(y))
        label = QRectF(x - 106, y - 74, 212, 19)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(17, 24, 39, 220))
        painter.drawRoundedRect(label, 8, 8)
        painter.setPen(self._color("caption"))
        text = painter.fontMetrics().elidedText(
            item.label, Qt.TextElideMode.ElideMiddle, 202
        )
        painter.drawText(label, Qt.AlignmentFlag.AlignCenter, text)

    @staticmethod
    def _ribbon_key(extension: str) -> str:
        if extension == ".PDF":
            return "ribbon_pdf"
        if extension in {".JPG", ".JPEG", ".PNG"}:
            return "ribbon_image"
        if extension in {".MP4", ".MOV", ".AVI"}:
            return "ribbon_video"
        if extension in {".ZIP", ".7Z", ".RAR"}:
            return "ribbon_archive"
        if extension in {".TXT", ".MD"}:
            return "ribbon_text"
        return "ribbon_default"

    def _draw_soldier(self, painter: QPainter, soldier_index: int) -> None:
        soldier = self.simulation.soldiers[soldier_index]
        walking = soldier.state in {UnitState.MARCH, UnitState.RECRUIT}
        phase = self._frame * 0.1 + soldier_index * 1.7
        bob = math.sin(phase) * (5 if walking else 2)
        x, y = round(soldier.x), round(soldier.y + bob)
        painter.setPen(QPen(self._color("outline"), 2))
        painter.setBrush(self._color("soldier"))
        painter.drawEllipse(x - 10, y - 16, 20, 20)
        painter.drawRoundedRect(x - 12, y + 3, 24, 23, 8, 8)
        eye_x = x + (4 if soldier.facing >= 0 else -5)
        painter.setPen(QPen(self._color("outline"), 2))
        painter.drawPoint(eye_x, y - 7)
        painter.setPen(QPen(self._color("outline"), 3))
        if soldier.state == UnitState.CARRY:
            painter.drawLine(x - 10, y + 7, x - 18, y - 1)
            painter.drawLine(x + 10, y + 7, x + 18, y - 1)
        else:
            stride = round(math.sin(phase * 1.4) * (6 if walking else 2))
            painter.drawLine(x - 5, y + 25, x - 8 - stride, y + 33)
            painter.drawLine(x + 5, y + 25, x + 8 + stride, y + 33)
        if soldier.state == UnitState.RECRUIT:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._color("dust"))
            painter.drawEllipse(x - 18, y + 22, 8, 5)
            painter.drawEllipse(x + 12, y + 25, 6, 4)
        if soldier.state == UnitState.STRUGGLE:
            painter.setPen(QPen(self._color("emote"), 2))
            painter.drawText(x + 10, y - 15, "!")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._color("emote"))
            painter.drawEllipse(x + 13, y - 9, 4, 7)
        if soldier.emote:
            painter.setPen(QPen(self._color("sparkle"), 2))
            painter.drawText(x - 7, y - 22, soldier.emote)
        if soldier.state == UnitState.CARRY:
            painter.setPen(QPen(self._color("sparkle"), 2))
            painter.drawLine(x, y - 3, x, y + 3)

    def _draw_status(self, painter: QPainter) -> None:
        x = round(self.simulation.base_x - 12)
        y = round(self.simulation.base_y + 47)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(17, 24, 39, 190))
        painter.drawRoundedRect(x, y, 250, 22, 8, 8)
        painter.setPen(self._color("caption"))
        mode = "SWARM" if self.simulation.intensity == "swarm" else "CHILL"
        caption = "%s  %d/%d delivered  |  PREVIEW VISUALS ONLY" % (
            mode,
            self.simulation.mission.delivered,
            self.simulation.mission.items,
        )
        painter.drawText(x + 9, y + 15, caption)

    def _draw_crosshair(self, painter: QPainter, x: int, y: int) -> None:
        painter.save()
        painter.setPen(QPen(self._color("sparkle"), 2))
        painter.drawEllipse(x - 12, y - 12, 24, 24)
        painter.drawLine(x - 18, y, x - 6, y)
        painter.drawLine(x + 6, y, x + 18, y)
        painter.drawLine(x, y - 18, x, y - 6)
        painter.drawLine(x, y + 6, x, y + 18)
        painter.restore()
