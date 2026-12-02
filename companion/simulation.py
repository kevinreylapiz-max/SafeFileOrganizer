"""Manifest-driven cooperative courier simulation with no file-system access."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PureWindowsPath
from typing import Iterable

from companion.bridge import Operation


MIB = 1024 * 1024
MARCH_SPEED = 120.0
RECRUIT_SPEED = 175.0
STRUGGLE_SPEED = 30.0
CARRY_SPEED = 125.0


class UnitState(str, Enum):
    STANDBY = "standby"
    MARCH = "march"
    RECRUIT = "recruit"
    STRUGGLE = "struggle"
    CARRY = "carry"
    CHEER = "cheer"


def crew_size_for(size_bytes: int | None, empty_folder: bool = False) -> int:
    if empty_folder or size_bytes is None or size_bytes < MIB:
        return 1
    if size_bytes < 20 * MIB:
        return 2
    if size_bytes <= 100 * MIB:
        return 3
    return min(6, 4 + (size_bytes - 100 * MIB) // (100 * MIB))


def _windows_name(value: str) -> str:
    return PureWindowsPath(value.replace("/", "\\")).name


def _size_label(size_bytes: int | None, empty_folder: bool) -> str:
    if empty_folder:
        return "empty folder"
    size = size_bytes or 0
    if size >= MIB:
        return "%d MB" % round(size / MIB)
    if size >= 1024:
        return "%d KB" % round(size / 1024)
    return "%d B" % size


@dataclass
class Soldier:
    x: float
    y: float
    home_x: float
    home_y: float
    target_x: float
    target_y: float
    state: UnitState = UnitState.STANDBY
    elapsed: float = 0.0
    mission_index: int | None = None
    facing: int = 1
    emote: str = ""
    emote_remaining: float = 0.0


@dataclass
class CargoItem:
    name: str
    size_bytes: int | None
    category: str
    extension: str
    action_type: str
    duplicate: bool
    empty_folder: bool
    required_crew: int
    x: float
    y: float
    assigned_ids: list[int] = field(default_factory=list)
    attached_ids: list[int] = field(default_factory=list)
    carrying: bool = False
    delivered: bool = False
    turbo_remaining: float = 0.0
    hop_remaining: float = 0.0
    ping_remaining: float = 0.0

    @property
    def label(self) -> str:
        return "%s  •  %s" % (
            self.name,
            _size_label(self.size_bytes, self.empty_folder),
        )


@dataclass
class CourierMission:
    items: int = 0
    delivered: int = 0
    active: bool = False

    def start(self, item_count: int) -> None:
        self.items = max(0, item_count)
        self.delivered = 0
        self.active = self.items > 0

    def deliver(self) -> None:
        if self.active and self.delivered < self.items:
            self.delivered += 1
            self.active = self.delivered < self.items


class ArmySimulation:
    """Animate visual-only file props and cooperative teams."""

    def __init__(self, seed: int | None = None, max_soldiers: int = 16) -> None:
        if max_soldiers < 1:
            raise ValueError("max_soldiers must be positive")
        self._random = random.Random(seed)
        self.max_soldiers = max_soldiers
        self.soldiers: list[Soldier] = []
        self.items: list[CargoItem] = []
        self.mission = CourierMission()
        self.width = 330.0
        self.height = 170.0
        self.base_x = 28.0
        self.base_y = 120.0
        self.portal_x = 292.0
        self.portal_y = 120.0
        self.intensity = "swarm"

    def set_viewport(self, width: float, height: float) -> None:
        self.width = max(330.0, width)
        self.height = max(170.0, height)
        self.base_x = min(90.0, self.width * 0.12)
        self.base_y = self.height - 90.0
        self.portal_x = self.width - min(90.0, self.width * 0.12)
        self.portal_y = self.height - 90.0

    def set_intensity(self, intensity: str) -> None:
        if intensity not in {"chill", "swarm"}:
            raise ValueError("intensity must be 'chill' or 'swarm'")
        self.intensity = intensity

    def begin(self, item_count: int) -> None:
        """Retain the count-based entry point for callers and legacy tests."""
        if item_count < 0:
            raise ValueError("item_count cannot be negative")
        count = min(item_count, self.max_soldiers)
        operations = [
            Operation(
                action_type="organize",
                source="sample_%d.txt" % index,
                destination="Documents/sample_%d.txt" % index,
                status="Planned",
                reason="visual sample",
                error=None,
                size_bytes=0,
            )
            for index in range(count)
        ]
        self._begin_operations(operations, self.max_soldiers, legacy_layout=True)

    def begin_operations(
        self,
        operations: Iterable[Operation],
        width: float | None = None,
        height: float | None = None,
    ) -> None:
        records = list(operations)
        if width is not None and height is not None:
            self.set_viewport(width, height)
        agent_count = min(self.max_soldiers, max(8, min(16, len(records) * 2)))
        self._begin_operations(records, agent_count, legacy_layout=False)

    def _begin_operations(
        self,
        operations: list[Operation],
        agent_count: int,
        legacy_layout: bool,
    ) -> None:
        self.mission.start(len(operations))
        self.items = []
        for index, operation in enumerate(operations):
            empty_folder = operation.action_type == "empty_folder"
            name = _windows_name(operation.source) or "Unnamed item"
            extension = PureWindowsPath(name).suffix.upper() or "FILE"
            destination = PureWindowsPath(
                operation.destination.replace("/", "\\")
            ).parent.name
            if legacy_layout:
                x = min(self.width - 80.0, 100.0 + index * 36.0)
                y = 55.0 + (index % 2) * 28.0
            else:
                x = self.base_x + (self.portal_x - self.base_x) * 0.40
                x += (index % 4 - 1.5) * min(38.0, self.width * 0.025)
                y = self.height * 0.34 + (index % 3) * min(48.0, self.height * 0.055)
            self.items.append(CargoItem(
                name=name,
                size_bytes=operation.size_bytes,
                category=destination or "Files",
                extension=extension,
                action_type=operation.action_type,
                duplicate=(
                    operation.action_type == "duplicate"
                    or "duplicate" in operation.reason.lower()
                ),
                empty_folder=empty_folder,
                required_crew=crew_size_for(operation.size_bytes, empty_folder),
                x=x,
                y=y,
            ))

        self.soldiers = []
        for index in range(agent_count):
            if legacy_layout:
                home_x = 14.0 + index * 38.0 + self._random.uniform(-4.0, 4.0)
                home_y = 54.0 + (index % 2) * 12.0 + self._random.uniform(-3.0, 3.0)
                home_x = min(home_x, self.width - 24.0)
                home_y = min(home_y, self.height - 46.0)
            else:
                home_x = self.base_x + (index % 6) * 24.0
                home_y = self.base_y + (index // 6) * 18.0
            self.soldiers.append(Soldier(
                x=home_x,
                y=home_y,
                home_x=home_x,
                home_y=home_y,
                target_x=home_x,
                target_y=home_y,
            ))
        for item_index in range(min(len(self.items), len(self.soldiers))):
            self._assign(item_index, item_index, UnitState.MARCH)

    def _assign(self, soldier_index: int, item_index: int, state: UnitState) -> None:
        soldier = self.soldiers[soldier_index]
        item = self.items[item_index]
        if soldier_index in item.assigned_ids or item.delivered:
            return
        soldier.mission_index = item_index
        soldier.state = state
        soldier.elapsed = 0.0
        soldier.target_x = item.x
        soldier.target_y = item.y
        item.assigned_ids.append(soldier_index)

    def rally(self, item_index: int) -> bool:
        if item_index < 0 or item_index >= len(self.items):
            return False
        item = self.items[item_index]
        if item.delivered:
            return False
        item.turbo_remaining = 2.5
        item.ping_remaining = 0.7
        if len(item.assigned_ids) < item.required_crew + 1:
            idle = [
                (index, soldier) for index, soldier in enumerate(self.soldiers)
                if soldier.state == UnitState.STANDBY
            ]
            if idle:
                index, _ = min(
                    idle,
                    key=lambda pair: (
                        (pair[1].x - item.x) ** 2 + (pair[1].y - item.y) ** 2
                    ),
                )
                self._assign(index, item_index, UnitState.RECRUIT)
        return True

    def cheer_agent(self, soldier_index: int) -> bool:
        if soldier_index < 0 or soldier_index >= len(self.soldiers):
            return False
        soldier = self.soldiers[soldier_index]
        if soldier.state != UnitState.STANDBY:
            return False
        soldier.state = UnitState.CHEER
        soldier.elapsed = 0.0
        soldier.emote = "♥"
        soldier.emote_remaining = 0.8
        return True

    def update(self, delta_seconds: float) -> None:
        dt = min(max(delta_seconds, 0.0), 0.1)
        self._assign_idle_soldiers()

        for item in self.items:
            item.turbo_remaining = max(0.0, item.turbo_remaining - dt)
            item.ping_remaining = max(0.0, item.ping_remaining - dt)
            item.hop_remaining = max(0.0, item.hop_remaining - dt)
            if item.delivered:
                continue
            for soldier_index in tuple(item.assigned_ids):
                soldier = self.soldiers[soldier_index]
                soldier.elapsed += dt
                if soldier.emote_remaining > 0:
                    soldier.emote_remaining = max(0.0, soldier.emote_remaining - dt)
                    if soldier.emote_remaining == 0:
                        soldier.emote = ""
                if soldier.state in {UnitState.MARCH, UnitState.RECRUIT}:
                    self._move_toward(
                        soldier, item.x, item.y,
                        dt * self._intensity_scale() * (
                            RECRUIT_SPEED
                            if soldier.state == UnitState.RECRUIT
                            else MARCH_SPEED
                        ),
                    )
                    if self._distance(soldier.x, soldier.y, item.x, item.y) <= 12:
                        if soldier_index not in item.attached_ids:
                            item.attached_ids.append(soldier_index)
                        if len(item.attached_ids) >= item.required_crew:
                            item.carrying = True
                            item.hop_remaining = 0.32
                            soldier.state = UnitState.CARRY
                        else:
                            soldier.state = UnitState.STRUGGLE
                        soldier.elapsed = 0.0
                elif soldier.state == UnitState.STRUGGLE:
                    self._move_toward(
                        soldier, item.x, item.y, dt * STRUGGLE_SPEED
                    )

        for item in self.items:
            if item.delivered:
                continue
            if item.carrying:
                crew_ratio = min(1.0, len(item.attached_ids) / item.required_crew)
                speed = CARRY_SPEED * max(0.25, crew_ratio) * self._intensity_scale()
                if len(item.attached_ids) > item.required_crew:
                    speed *= 1.3
                if item.turbo_remaining > 0:
                    speed *= 2.5
                self._move_point_toward_portal(item, dt * speed)
                for slot, soldier_index in enumerate(item.attached_ids):
                    soldier = self.soldiers[soldier_index]
                    soldier.state = UnitState.CARRY
                    self._set_carry_position(soldier, item, slot)
                if self._distance(item.x, item.y, self.portal_x, self.portal_y) <= 25:
                    item.delivered = True
                    self.mission.deliver()
                    for soldier_index in item.attached_ids:
                        soldier = self.soldiers[soldier_index]
                        soldier.state = UnitState.CHEER
                        soldier.mission_index = None
                        soldier.elapsed = 0.0
                        soldier.emote = "♥"
                        soldier.emote_remaining = 0.7
                    item.assigned_ids.clear()
                    item.attached_ids.clear()
            elif item.attached_ids:
                for slot, soldier_index in enumerate(item.attached_ids):
                    soldier = self.soldiers[soldier_index]
                    soldier.state = UnitState.STRUGGLE
                    self._set_carry_position(soldier, item, slot)

        for soldier in self.soldiers:
            if soldier.state == UnitState.CHEER:
                soldier.elapsed += dt
                if soldier.emote_remaining > 0:
                    soldier.emote_remaining = max(0.0, soldier.emote_remaining - dt)
                    if soldier.emote_remaining == 0:
                        soldier.emote = ""
                if soldier.elapsed >= 0.45:
                    soldier.state = UnitState.STANDBY
                    soldier.elapsed = 0.0
                    soldier.mission_index = None

        self._assign_idle_soldiers()

    def _assign_idle_soldiers(self) -> None:
        for soldier_index, soldier in enumerate(self.soldiers):
            if soldier.state != UnitState.STANDBY:
                continue
            underfilled = next((
                index for index, item in enumerate(self.items)
                if not item.delivered and item.attached_ids
                and len(item.assigned_ids) < item.required_crew
            ), None)
            if underfilled is not None:
                self._assign(soldier_index, underfilled, UnitState.RECRUIT)
                continue
            unclaimed = next((
                index for index, item in enumerate(self.items)
                if not item.delivered and not item.assigned_ids
            ), None)
            if unclaimed is not None:
                self._assign(soldier_index, unclaimed, UnitState.MARCH)

    def _move_point_toward_portal(self, item: CargoItem, distance: float) -> None:
        dx = self.portal_x - item.x
        dy = self.portal_y - item.y
        length = (dx * dx + dy * dy) ** 0.5
        if length == 0:
            return
        blend = min(1.0, distance / length)
        item.x += dx * blend
        item.y += dy * blend

    @staticmethod
    def _set_carry_position(soldier: Soldier, item: CargoItem, slot: int) -> None:
        offset = (slot - 0.5) * 20.0
        soldier.x = item.x + offset
        soldier.y = item.y + 32.0 + (slot % 2) * 5.0

    def _intensity_scale(self) -> float:
        return 1.25 if self.intensity == "swarm" else 0.65

    @staticmethod
    def _distance(x1: float, y1: float, x2: float, y2: float) -> float:
        return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5

    @staticmethod
    def _move_toward(
        soldier: Soldier,
        target_x: float,
        target_y: float,
        max_distance: float,
    ) -> None:
        dx = target_x - soldier.x
        dy = target_y - soldier.y
        if dx:
            soldier.facing = 1 if dx > 0 else -1
        distance = (dx * dx + dy * dy) ** 0.5
        if distance == 0:
            return
        step = min(max_distance, distance)
        soldier.x += dx * step / distance
        soldier.y += dy * step / distance
