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


def event(package, action, test=None, output=None):
    value = {"Action": action, "Package": package}
    if test:
        value["Test"] = test
    if output is not None:
        value["Output"] = output
    return json.dumps(value) + "\n"


class Fakes:
    """Fake members and test runs. `fail` maps (package, backend) to a failed test name."""

    def __init__(self, fail=None, start_error=None):
        self.fail, self.start_error, self.directories = fail or {}, start_error, []

    def start_cluster(self, stack, directory, executable, backend, *_):
        if self.start_error:
            raise self.start_error
        self.directories.append(sorted(p.name for p in directory.iterdir()))
        (directory / "data-0").mkdir()
        port = 1000 if backend == "etcd" else 2000
        return ",".join(f"127.0.0.1:{port + i}" for i in range(3))

    def run_package(self, kubernetes, binary, package, url, log, args):
        backend = log.parent.name
        failed = self.fail.get((package, backend))
        lines = [event(package, "output", output=f"etcd already running at {url}\n"),
                 event(package, "run", "TestA"), event(package, "pass", "TestA")]
        # The test that fails on one backend passes on the other.
        lines += [event(package, "pass", name) for (other, where), name in self.fail.items()
                  if other == package and where != backend]
        if failed:
            lines += [event(package, "output", failed, "    a_test.go:1: different error\n"),
                      event(package, "fail", failed)]
        elif package == "both":
            lines += [event(package, "fail", "TestB")]
        log.write_text("".join(lines))
        return (1 if failed or package == "both" else 0), 1.0


class Runner(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.kubernetes = self.root / "kubernetes"
        for package in ("good", "both", "apiserver/apply"):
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
        return exit.exception.code, json.loads((self.work / "summary.json").read_text())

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

    def test_exit_without_failed_test_is_incomplete(self):
        fakes = Fakes()
        run = fakes.run_package

        def crash(kubernetes, binary, package, url, log, args):
            run(kubernetes, binary, package, url, log, args)
            return (2 if log.parent.name == "service" else 0), 1.0

        fakes.run_package = crash
        code, summary = self.main(fakes, "good")
        self.assertEqual(code, 1)
        self.assertEqual(summary["incomplete"], {"good": "service: exit 2 without a failed test"})

    def test_service_only_failure_fails_a_complete_run(self):
        fakes = Fakes(fail={("apiserver/apply", "service"): "TestLarge"})
        code, summary = self.main(fakes, "apiserver/apply,both")
        self.assertEqual(code, 1)
        self.assertTrue(summary["complete"])
        self.assertEqual([(r["package"], r["test"]) for r in summary["service_only"]],
                         [("apiserver/apply", "TestLarge")])
        self.assertEqual(summary["service_only"][0]["message"], "a_test.go:1: different error")

    def test_start_error_still_writes_the_summary(self):
        error = RuntimeError("Cluster did not become healthy")
        with self.assertRaises(RuntimeError):
            self.main(Fakes(start_error=error), "good")
        summary = json.loads((self.work / "summary.json").read_text())
        self.assertEqual(summary["incomplete"], {"good": "not run"})
        self.assertFalse(summary["passed"])

    def test_repeated_run_starts_on_empty_directories(self):
        self.main(Fakes(), "good")
        (self.work / "service" / "data-0" / "stale").write_text("old member data")
        fakes = Fakes()
        code, _ = self.main(fakes, "good")
        self.assertEqual(code, 0)
        self.assertEqual(fakes.directories, [[], []])

    def test_bad_arguments_are_rejected(self):
        for flags in (["--backends", "etcd,other"], ["--packages", ","]):
            argv = ["check", "--kubernetes", "k", "--etcd", "e", *flags]
            with mock.patch.object(sys, "argv", argv), mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit) as exit:
                    runner.main()
            self.assertEqual(exit.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
