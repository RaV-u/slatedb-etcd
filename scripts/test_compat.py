"""Check the test selection of check-compat.py."""

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "check_compat", Path(__file__).with_name("check-compat.py"))
compat = importlib.util.module_from_spec(spec)
sys.modules["check_compat"] = compat
spec.loader.exec_module(compat)


def module(root, files):
    (root / "go.mod").write_text("module fixture\n\ngo 1.24\n")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


UNTAGGED = 'package {0}\n\nimport "testing"\n\nfunc {1}(t *testing.T) {{}}\n'
TAGGED = "//go:build upstream\n\n" + UNTAGGED


class TaggedOnly(unittest.TestCase):
    def test_skip_names_only_untagged_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module(root, {"a_test.go": UNTAGGED.format("fixture", "TestLocal"),
                          "b_test.go": TAGGED.format("fixture", "TestImported"),
                          "cmd/tool/c_test.go": UNTAGGED.format("tool", "TestTool")})
            self.assertEqual(compat.untagged_skip(root, "upstream"), "^(TestLocal|TestTool)$")

    def test_same_name_in_another_package_fails(self):
        # A tagged test in one package must not be skipped by an untagged name of another.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module(root, {"a_test.go": UNTAGGED.format("fixture", "TestDifferentialKV"),
                          "cmd/tool/b_test.go": TAGGED.format("tool", "TestDifferentialKV")})
            with self.assertRaises(SystemExit) as error:
                compat.untagged_skip(root, "upstream")
            self.assertIn("fixture/cmd/tool.TestDifferentialKV", str(error.exception))

    def test_same_untagged_name_in_two_packages_is_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module(root, {"a_test.go": UNTAGGED.format("fixture", "TestShared"),
                          "cmd/tool/b_test.go": UNTAGGED.format("tool", "TestShared")})
            self.assertEqual(compat.untagged_skip(root, "upstream"), "^(TestShared)$")


if __name__ == "__main__":
    unittest.main()
