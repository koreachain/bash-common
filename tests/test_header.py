import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from support import make_header, provision, write_script


class ReadHeaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_reads_header_after_shebang_until_non_comment(self):
        path = write_script(
            self.tmp.name,
            "sample.sh",
            yaml_text="install:\n  - pkg-a",
            body="echo running\n",
        )

        header = provision.read_header(str(path))

        self.assertIsNotNone(header)
        self.assertTrue(header.startswith("---\n"))
        self.assertIn("install:\n", header)
        self.assertIn("  - pkg-a\n", header)
        self.assertNotIn("echo running", header)

    def test_stops_at_code_even_when_later_comments_exist(self):
        path = pathlib.Path(self.tmp.name) / "mixed.sh"
        path.write_text(
            "#!/bin/sh\n"
            "# ---\n"
            "# install:\n"
            "#   - first\n"
            "echo code\n"
            "# install:\n"
            "#   - second\n"
        )

        header = provision.read_header(str(path))

        self.assertIn("  - first\n", header)
        self.assertNotIn("second", header)

    def test_returns_none_without_header_marker(self):
        path = write_script(
            self.tmp.name,
            "no-marker.sh",
            header_text="# install:\n#   - pkg\n",
        )

        self.assertIsNone(provision.read_header(str(path)))

    def test_returns_none_without_shebang(self):
        path = pathlib.Path(self.tmp.name) / "no-shebang.sh"
        path.write_text("# ---\n# install:\n#   - pkg\n")

        self.assertIsNone(provision.read_header(str(path)))

    def test_returns_none_for_script_without_comments(self):
        path = pathlib.Path(self.tmp.name) / "plain.sh"
        path.write_text("#!/bin/sh\necho plain\n")

        self.assertIsNone(provision.read_header(str(path)))

    def test_returns_none_when_marker_lacks_comment_space(self):
        path = pathlib.Path(self.tmp.name) / "tight.sh"
        path.write_text("#!/bin/sh\n#---\n# install:\n#   - pkg\n")

        self.assertIsNone(provision.read_header(str(path)))

    def test_header_indentation_is_preserved_after_comment_prefix(self):
        path = write_script(
            self.tmp.name,
            "indented.sh",
            yaml_text="install:\n  - pkg",
        )

        header = provision.read_header(str(path))

        self.assertIn("install:\n", header)
        self.assertIn("  - pkg\n", header)

    def test_blank_comment_lines_are_preserved(self):
        header_text = make_header("install:\n\n  - pkg")
        path = write_script(self.tmp.name, "blank.sh", header_text=header_text)

        header = provision.read_header(str(path))

        instructions = provision.parse_header(header)
        self.assertEqual(instructions, {"install": ["pkg"]})

    def test_header_can_include_dotted_keys(self):
        yaml_text = (
            "program:\n"
            "  scope: system\n"
            '"program.Sequencer":\n'
            "  scope: system\n"
        )
        path = write_script(self.tmp.name, "dotted.sh", yaml_text=yaml_text)

        instructions = provision.parse_header(provision.read_header(str(path)))

        self.assertEqual(
            list(instructions),
            ["program", "program.Sequencer"],
        )


class ParseHeaderTests(unittest.TestCase):
    def test_mapping_is_returned(self):
        parsed = provision.parse_header("---\ninstall:\n  - a\n")

        self.assertEqual(parsed, {"install": ["a"]})

    def test_empty_document_returns_empty_mapping(self):
        self.assertEqual(provision.parse_header("---\n"), {})
        self.assertEqual(provision.parse_header(""), {})

    def test_list_document_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Header must be a YAML mapping"):
            provision.parse_header("---\n- a\n- b\n")

    def test_scalar_document_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Header must be a YAML mapping"):
            provision.parse_header("---\njust-a-string\n")

    def test_invalid_yaml_is_rejected(self):
        with self.assertRaises(provision.yaml.YAMLError):
            provision.parse_header("---\ninstall: [unclosed\n")


if __name__ == "__main__":
    unittest.main()
