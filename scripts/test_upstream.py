"""Check upstream workload coverage and result accounting."""

import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from upstream_source import INVENTORY, ROOT, checked_source, test_counts, upstream_tests

GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid"]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench = load("official_bench", ROOT / "scripts/benchmark-upstream.py")
runner = load("official_go", ROOT / "scripts/check-upstream-go.py")
adapter = load("fixture", ROOT / "tests/upstream/service-process.py")
SECTION = "Summary:\n  Requests/sec: 8\n  0.1 [8]\t|x\n  99% in 0.001 secs.\n"


class BenchResults(unittest.TestCase):
    def test_mixed_checks_both_reports(self):
        report = "Total Read Ops: 8\n" + SECTION + "Total Write Ops: 8\n" + SECTION
        self.assertTrue(bench.parse_report(report, ("mixed", 16))["passed"])
        partial = report.replace("Total Read Ops: 8", "Total Read Ops: 12")
        self.assertFalse(bench.parse_report(partial, ("mixed", 20))["passed"])
        error = "Error distribution:\n  [4]\trpc error: code = Unavailable\n"
        result = bench.parse_report(partial.replace("Total Write", error + "Total Write"),
                                    ("mixed", 20))
        self.assertFalse(result["passed"])
        self.assertEqual(result["sections"][0]["errors"][0]["count"], 4)

    def test_watch_requires_both_histograms(self):
        self.assertFalse(bench.parse_report(SECTION, (8, 8))["passed"])
        self.assertFalse(bench.parse_report(SECTION + SECTION, (8, 16))["passed"])
        self.assertTrue(bench.parse_report(SECTION + SECTION, (8, 8))["passed"])

    def test_no_success_and_partial_result_fail(self):
        for output in ("", "Error distribution:\n  [8]\tfailure\n", SECTION):
            self.assertFalse(bench.parse_report(output, (16,))["passed"])

    def test_all_failed_reads_keep_the_error(self):
        report = ("Total Read Ops: 8\nError distribution:\n  [8]\trpc error\n"
                  "Total Write Ops: 8\n" + SECTION)
        result = bench.parse_report(report, ("mixed", 16))
        self.assertFalse(result["passed"])
        reads, writes = result["sections"]
        self.assertEqual((reads["operation"], reads["successes"], reads["errors"][0]["count"]),
                         ("Read", 0, 8))
        self.assertEqual(writes["successes"], 8)

    def test_heatmap_unique_cells(self):
        cells = list(bench.heatmap_cases())
        self.assertEqual(len({c.name for c in cells}), 392)

    def test_fixture_puts_every_member_on_rustfs(self):
        store = {"prefix": "upstream-e2e/run", "SLATEDB_S3_TEST_ENDPOINT": "http://127.0.0.1:9",
                 "SLATEDB_S3_TEST_BUCKET": "b", "AWS_ACCESS_KEY_ID": "k",
                 "AWS_SECRET_ACCESS_KEY": "s"}

        def member(count, cluster="/tmp/cluster/0", settings=store):
            names = [f"m{i}" for i in range(count)]
            peers = ",".join(f"{name}=http://127.0.0.1:{2380 + i}" for i, name in enumerate(names))
            argv = ["--name", "m0", "--initial-cluster", peers,
                    "--listen-client-urls", "http://127.0.0.1:2379",
                    "--advertise-client-urls", "http://127.0.0.1:2379",
                    "--listen-peer-urls", "http://127.0.0.1:2380",
                    "--initial-advertise-peer-urls", "http://127.0.0.1:2380",
                    "--data-dir", "/tmp/m0", "--fixture-cluster", cluster]
            for i, name in enumerate(names[1:], 1):
                argv += ["--fixture-client", f"{name}=http://127.0.0.1:{2390 + i}"]
            return adapter.service_args(argv, settings)

        def prefix(command):
            return command[command.index("--s3-prefix") + 1]

        command, env = member(3)
        self.assertIn("--s3-bucket", command)
        self.assertEqual(env["AWS_SECRET_ACCESS_KEY"], "s")
        # A restart keeps the prefix. Another cluster gets another prefix.
        self.assertEqual(prefix(command), prefix(member(3)[0]))
        self.assertNotEqual(prefix(command), prefix(member(3, "/tmp/other/0")[0]))
        self.assertTrue(prefix(command).startswith("upstream-e2e/run/"))
        single, env = member(1)
        self.assertIn("--s3-bucket", single)
        self.assertEqual(env["AWS_ACCESS_KEY_ID"], "k")
        with self.assertRaises(ValueError):
            member(3, settings=None)

    def test_fixture_rejects_unknown_semantics(self):
        with self.assertRaises(ValueError):
            adapter.local_url("unix://localhost:21379")
        with self.assertRaises(ValueError):
            adapter.local_url("http://local.invalid:21379")


class GoResults(unittest.TestCase):
    def test_selection_across_packages(self):
        events = [
            {"Action": "output", "Package": "empty", "Output": "testing: warning: no tests to run"},
            {"Action": "run", "Package": "kv", "Test": "TestKV"},
            {"Action": "pass", "Package": "kv", "Test": "TestKV"},
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "events"
            for package, matched in (("other", True), ("kv", False)):
                events[0]["Package"] = package
                path.write_text("".join(json.dumps(event) + "\n" for event in events))
                result = runner.run_go(["cat", path], root, root / "log.gz", "TestKV", "unit")
                self.assertEqual(result["passed"], matched)


def committed_repository(path, files):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "pin"], cwd=path, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()


class SourceCoverage(unittest.TestCase):
    def test_import_from_a_changed_checkout_writes_nothing(self):
        importer = load("import_tests", ROOT / "scripts/import-etcd-tests.py")
        with tempfile.TemporaryDirectory() as temp:
            source, destination = Path(temp) / "etcd", Path(temp) / "repo"
            test = "tests/common/alarm_test.go"
            pin = committed_repository(source, {test: "package common\n\nfunc TestAlarm() {}\n"})
            committed_repository(destination, {
                "tests/compat/upstream_common_alarm_test.go": "package compat\n",
                "tests/upstream/etcd-inventory.json": "{}\n"})
            (source / test).write_text("package common\n\nfunc TestAlarmRenamed() {}\n")
            with mock.patch.object(importer, "PIN", pin), \
                    mock.patch.object(importer, "ROOT", destination), \
                    mock.patch.object(sys, "argv", ["import", "--source", str(source)]):
                with self.assertRaisesRegex(ValueError, "changed test files"):
                    importer.main()
            status = subprocess.check_output(["git", "status", "--porcelain"], cwd=destination,
                                             text=True)
            self.assertEqual(status, "")

    def test_changed_test_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            committed_repository(source, {"kv_test.go": "package kv\n\nfunc TestAlarm() {}\n"})
            test = source / "kv_test.go"
            self.assertEqual([row["name"] for row in upstream_tests(source, set())], ["TestAlarm"])
            # A renamed test with HEAD unchanged: unstaged, then staged.
            test.write_text("package kv\n\nfunc TestAlarmRenamed(t *testing.T) {}\n")
            with self.assertRaises(ValueError):
                upstream_tests(source, set())
            subprocess.run(["git", "add", "kv_test.go"], cwd=source, check=True)
            with self.assertRaises(ValueError):
                upstream_tests(source, set())
            subprocess.run(["git", "reset", "-q", "--hard"], cwd=source, check=True)
            (source / "new_test.go").write_text("package kv\n")
            with self.assertRaises(ValueError):
                upstream_tests(source, set())
            (source / "new_test.go").unlink()
            # Other files may change, for example generated failpoints.
            (source / "kv.go").write_text("package kv\n")
            self.assertEqual(len(upstream_tests(source, set())), 1)

    def test_suite_matches_pinned_checkout(self):
        source = checked_source(ROOT / "reference/etcd")
        files = subprocess.check_output(["git", "ls-files", "*_test.go"], cwd=source,
                                        text=True).splitlines()
        actual = {(f, name) for f in files for name in re.findall(
            r"^func ((?:Test|Fuzz|Benchmark|Example)\w*)\s*\(", (source / f).read_text(), re.M)}
        tests = upstream_tests(source)
        self.assertEqual(actual, {(row["file"], row["name"]) for row in tests})
        # The inventory keeps the counts of the pinned checkout. A changed pin must update them.
        inventory = json.loads(INVENTORY.read_text())
        self.assertEqual(test_counts(tests),
                         {key: inventory[key] for key in ("functions", "families", "dispositions")})
        cli = build_commands(source)
        self.assertEqual(cli, {case.command.split(" --")[0].split()[0]
                               if case.name != "mvcc-put" else "mvcc put"
                               for case in bench.cases(False)})
        options = mock.Mock(benchtime="1x", fuzztime="1x")
        packages = {package for package, _ in runner.go_cases(source, "go-bench", options)}
        self.assertEqual(packages, {str(Path(f).parent) for f, n in actual
                                    if n.startswith("Benchmark")})


def build_commands(source):
    commands = set()
    for path in (source / "tools/benchmark/cmd").glob("*.go"):
        code = path.read_text()
        if "RootCmd.AddCommand(" in code and path.name != "mvcc.go":
            commands.add(re.search(r'Use:\s+"([^ "]+)', code)[1])
        if "mvccCmd.AddCommand(" in code:
            commands.add("mvcc " + re.search(r'Use:\s+"([^ "]+)', code)[1])
    return commands


if __name__ == "__main__":
    unittest.main()
