"""Check the package selection and the verdict of check-kubernetes-integration.py.

The tests replace the clusters and the Go test runs with fakes. They need no Go or Kubernetes.
"""

import importlib.util
import json
from pathlib import Path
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

    def start_cluster(self, stack, directory, executable, backend, *_):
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


class Runner(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.kubernetes = self.root / "kubernetes"
        for package in ("good", "other"):
            (self.kubernetes / "test/integration" / package).mkdir(parents=True)
        self.work = self.root / "work"

    def main(self, fakes, packages):
        header = {"kubernetes": runner.KUBERNETES_TAG, "packages": {}}
        argv = ["check", "--kubernetes", str(self.kubernetes), "--etcd", str(self.root / "etcd"),
                "--work", str(self.work), "--packages", packages]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(runner, "describe", lambda *_: dict(header, packages={})), \
                mock.patch.object(runner, "start_cluster", fakes.start_cluster), \
                mock.patch.object(runner, "run_package", fakes.run_package), \
                mock.patch.object(runner, "build", lambda k, p, o: o / "fake.test"), \
                mock.patch.object(runner, "healthy", lambda *_: True), \
                mock.patch("builtins.print"):
            with self.assertRaises(SystemExit) as exit:
                runner.main()
        return exit.exception.code, self.summary()

    def summary(self):
        runs = sorted(self.work.glob("run-*"), key=lambda p: int(p.name[4:]))
        return json.loads((runs[-1] / "summary.json").read_text())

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


if __name__ == "__main__":
    unittest.main()
