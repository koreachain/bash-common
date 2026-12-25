import configparser
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from support import provision


def read_ini(path):
    parser = configparser.ConfigParser()
    parser.optionxform = str
    parser.read(path)
    return parser


class GenerateTimersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_hourly_schedule_uses_short_delay_and_no_persistence(self):
        provision.generate_timers(
            "sample.timer",
            {"scope": "system", "schedule": "hourly", "timeout": "15m"},
            self.tmp.name,
        )

        timer = read_ini(pathlib.Path(self.tmp.name) / "sample.timer.timer")
        service = read_ini(pathlib.Path(self.tmp.name) / "sample.timer.service")

        self.assertEqual(timer["Unit"]["Description"], "Schedule sample.timer")
        self.assertEqual(timer["Timer"]["OnCalendar"], "hourly")
        self.assertEqual(timer["Timer"]["Persistent"], "false")
        self.assertEqual(timer["Timer"]["RandomizedDelaySec"], "5m")
        self.assertEqual(timer["Install"]["WantedBy"], "timers.target")

        self.assertEqual(service["Unit"]["Description"], "sample.timer")
        self.assertEqual(service["Service"]["ExecStart"], "/usr/local/bin/sample.timer")
        self.assertEqual(service["Service"]["Type"], "oneshot")
        self.assertEqual(service["Service"]["CPUSchedulingPolicy"], "idle")
        self.assertEqual(service["Service"]["IOSchedulingClass"], "idle")
        self.assertEqual(service["Service"]["TimeoutStartSec"], "15m")

    def test_daily_weekly_monthly_use_hour_delay_and_persistence(self):
        for schedule in ("daily", "weekly", "monthly"):
            with self.subTest(schedule=schedule):
                name = f"{schedule}.timer"
                provision.generate_timers(
                    name,
                    {"scope": "system", "schedule": schedule, "timeout": "1h"},
                    self.tmp.name,
                )

                timer = read_ini(pathlib.Path(self.tmp.name) / f"{name}.timer")

                self.assertEqual(timer["Timer"]["OnCalendar"], schedule)
                self.assertEqual(timer["Timer"]["Persistent"], "true")
                self.assertEqual(timer["Timer"]["RandomizedDelaySec"], "1h")

    def test_custom_schedule_defaults_to_no_random_delay_and_persistence(self):
        provision.generate_timers(
            "custom.timer",
            {"scope": "system", "schedule": "*-*-* 03:00:00", "timeout": "30m"},
            self.tmp.name,
        )

        timer = read_ini(pathlib.Path(self.tmp.name) / "custom.timer.timer")

        self.assertEqual(timer["Timer"]["OnCalendar"], "*-*-* 03:00:00")
        self.assertEqual(timer["Timer"]["Persistent"], "false")
        self.assertEqual(timer["Timer"]["RandomizedDelaySec"], "0s")

    def test_custom_schedule_honors_persistent_option(self):
        provision.generate_timers(
            "persistent.timer",
            {
                "scope": "system",
                "schedule": "*-*-* 03:00:00",
                "timeout": "30m",
                "persistent": "true",
            },
            self.tmp.name,
        )

        timer = read_ini(pathlib.Path(self.tmp.name) / "persistent.timer.timer")

        self.assertEqual(timer["Timer"]["Persistent"], "true")
        self.assertEqual(timer["Timer"]["RandomizedDelaySec"], "0s")

    def test_generates_timer_and_service_files_without_extra_files(self):
        provision.generate_timers(
            "only.timer",
            {"scope": "system", "schedule": "daily", "timeout": "10m"},
            self.tmp.name,
        )

        names = sorted(os.listdir(self.tmp.name))
        self.assertEqual(names, ["only.timer.service", "only.timer.timer"])

    def test_program_args_string_is_appended_to_exec_start(self):
        provision.generate_timers(
            "with-args.timer",
            {
                "scope": "system",
                "schedule": "daily",
                "timeout": "1h",
                "args": "--full --limit-mb 12.5",
            },
            self.tmp.name,
        )

        service = read_ini(pathlib.Path(self.tmp.name) / "with-args.timer.service")
        self.assertEqual(
            service["Service"]["ExecStart"],
            "/usr/local/bin/with-args.timer --full --limit-mb 12.5",
        )

    def test_program_args_list_is_joined_in_exec_start(self):
        provision.generate_timers(
            "with-list.timer",
            {
                "scope": "system",
                "schedule": "daily",
                "timeout": "1h",
                "args": ["--full", "--limit-mb", 12.5],
            },
            self.tmp.name,
        )

        service = read_ini(pathlib.Path(self.tmp.name) / "with-list.timer.service")
        self.assertEqual(
            service["Service"]["ExecStart"],
            "/usr/local/bin/with-list.timer --full --limit-mb 12.5",
        )

    def test_scope_is_not_part_of_timer_or_service_contents(self):
        provision.generate_timers(
            "user.timer",
            {"scope": "user", "schedule": "daily", "timeout": "10m"},
            self.tmp.name,
        )

        timer_text = (pathlib.Path(self.tmp.name) / "user.timer.timer").read_text()
        service_text = (pathlib.Path(self.tmp.name) / "user.timer.service").read_text()

        self.assertNotIn("scope", timer_text)
        self.assertNotIn("scope", service_text)


class GenerateServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_startup_service_fields(self):
        provision.generate_service(
            "sample.service",
            {"scope": "system", "after": "network-online.target"},
            self.tmp.name,
        )

        service = read_ini(pathlib.Path(self.tmp.name) / "sample.service.service")

        self.assertEqual(service["Unit"]["Description"], "sample.service")
        self.assertEqual(service["Unit"]["After"], "network-online.target")
        self.assertEqual(service["Service"]["ExecStart"], "/usr/local/bin/sample.service")
        self.assertEqual(service["Service"]["Restart"], "on-failure")
        self.assertEqual(service["Service"]["CPUSchedulingPolicy"], "idle")
        self.assertEqual(service["Service"]["IOSchedulingClass"], "idle")
        self.assertEqual(service["Install"]["WantedBy"], "multi-user.target")
        self.assertNotIn("Type", service["Service"])
        self.assertNotIn("TimeoutStartSec", service["Service"])

    def test_startup_args_are_appended_to_exec_start(self):
        provision.generate_service(
            "with-args.service",
            {
                "scope": "system",
                "after": "network.target",
                "args": "--verbose",
            },
            self.tmp.name,
        )

        service = read_ini(pathlib.Path(self.tmp.name) / "with-args.service.service")
        self.assertEqual(
            service["Service"]["ExecStart"],
            "/usr/local/bin/with-args.service --verbose",
        )

    def test_startup_generates_only_service_file(self):
        provision.generate_service(
            "one.service",
            {"scope": "user", "after": "local-fs.target"},
            self.tmp.name,
        )

        names = sorted(os.listdir(self.tmp.name))
        self.assertEqual(names, ["one.service.service"])


if __name__ == "__main__":
    unittest.main()
