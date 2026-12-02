import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from companion.bridge import (
    BridgeError,
    CoreBridge,
    parse_journal_text,
    parse_manifest_data,
)
from companion.main import main
from companion.overlay import normalize_window_rect
from companion.review import describe_operation
from companion.sandbox import create_demo_sandbox
from companion.simulation import ArmySimulation, UnitState, crew_size_for


class ManifestParserTests(unittest.TestCase):
    def test_parses_operation_statuses_and_counts(self):
        manifest = parse_manifest_data({
            "run_id": "run-1",
            "mode": "dry-run",
            "operations": [
                {
                    "action_type": "organize",
                    "source": "C:/in/photo.jpg",
                    "destination": "C:/in/Images/photo.jpg",
                    "status": "Planned",
                    "reason": "category",
                    "error": None,
                },
                {
                    "source": "C:/in/locked.txt",
                    "destination": "C:/in/Documents/locked.txt",
                    "status": "Skipped",
                },
            ],
        })
        self.assertEqual(manifest.count("Planned"), 1)
        self.assertEqual(manifest.count("Skipped"), 1)
        self.assertIsNone(manifest.operations[1].error)

    def test_rejects_malformed_operation_instead_of_skipping_it(self):
        with self.assertRaises(BridgeError):
            parse_manifest_data({
                "run_id": "run-1",
                "mode": "apply",
                "operations": [{"status": "Completed"}],
            })

    def test_parses_manifest_size_for_weighted_visuals(self):
        manifest = parse_manifest_data({
            "run_id": "run-size",
            "mode": "dry-run",
            "operations": [{
                "source": "C:/in/heavy.mov",
                "destination": "C:/in/Videos/heavy.mov",
                "status": "Planned",
                "size": 180 * 1024 * 1024,
            }],
        })
        self.assertEqual(manifest.operations[0].size_bytes, 180 * 1024 * 1024)

    def test_rejects_invalid_size_instead_of_guessing_weight(self):
        for size in (-1, True, "large"):
            with self.subTest(size=size):
                with self.assertRaises(BridgeError):
                    parse_manifest_data({
                        "run_id": "run-size",
                        "mode": "dry-run",
                        "operations": [{
                            "source": "C:/in/file.txt",
                            "destination": "C:/in/Documents/file.txt",
                            "status": "Planned",
                            "size": size,
                        }],
                    })

    def test_journal_parser_rejects_corrupt_lines(self):
        entry = {"source": "one.txt", "status": "Completed"}
        parsed = parse_journal_text(json.dumps(entry) + "\n")
        self.assertEqual(len(parsed.entries), 1)
        with self.assertRaises(BridgeError):
            parse_journal_text('{"status":"Completed"}\nnot-json\n')


class BridgeAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.bridge = CoreBridge(Path("organize_cleanup.py"))

    def test_apply_requires_exact_typed_phrase(self):
        with self.assertRaises(BridgeError):
            self.bridge.apply(Path("C:/inbox"), "move files")

    def test_preview_never_passes_apply_authorization_flags(self):
        with patch.object(self.bridge, "run", return_value=None) as run:
            self.bridge.preview(Path("C:/inbox"))
        args = run.call_args.args[0]
        self.assertEqual(args, ["--root", str(Path("C:/inbox"))])
        self.assertNotIn("--apply", args)
        self.assertNotIn("--yes", args)

    def test_apply_passes_both_core_flags_after_exact_confirmation(self):
        with patch.object(self.bridge, "run", return_value=None) as run:
            self.bridge.apply(Path("C:/inbox"), "MOVE FILES")
        self.assertEqual(
            run.call_args.args[0],
            ["--root", str(Path("C:/inbox")), "--apply", "--yes"],
        )

    def test_restore_requires_exact_typed_phrase(self):
        with self.assertRaises(BridgeError):
            self.bridge.apply_undo(Path("manifest.json"), "MOVE FILES")

    def test_restore_passes_manifest_and_both_flags_after_confirmation(self):
        manifest = Path("C:/output/manifest_run.json")
        with patch.object(self.bridge, "validate_manifest_path", return_value=manifest):
            with patch.object(self.bridge, "run", return_value=None) as run:
                self.bridge.apply_undo(manifest, "RESTORE FILES")
        self.assertEqual(
            run.call_args.args[0],
            ["--undo", str(manifest), "--apply", "--yes"],
        )

    def test_engine_is_launched_without_a_shell(self):
        completed = type("Completed", (), {
            "returncode": 0,
            "stdout": "Dry-run complete.",
            "stderr": "",
        })()
        with patch.object(self.bridge, "manifest_files", return_value=()):
            with patch("companion.bridge.subprocess.run", return_value=completed) as run:
                self.bridge.preview(Path("C:/inbox"))
        command = run.call_args.args[0]
        self.assertEqual(command[0], sys.executable)
        self.assertIn("--root", command)
        self.assertFalse(run.call_args.kwargs["shell"])

    def test_frozen_app_uses_core_cli_mode_and_bundled_config(self):
        bridge = CoreBridge(Path("C:/dist/organize_cleanup.py"))
        completed = type("Completed", (), {
            "returncode": 0,
            "stdout": "",
            "stderr": "",
        })()
        with patch.object(sys, "frozen", True, create=True):
            with patch.object(Path, "is_file", return_value=True):
                with patch.object(bridge, "manifest_files", return_value=()):
                    with patch(
                        "companion.bridge.subprocess.run",
                        return_value=completed,
                    ) as run:
                        bridge.preview(Path("C:/inbox"))
        command = run.call_args.args[0]
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[1], "--core-cli")
        self.assertIn("--config", command)
        self.assertIn("C:\\dist\\config.json", command)

    def test_core_cli_mode_runs_bundled_script_with_forwarded_arguments(self):
        resource_root = Path("C:/dist/_internal")
        engine_path = resource_root / "organize_cleanup.py"
        with patch.object(
            CoreBridge, "resource_root", return_value=resource_root
        ):
            with patch.object(Path, "is_file", return_value=True):
                with patch("companion.main.runpy.run_path") as run_path:
                    with patch(
                        "companion.main.os.fdopen",
                        return_value=object(),
                    ) as fdopen:
                        with patch("companion.main.sys.stdout", None):
                            with patch("companion.main.sys.stderr", None):
                                with patch(
                                    "companion.main.sys.argv",
                                    ["companion.exe", "--core-cli", "--help"],
                                ):
                                    self.assertEqual(main(), 0)
                                    self.assertEqual(
                                        sys.argv, [str(engine_path), "--help"]
                                    )
                    self.assertEqual(fdopen.call_count, 2)
                    run_path.assert_called_once_with(
                        str(engine_path),
                        run_name="__main__",
                    )

    def test_frozen_resource_paths_use_pyinstaller_internal_directory(self):
        internal = Path("C:/dist/_internal")
        with patch.object(sys, "frozen", True, create=True):
            with patch.object(sys, "_MEIPASS", internal, create=True):
                self.assertEqual(CoreBridge.resource_root(), internal)


class SimulationTests(unittest.TestCase):
    def test_idle_army_is_visible_and_spread_across_overlay(self):
        simulation = ArmySimulation(seed=1, max_soldiers=8)
        simulation.begin(0)
        positions = [soldier.x for soldier in simulation.soldiers]
        self.assertEqual(len(positions), 8)
        self.assertGreater(max(positions) - min(positions), 200)
        self.assertTrue(all(0 <= position < 300 for position in positions))
        self.assertTrue(all(
            soldier.state == UnitState.STANDBY
            for soldier in simulation.soldiers
        ))

    def test_idle_army_is_initialized_for_first_run(self):
        simulation = ArmySimulation(seed=1)
        simulation.begin(0)
        self.assertEqual(len(simulation.soldiers), simulation.max_soldiers)
        self.assertEqual(simulation.mission.items, 0)
        self.assertEqual(simulation.mission.delivered, 0)
        self.assertFalse(simulation.mission.active)

    def test_couriers_complete_virtual_pickup_and_delivery_cycle(self):
        simulation = ArmySimulation(seed=1, max_soldiers=2)
        simulation.begin(2)
        self.assertEqual(simulation.mission.items, 2)
        self.assertTrue(all(
            unit.state == UnitState.MARCH for unit in simulation.soldiers
        ))
        for _ in range(160):
            simulation.update(1 / 60)
        self.assertEqual(simulation.mission.delivered, 2)
        self.assertFalse(simulation.mission.active)
        self.assertTrue(all(
            unit.state == UnitState.STANDBY for unit in simulation.soldiers
        ))

    def test_agent_march_uses_a_measured_walk_pace(self):
        operation = parse_manifest_data({
            "run_id": "pace",
            "mode": "dry-run",
            "operations": [{
                "source": "C:/in/slow_walk.txt",
                "destination": "C:/in/Documents/slow_walk.txt",
                "status": "Planned",
                "size": 0,
            }],
        }).operations[0]
        simulation = ArmySimulation(seed=5, max_soldiers=8)
        simulation.begin_operations([operation], 1920, 1080)
        soldier = simulation.soldiers[0]
        start = (soldier.x, soldier.y)

        simulation.update(0.1)

        travelled = (
            (soldier.x - start[0]) ** 2 + (soldier.y - start[1]) ** 2
        ) ** 0.5
        self.assertGreater(travelled, 0)
        self.assertLessEqual(travelled, 16.0)

    def test_target_count_is_bounded_to_visual_unit_capacity(self):
        simulation = ArmySimulation(seed=2, max_soldiers=3)
        simulation.begin(20)
        self.assertEqual(len(simulation.soldiers), 3)
        self.assertEqual(simulation.mission.items, 3)

    def test_invalid_visual_counts_and_capacity_are_rejected(self):
        with self.assertRaises(ValueError):
            ArmySimulation(max_soldiers=0)
        simulation = ArmySimulation()
        with self.assertRaises(ValueError):
            simulation.begin(-1)

    def test_weight_tiers_and_empty_folder_crew_sizes(self):
        self.assertEqual(crew_size_for(0), 1)
        self.assertEqual(crew_size_for(1024 * 1024 - 1), 1)
        self.assertEqual(crew_size_for(1024 * 1024), 2)
        self.assertEqual(crew_size_for(20 * 1024 * 1024 - 1), 2)
        self.assertEqual(crew_size_for(20 * 1024 * 1024), 3)
        self.assertEqual(crew_size_for(100 * 1024 * 1024), 3)
        self.assertEqual(crew_size_for(100 * 1024 * 1024 + 1), 4)
        self.assertEqual(crew_size_for(300 * 1024 * 1024), 6)
        self.assertEqual(crew_size_for(None, empty_folder=True), 1)

    def test_heavy_item_recruits_helpers_before_virtual_delivery(self):
        operation = parse_manifest_data({
            "run_id": "heavy",
            "mode": "dry-run",
            "operations": [{
                "action_type": "organize",
                "source": "C:/in/boss.bin",
                "destination": "C:/in/Files/boss.bin",
                "status": "Planned",
                "size": 180 * 1024 * 1024,
            }],
        }).operations[0]
        simulation = ArmySimulation(seed=3, max_soldiers=8)
        simulation.begin_operations([operation], 800, 600)

        for _ in range(240):
            simulation.update(1 / 60)
            if simulation.items[0].attached_ids:
                break
        item = simulation.items[0]
        self.assertEqual(len(item.attached_ids), 1)
        self.assertEqual(
            simulation.soldiers[item.attached_ids[0]].state,
            UnitState.STRUGGLE,
        )
        self.assertFalse(item.carrying)

        for _ in range(500):
            simulation.update(1 / 60)
            if item.carrying:
                break
        self.assertEqual(len(item.attached_ids), item.required_crew)
        self.assertTrue(item.carrying)

        for _ in range(500):
            simulation.update(1 / 60)
            if not simulation.mission.active:
                break
        self.assertEqual(simulation.mission.delivered, 1)
        self.assertFalse(simulation.mission.active)

    def test_rally_boost_and_idle_agent_cheer_are_visual_only(self):
        operation = parse_manifest_data({
            "run_id": "rally",
            "mode": "dry-run",
            "operations": [{
                "source": "C:/in/archive.zip",
                "destination": "C:/in/Archives/archive.zip",
                "status": "Planned",
                "size": 80 * 1024 * 1024,
            }],
        }).operations[0]
        simulation = ArmySimulation(seed=4, max_soldiers=8)
        simulation.begin_operations([operation], 800, 600)
        self.assertTrue(simulation.rally(0))
        self.assertEqual(simulation.items[0].turbo_remaining, 2.5)
        self.assertGreaterEqual(len(simulation.items[0].assigned_ids), 2)
        self.assertTrue(simulation.cheer_agent(7))
        self.assertEqual(simulation.soldiers[7].emote, "♥")
        self.assertFalse(simulation.rally(4))


class SandboxTests(unittest.TestCase):
    def test_demo_fixture_is_additive_and_has_weighted_examples(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            sandbox = create_demo_sandbox(home)
            self.assertEqual(
                sandbox.parent.resolve(),
                (home / "SafeFileOrganizer_Sandbox").resolve(),
            )
            self.assertEqual(
                (sandbox / "duplicate_copy_a.txt").read_bytes(),
                (sandbox / "duplicate_copy_b.txt").read_bytes(),
            )
            self.assertTrue((sandbox / "empty_folder").is_dir())
            self.assertEqual(list((sandbox / "empty_folder").iterdir()), [])
            self.assertEqual((sandbox / "medium_50MB.bin").stat().st_size,
                             50 * 1024 * 1024)
            self.assertEqual((sandbox / "boss_180MB.bin").stat().st_size,
                             180 * 1024 * 1024)
            self.assertEqual(len(list(sandbox.iterdir())), 10)


class DisplayScalingTests(unittest.TestCase):
    def test_explorer_rectangle_is_normalized_to_qt_logical_pixels(self):
        rect = normalize_window_rect(0, 0, 1500, 900, 1.5)
        self.assertEqual((rect.x(), rect.y(), rect.width(), rect.height()),
                         (0, 0, 1000, 600))
        with self.assertRaises(ValueError):
            normalize_window_rect(0, 0, 100, 100, 0)


class ReviewCardTests(unittest.TestCase):
    def setUp(self):
        self.operation = parse_manifest_data({
            "run_id": "run-1",
            "mode": "dry-run",
            "operations": [{
                "source": "C:/inbox/photo.jpg",
                "destination": "C:/inbox/Images/photo.jpg",
                "status": "Planned",
            }],
        }).operations[0]

    def test_planned_card_is_plain_language_and_explicitly_virtual(self):
        self.assertEqual(
            describe_operation(self.operation, "dry-run"),
            ("photo.jpg", "Suggested folder: Images · preview only"),
        )

    def test_restore_preview_card_does_not_claim_file_was_restored(self):
        operation = self.operation.__class__(
            action_type="restore",
            source=self.operation.source,
            destination=self.operation.destination,
            status="Completed",
            reason="",
            error=None,
        )
        self.assertEqual(
            describe_operation(operation, "undo-preview"),
            ("photo.jpg", "Ready to restore · preview only"),
        )


if __name__ == "__main__":
    unittest.main()
