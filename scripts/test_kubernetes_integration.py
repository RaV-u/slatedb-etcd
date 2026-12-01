"""Check the package selection and the verdict of check-kubernetes-integration.py.

The tests replace the clusters and the Go test runs with fakes. They need no Go or Kubernetes.
The source checks use a small local git repository.
"""

from contextlib import ExitStack
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
spec = importlib.util.spec_from_file_location(
    "check_kubernetes_integration", Path(__file__).with_name("check-kubernetes-integration.py"))
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def passed(test):
    return [("run", test), ("pass", test)]


def failed(test, message="different error"):
    return [("run", test), ("output", test, f"    a_test.go:1: {message}\n"), ("fail", test)]


def default(package, backend):
    """Return the events, the test exit code, and the test2json exit code of one fake run."""
    return passed("TestA"), 0, 0


class Fakes:
    """Fake members and test runs. `script(package, backend)` gives the result of each run."""

    def __init__(self, script=default, start_error=None):
        self.script, self.start_error, self.directories = script, start_error, []
        self.started = False

    def start_cluster(self, stack, directory, executable, backend, *_):
        self.started = True
        if self.start_error:
            raise self.start_error
        self.directories.append(sorted(p.name for p in directory.iterdir()))
        (directory / "data-0").mkdir()
        port = 1000 if backend == "etcd" else 2000
        return ",".join(f"127.0.0.1:{port + i}" for i in range(3))

    def run_package(self, kubernetes, binary, package, url, log, args):
        events, code, converted = self.script(package, log.parent.name)
        lines = [{"Action": "output", "Output": f"etcd already running at {url}\n"}]
        for action, test, *output in events:
            lines.append(dict({"Action": action, "Test": test},
                              **({"Output": output[0]} if output else {})))
        log.write_text("".join(json.dumps(dict(line, Package=package)) + "\n" for line in lines))
        return code, converted, 1.0


class Fixture(unittest.TestCase):
    """A fake Kubernetes checkout and a work directory."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.kubernetes = self.root / "kubernetes"
        for package in ("good", "other", "objectmeta"):
            (self.kubernetes / "test/integration" / package).mkdir(parents=True)
        self.work = self.root / "work"

    def main(self, fakes, packages, *flags, check_source=False):
        """Run the script with fakes. Return the exit status and the summary of the last run."""
        header = {"kubernetes": runner.KUBERNETES_TAG, "packages": {}}
        argv = ["check", "--kubernetes", str(self.kubernetes), "--etcd", str(self.root / "etcd"),
                "--work", str(self.work), "--packages", packages, *flags]
        with ExitStack() as stack:
            if not check_source:
                stack.enter_context(mock.patch.object(runner, "check_source", lambda *_: None))
            for name, fake in (("describe", lambda *_: dict(header, packages={})),
                               ("start_cluster", fakes.start_cluster),
                               ("run_package", fakes.run_package),
                               ("build", lambda k, p, o: o / "fake.test"),
                               ("healthy", lambda *_: True)):
                stack.enter_context(mock.patch.object(runner, name, fake))
            stack.enter_context(mock.patch.object(sys, "argv", argv))
            stack.enter_context(mock.patch("builtins.print"))
            with self.assertRaises(SystemExit) as exit:
                runner.main()
        if not isinstance(exit.exception.code, int):
            return exit.exception.code, None
        return exit.exception.code, self.summary()

    def summary(self):
        runs = sorted(self.work.glob("run-*"), key=lambda p: int(p.name[4:]))
        return json.loads((runs[-1] / "summary.json").read_text())


class Runner(Fixture):
    def test_presets_select_all_53_packages_once(self):
        self.assertEqual(len(runner.expand("main")), 42)
        self.assertEqual(len(runner.expand("extra")), 11)
        self.assertEqual(runner.expand("all"), runner.expand("main,extra"))
        self.assertEqual(len(runner.expand("all")), 53)
        self.assertEqual(runner.expand("etcd,main")[:2], ["etcd", "apiserver"])
        self.assertEqual(runner.expand("a, b,,a"), ["a", "b"])

    def test_complete_run_passes(self):
        code, summary = self.main(Fakes(), "good")
        self.assertEqual(code, 0)
        self.assertTrue(summary["complete"])
        self.assertTrue(summary["passed"])

    def test_missing_package_fails_and_is_listed(self):
        code, summary = self.main(Fakes(), "good,missing")
        self.assertEqual(code, 1)
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["incomplete"], {"missing": "no such package"})
        self.assertIn("service", summary["packages"]["good"])

    def test_exit_one_without_failed_test_is_incomplete(self):
        def script(package, backend):
            return passed("TestA"), (1 if backend == "service" else 0), 0

        code, summary = self.main(Fakes(script), "good")
        self.assertEqual(code, 1)
        self.assertEqual(summary["incomplete"], {"good": "service: exit 1 without a failed test"})

    def test_interrupted_binary_with_a_shared_failure_is_incomplete(self):
        # Both backends fail TestA. The service process stops during TestB.
        def script(package, backend):
            if backend == "etcd":
                return failed("TestA") + passed("TestB"), 1, 0
            return failed("TestA") + [("run", "TestB")], 2, 0

        code, summary = self.main(Fakes(script), "good")
        self.assertEqual(code, 1)
        self.assertFalse(summary["complete"])
        self.assertFalse(summary["passed"])
        self.assertEqual(summary["incomplete"], {"good": "service: no result for TestB"})

    def test_abnormal_exit_after_all_results_is_incomplete(self):
        def script(package, backend):
            return failed("TestA"), (-9 if backend == "service" else 1), 0

        code, summary = self.main(Fakes(script), "good")
        self.assertEqual(code, 1)
        self.assertEqual(summary["incomplete"], {"good": "service: abnormal exit -9"})

    def test_test2json_error_is_incomplete(self):
        def script(package, backend):
            return passed("TestA"), 0, (1 if backend == "etcd" else 0)

        code, summary = self.main(Fakes(script), "good")
        self.assertEqual(code, 1)
        self.assertEqual(summary["incomplete"], {"good": "etcd: test2json exit 1"})

    def test_service_only_failure_fails_a_complete_run(self):
        def script(package, backend):
            if package == "good":
                return (failed("TestLarge") if backend == "service" else passed("TestLarge")), \
                    (1 if backend == "service" else 0), 0
            # A failure on both backends is not a service-only failure.
            return failed("TestB"), 1, 0

        code, summary = self.main(Fakes(script), "good,other")
        self.assertEqual(code, 1)
        self.assertTrue(summary["complete"])
        self.assertEqual([(r["package"], r["test"]) for r in summary["service_only"]],
                         [("good", "TestLarge")])
        self.assertEqual(summary["service_only"][0]["message"], "a_test.go:1: different error")

    def test_filter_without_a_match_fails(self):
        def script(package, backend):
            return [], 0, 0  # Go exits 0 if -test.run matches no test.

        code, summary = self.main(Fakes(script), "good,other", "--run", "NoMatchingTest")
        self.assertEqual(code, 1)
        self.assertFalse(summary["complete"])
        self.assertFalse(summary["passed"])
        self.assertEqual(summary["incomplete"], {
            runner.ALL_PACKAGES: "etcd: no test ran, --run 'NoMatchingTest' matched no test"})

    def test_selection_without_tests_fails(self):
        code, summary = self.main(Fakes(lambda *_: ([], 0, 0)), "objectmeta")
        self.assertEqual(code, 1)
        self.assertEqual(summary["incomplete"], {runner.ALL_PACKAGES: "etcd: no test ran"})

    def test_package_without_tests_in_a_run_with_tests_passes(self):
        def script(package, backend):
            return ([] if package == "objectmeta" else passed("TestA")), 0, 0

        code, summary = self.main(Fakes(script), "good,objectmeta", "--run", "TestA")
        self.assertEqual(code, 0)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["packages"]["objectmeta"]["service"]["results"], {})

    def test_start_error_still_writes_the_summary(self):
        error = RuntimeError("Cluster did not become healthy")
        with self.assertRaises(RuntimeError):
            self.main(Fakes(start_error=error), "good")
        summary = self.summary()
        self.assertEqual(summary["incomplete"], {"good": "not run"})
        self.assertFalse(summary["passed"])

    def test_files_in_the_work_directory_are_preserved(self):
        planted = self.work / "etcd" / "notes"
        planted.parent.mkdir(parents=True)
        planted.write_text("user notes")
        (self.work / "summary.json").write_text("user summary")
        code, _ = self.main(Fakes(), "good")
        self.assertEqual(code, 0)
        self.assertEqual(planted.read_text(), "user notes")
        self.assertEqual((self.work / "summary.json").read_text(), "user summary")
        self.assertTrue((self.work / "run-1" / runner.SENTINEL).is_file())

    def test_repeated_run_uses_a_new_directory(self):
        self.main(Fakes(), "good")
        stale = self.work / "run-1" / "service" / "data-0" / "stale"
        stale.write_text("old member data")
        fakes = Fakes()
        code, _ = self.main(fakes, "good")
        self.assertEqual(code, 0)
        self.assertEqual(fakes.directories, [[], []])
        self.assertTrue((self.work / "run-2" / "summary.json").is_file())
        self.assertEqual(stale.read_text(), "old member data")

    def test_bad_arguments_are_rejected(self):
        for flags in (["--backends", "etcd,other"], ["--packages", ","]):
            argv = ["check", "--kubernetes", "k", "--etcd", "e", *flags]
            with mock.patch.object(sys, "argv", argv), mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit) as exit:
                    runner.main()
            self.assertEqual(exit.exception.code, 2)


class Source(Fixture):
    """Check the Kubernetes checkout before a cluster starts."""

    def setUp(self):
        super().setUp()
        for package, test in (("good", "a_test.go"), ("other", "b_test.go")):
            (self.kubernetes / "test/integration" / package / test).write_text("package x\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "v1.34.1")
        commit = self.git("rev-parse", "HEAD").strip()
        patch = mock.patch.object(runner, "KUBERNETES_COMMIT", commit)
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", *arguments], cwd=self.kubernetes,
                              check=True, capture_output=True, text=True).stdout

    def refused(self, packages="good"):
        """Return the error message. Check that no cluster and no run directory started."""
        fakes = Fakes()
        code, _ = self.main(fakes, packages, check_source=True)
        self.assertIsInstance(code, str)
        self.assertFalse(fakes.started)
        self.assertEqual(list(self.work.glob("run-*")), [])
        return code

    def test_clean_checkout_is_accepted(self):
        # An untracked file in a package that is not selected does not change the run.
        (self.kubernetes / "test/integration/other/added_test.go").write_text("package x\n")
        code, summary = self.main(Fakes(), "good", check_source=True)
        self.assertEqual(code, 0)
        self.assertTrue(summary["passed"])

    def test_other_commit_is_refused(self):
        (self.kubernetes / "README").write_text("next\n")
        self.git("add", "README")
        self.git("commit", "-q", "-m", "next")
        self.assertIn("Expected Kubernetes v1.34.1 at commit", self.refused())

    def test_edited_test_file_is_refused(self):
        (self.kubernetes / "test/integration/other/b_test.go").write_text("package y\n")
        self.assertIn("changed: test/integration/other/b_test.go", self.refused())

    def test_staged_test_file_is_refused(self):
        (self.kubernetes / "test/integration/good/a_test.go").write_text("package y\n")
        self.git("add", ".")
        self.assertIn("changed: test/integration/good/a_test.go", self.refused())

    def test_added_test_file_is_refused(self):
        (self.kubernetes / "test/integration/good/added_test.go").write_text("package x\n")
        self.assertIn("untracked: test/integration/good/added_test.go", self.refused())

    def test_added_test_file_with_a_non_ascii_name_is_refused(self):
        # Without -z, git quotes this path, and the quoted path does not match the directory.
        (self.kubernetes / "test/integration/good/café_test.go").write_text("package x\n")
        self.assertIn("untracked: test/integration/good/café_test.go", self.refused())

    def test_renamed_test_file_is_refused(self):
        self.git("mv", "test/integration/other/b_test.go", "test/integration/other/c_test.go")
        self.assertIn("changed: test/integration/other/b_test.go -> "
                      "test/integration/other/c_test.go", self.refused())


if __name__ == "__main__":
    unittest.main()
