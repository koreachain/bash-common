import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from support import provision


class ResolveInstructionsTests(unittest.TestCase):
    def resolve(self, instructions, hostname="host-a"):
        return provision.resolve_instructions(instructions, hostname)

    def test_plain_actions_apply_to_any_hostname(self):
        instructions = {
            "install": ["pkg-a"],
            "pip": ["pip-a"],
            "program": {"scope": "system", "schedule": "daily", "timeout": "1h"},
            "startup": {"scope": "system", "after": "network.target"},
            "disable": ["old.service"],
        }

        self.assertEqual(self.resolve(instructions, "any-host"), instructions)

    def test_exact_host_override_replaces_only_that_action(self):
        base_program = {"scope": "system", "schedule": "daily", "timeout": "7d"}
        override_program = {"scope": "system", "schedule": "weekly", "timeout": "5h"}
        instructions = {
            "install": ["base-pkg"],
            "program": base_program,
            "program.Sequencer": override_program,
        }

        resolved = self.resolve(instructions, "Sequencer")

        self.assertEqual(resolved["program"], override_program)
        self.assertEqual(resolved["install"], ["base-pkg"])

    def test_glob_override_matches(self):
        override = {"scope": "system", "schedule": "weekly", "timeout": "1h"}
        instructions = {"program.backup-*": override}

        self.assertEqual(self.resolve(instructions, "backup-01"), {"program": override})
        self.assertEqual(self.resolve(instructions, "backup-"), {"program": override})
        self.assertEqual(self.resolve(instructions, "not-backup-01"), {})

    def test_question_mark_and_character_class_patterns_match(self):
        instructions = {"install.node-?": ["q"], "install.server-[ab]": ["c"]}

        self.assertEqual(self.resolve(instructions, "node-1"), {"install": ["q"]})
        self.assertEqual(self.resolve(instructions, "node-10"), {})
        self.assertEqual(self.resolve(instructions, "server-b"), {"install": ["c"]})
        self.assertEqual(self.resolve(instructions, "server-c"), {})

    def test_nonmatching_override_falls_back_to_base(self):
        base = {"scope": "system", "schedule": "daily", "timeout": "7d"}
        override = {"scope": "system", "schedule": "weekly", "timeout": "5h"}
        instructions = {"program": base, "program.laptop-*": override}

        self.assertEqual(self.resolve(instructions, "server-01"), {"program": base})

    def test_override_without_base_applies_only_matching_hosts(self):
        override = {"scope": "system", "schedule": "weekly", "timeout": "1h"}
        instructions = {"program.backup-*": override}

        self.assertEqual(self.resolve(instructions, "backup-01"), {"program": override})
        self.assertEqual(self.resolve(instructions, "Sequencer"), {})

    def test_first_matching_override_wins_in_document_order(self):
        first = {"scope": "system", "schedule": "first", "timeout": "1h"}
        second = {"scope": "system", "schedule": "second", "timeout": "2h"}
        instructions = {
            "program.backup-*": first,
            "program.*": second,
        }

        self.assertEqual(self.resolve(instructions, "backup-01"), {"program": first})

    def test_earlier_catchall_still_wins_over_later_specific_pattern(self):
        first = {"scope": "system", "schedule": "first", "timeout": "1h"}
        second = {"scope": "system", "schedule": "second", "timeout": "2h"}
        instructions = {
            "program.*": first,
            "program.backup-01": second,
        }

        self.assertEqual(self.resolve(instructions, "backup-01"), {"program": first})

    def test_base_position_does_not_beat_matching_override(self):
        base = {"scope": "system", "schedule": "daily", "timeout": "7d"}
        override = {"scope": "system", "schedule": "weekly", "timeout": "5h"}

        instructions_override_last = {
            "program": base,
            "program.Sequencer": override,
        }
        instructions_base_last = {
            "program.Sequencer": override,
            "program": base,
        }

        self.assertEqual(
            self.resolve(instructions_override_last, "Sequencer"),
            {"program": override},
        )
        self.assertEqual(
            self.resolve(instructions_base_last, "Sequencer"),
            {"program": override},
        )

    def test_second_nonmatching_override_does_not_block_later_match(self):
        first = {"scope": "system", "schedule": "first", "timeout": "1h"}
        second = {"scope": "system", "schedule": "second", "timeout": "2h"}
        instructions = {
            "program.nomatch-*": first,
            "program.match-*": second,
        }

        self.assertEqual(self.resolve(instructions, "match-01"), {"program": second})

    def test_false_disables_base_action_for_matching_host(self):
        base = {"scope": "system", "schedule": "daily", "timeout": "7d"}
        instructions = {
            "program": base,
            "program.laptop-*": False,
        }

        self.assertEqual(self.resolve(instructions, "laptop-01"), {"program": False})
        self.assertEqual(self.resolve(instructions, "server-01"), {"program": base})

    def test_none_disables_base_action_for_matching_host(self):
        base = {"scope": "system", "schedule": "daily", "timeout": "7d"}
        instructions = {
            "program": base,
            "program.laptop-*": None,
        }

        self.assertEqual(self.resolve(instructions, "laptop-01"), {"program": None})

    def test_all_keywords_support_host_overrides(self):
        base_values = {
            "install": ["base-install"],
            "pip": ["base-pip"],
            "program": {"scope": "system", "schedule": "daily", "timeout": "1h"},
            "startup": {"scope": "system", "after": "local-fs.target"},
            "disable": ["base-disabled"],
        }
        override_values = {
            "install": ["host-install"],
            "pip": ["host-pip"],
            "program": {"scope": "user", "schedule": "weekly", "timeout": "2h"},
            "startup": {"scope": "user", "after": "network.target"},
            "disable": ["host-disabled"],
        }

        for action in provision.ACTIONS:
            with self.subTest(action=action):
                instructions = {
                    action: base_values[action],
                    f"{action}.special-*": override_values[action],
                }
                resolved = self.resolve(instructions, "special-01")
                self.assertEqual(resolved[action], override_values[action])

                fallback = self.resolve(instructions, "other")
                self.assertEqual(fallback[action], base_values[action])

    def test_override_can_be_defined_without_base_for_all_keywords(self):
        values = {
            "install": ["host-install"],
            "pip": ["host-pip"],
            "program": {"scope": "system", "schedule": "daily", "timeout": "1h"},
            "startup": {"scope": "system", "after": "network.target"},
            "disable": ["host-disabled"],
        }

        for action in provision.ACTIONS:
            with self.subTest(action=action):
                instructions = {f"{action}.only-*": values[action]}
                self.assertEqual(self.resolve(instructions, "only-01"), {action: values[action]})
                self.assertEqual(self.resolve(instructions, "other"), {})

    def test_hostname_with_dots_is_split_at_first_dot(self):
        override = {"scope": "system", "schedule": "daily", "timeout": "1h"}
        instructions = {"program.node.example.com": override}

        self.assertEqual(
            self.resolve(instructions, "node.example.com"),
            {"program": override},
        )
        self.assertEqual(self.resolve(instructions, "node.example"), {})

    def test_hostname_wildcard_with_dots(self):
        override = {"scope": "system", "schedule": "daily", "timeout": "1h"}
        instructions = {"program.node-*.example.com": override}

        self.assertEqual(
            self.resolve(instructions, "node-01.example.com"),
            {"program": override},
        )

    def test_matching_is_case_sensitive(self):
        override = {"scope": "system", "schedule": "daily", "timeout": "1h"}
        instructions = {"program.Sequencer": override}

        self.assertEqual(self.resolve(instructions, "Sequencer"), {"program": override})
        self.assertEqual(self.resolve(instructions, "sequencer"), {})

    def test_multiple_actions_resolve_independently(self):
        base_program = {"scope": "system", "schedule": "daily", "timeout": "7d"}
        override_program = {"scope": "system", "schedule": "weekly", "timeout": "5h"}
        instructions = {
            "install": ["base-install"],
            "install.special": ["special-install"],
            "program": base_program,
            "program.other": override_program,
        }

        resolved = self.resolve(instructions, "special")

        self.assertEqual(
            resolved,
            {"install": ["special-install"], "program": base_program},
        )

    def test_nonmatching_patterns_are_still_validated(self):
        with self.assertRaisesRegex(ValueError, "Unknown action: bogus"):
            self.resolve({"bogus.never-match-*": []}, "host")

    def test_unknown_action_raises(self):
        for instructions in (
            {"bogus": []},
            {"bogus.host": []},
            {"bogus.*": []},
        ):
            with self.subTest(instructions=instructions):
                with self.assertRaisesRegex(ValueError, "Unknown action: bogus"):
                    self.resolve(instructions)

    def test_empty_hostname_pattern_raises(self):
        with self.assertRaisesRegex(ValueError, "Invalid hostname pattern"):
            self.resolve({"program.": {}})

    def test_non_string_key_raises(self):
        with self.assertRaisesRegex(ValueError, "Invalid action key"):
            self.resolve({1: ["pkg"]})

    def test_non_mapping_instructions_raise(self):
        for value in (None, [], "install", 42):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "Header must be a YAML mapping"):
                    provision.resolve_instructions(value, "host")

    def test_empty_instructions_return_empty_mapping(self):
        self.assertEqual(self.resolve({}), {})

    def test_program_and_startup_lists_are_preserved(self):
        programs = [
            {"scope": "system", "schedule": "daily", "timeout": "10m"},
            {"scope": "user", "schedule": "weekly", "timeout": "20m"},
        ]
        startup = [
            {"scope": "system", "after": "local-fs.target"},
            {"scope": "user", "after": "network.target"},
        ]
        override_programs = [{"scope": "system", "schedule": "hourly", "timeout": "5m"}]
        instructions = {
            "program": programs,
            "program.special": override_programs,
            "startup": startup,
        }

        resolved = self.resolve(instructions, "special")

        self.assertEqual(resolved["program"], override_programs)
        self.assertEqual(resolved["startup"], startup)

        fallback = self.resolve(instructions, "other")
        self.assertEqual(fallback["program"], programs)

    def test_override_value_is_not_merged_with_base(self):
        base = {"scope": "system", "schedule": "daily", "timeout": "7d", "persistent": "true"}
        override = {"schedule": "weekly"}
        instructions = {"program": base, "program.Sequencer": override}

        self.assertEqual(self.resolve(instructions, "Sequencer"), {"program": override})


if __name__ == "__main__":
    unittest.main()
