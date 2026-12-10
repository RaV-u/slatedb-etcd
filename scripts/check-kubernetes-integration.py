#!/usr/bin/env python3
"""Run selected Kubernetes integration packages against etcd and against the service.

The Kubernetes tests start kube-apiserver in the test process. `KUBE_INTEGRATION_ETCD_URL`
names the external etcd. The script starts two three-member clusters: etcd from the `--etcd`
release binary, and the service on one RustFS server. It builds each test package once, then runs
it on each backend in turn, so that both backends see the same host load.

Each run creates a new `run-N` directory below `--work`, with new member data. It holds the raw
`test2json` logs and `summary.json`. The script deletes no files. It prints a Markdown table and
the tests that fail only on the service. Run it on a host with Go, from any directory:

    python3 scripts/rustfs_fixture.py -- python3 scripts/check-kubernetes-integration.py \\
        --kubernetes ~/src/kubernetes --etcd ~/etcd-v3.6.5-linux-amd64/etcd --work tmp/k8s-it

`--packages` takes package paths and the presets `main` (42 packages), `extra` (11), and `all`.
Before it starts a cluster, the script checks that the Kubernetes checkout is at the v1.34.1
commit. The checkout must have no staged or unstaged change. A selected package directory must have
no untracked file.

The exit status is 0 only for a complete comparison without service-only failures. A comparison is
incomplete if a package is missing, does not build, or has no usable result on a backend. A test
that started without a final result, an abnormal exit, or a test2json error leaves no usable result.
A comparison is also incomplete if no test ran on a backend in all the selected packages, for
example because `--run` matched no test. One package without tests, such as `objectmeta`, is
permitted. `summary.json` lists these packages under `incomplete`, also after an error.
"""

import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

from upstream_source import start_cluster

ROOT = Path(__file__).resolve().parents[1]
KUBERNETES_TAG = "v1.34.1"
KUBERNETES_COMMIT = "93248f9ae092f571eb870b7664c534bfc7d00f03"
# The `incomplete` key of a reason that applies to all the selected packages.
ALL_PACKAGES = "all packages"
QUOTA = 8 * 1024 * 1024 * 1024  # The quota that the Kubernetes test etcd uses.
SENTINEL = ".kubernetes-integration-run"
# The etcd storage packages come first.
PACKAGES = [
    "etcd", "apiserver", "apimachinery", "apimachinery/apply", "controlplane",
    "controlplane/transformation", "storageversion", "storageversionmigrator", "garbagecollector",
    "namespace", "quota", "apiserver/apply", "apiserver/discovery", "apiserver/openapi",
    "apiserver/flowcontrol", "apiserver/cel", "apiserver/admissionwebhook",
    "apiserver/coordinatedleaderelection", "apiserver/anonymous", "apiserver/podlogs",
    "apiserver/portforward", "apiserver/peerproxy", "apiserver/certreload", "apiserver/oidc",
    "apiserver/tracing", "controlplane/audit", "configmap", "secrets", "serviceaccount",
    "deployment", "replicaset", "daemonset", "statefulset", "job", "pods", "endpointslice",
    "defaulttolerationseconds", "events", "dryrun", "objectmeta", "client", "scheduler",
]
# The second run of results/kubernetes/integration.md added these packages.
EXTRA = [
    "auth", "cronjob", "disruption", "evictions", "podgc", "scale", "servicecidr",
    "replicationcontroller", "ttlcontroller", "service", "endpoints",
]
PRESETS = {"main": PACKAGES, "extra": EXTRA, "all": PACKAGES + EXTRA}


def expand(value):
    """Return the packages of a comma-separated list of package paths and presets."""
    packages = []
    for item in value.split(","):
        for package in PRESETS.get(item.strip(), [item.strip()]):
            if package and package not in packages:
                packages.append(package)
    return packages


def go_env():
    # Use the Go toolchain on PATH and the vendor tree of the Kubernetes checkout.
    return dict(os.environ, GOTOOLCHAIN="local", GOFLAGS="-mod=vendor")


def build(kubernetes, package, output):
    target = output / (package.replace("/", "_") + ".test")
    subprocess.run(["go", "test", "-c", "-o", target, "./test/integration/" + package],
                   cwd=kubernetes, env=go_env(), check=True)
    return target


def run_package(kubernetes, binary, package, url, log, args):
    """Run one test binary through test2json.

    Return the exit codes of the test binary and of test2json, and the run time.
    """
    command = [binary, "-test.v=test2json", "-test.count=1", "-test.timeout=" + args.timeout]
    if args.run:
        command.append("-test.run=" + args.run)
    # The tests that call RunCustomEtcd start a private etcd from PATH.
    env = dict(go_env(), KUBE_INTEGRATION_ETCD_URL=url,
               PATH=f"{args.etcd.parent}{os.pathsep}{os.environ['PATH']}")
    started = time.monotonic()
    with log.open("w") as out:
        converter = subprocess.Popen(["go", "tool", "test2json", "-t", "-p", package],
                                     stdin=subprocess.PIPE, stdout=out, env=env)
        test = subprocess.Popen(command, cwd=kubernetes / "test/integration" / package,
                                stdout=converter.stdin, stderr=subprocess.STDOUT, env=env)
        converter.stdin.close()
        code = test.wait()
        converted = converter.wait()
    return code, converted, time.monotonic() - started


def failure_message(lines):
    """Keep the assertion lines of a failed test, or the end of its output without them."""
    assertions = [line.strip() for line in lines if re.match(r"\s+\w+_test\.go:\d+: ", line)]
    return "\n".join(assertions[-20:])[-4000:] if assertions else "".join(lines)[-4000:]


def summarize(log, url):
    """Count the final result of each test and keep the output of each failed test."""
    results, output, package_output, started = {}, {}, [], set()
    for line in log.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        name, action = event.get("Test"), event.get("Action")
        if action == "output":
            (output.setdefault(name, []) if name else package_output).append(event["Output"])
        elif name and action == "run":
            started.add(name)
        elif name and action in ("pass", "fail", "skip"):
            results[name] = action
    names = set(results)
    leaves = {name: result for name, result in results.items()
              if not any(other.startswith(name + "/") for other in names)}
    top = {name: result for name, result in results.items() if "/" not in name}
    text = "".join(package_output)
    return {
        "top": dict(Counter(top.values())),
        "leaf": dict(Counter(leaves.values())),
        "results": results,
        # A test without a final result stopped with its process, for example at a crash.
        "unfinished": sorted(started - set(results)),
        "failures": {name: failure_message(output.get(name, []))
                     for name, result in results.items() if result == "fail"},
        # A missing line means that EtcdMain could not reach the backend and started its own etcd.
        "external": f"etcd already running at {url}" in text,
        "package_tail": text[-3000:],
    }


def table(summary, backends):
    lines = ["| Package | " + " | ".join(f"{b} pass/fail/skip" for b in backends) + " |",
             "| --- |" + " --- |" * len(backends)]
    for package, runs in summary["packages"].items():
        if "error" in runs:
            lines.append(f"| {package} | " + " | ".join([runs["error"]] * len(backends)) + " |")
            continue
        cells = []
        for backend in backends:
            run = runs.get(backend)
            if run is None:
                cells.append("not run")
                continue
            top = run["top"]
            cell = f"{top.get('pass', 0)}/{top.get('fail', 0)}/{top.get('skip', 0)}"
            if run["exit_code"] != 0 and not top.get("fail"):
                cell += f" (exit {run['exit_code']})"
            cells.append(cell)
        lines.append(f"| {package} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def service_only(summary):
    rows = []
    for package, runs in summary["packages"].items():
        if "etcd" not in runs or "service" not in runs:
            continue
        reference, results = runs["etcd"]["results"], runs["service"]["results"]
        failed = {name for name, result in results.items() if result == "fail"}
        for name in sorted(failed):
            # A parent fails with its children. Report only the children.
            if any(other.startswith(name + "/") for other in failed):
                continue
            if reference.get(name) == "pass":
                rows.append((package, name, runs["service"]["failures"].get(name, "")))
    return rows


def incomplete(summary, packages, backends):
    """Return each package without a usable result on every backend, with the reason."""
    reasons = {}
    for package in packages:
        runs = summary["packages"].get(package)
        if runs is None or "error" in runs:
            reasons[package] = runs["error"] if runs else "not run"
            continue
        for backend in backends:
            run = runs.get(backend)
            if run is None:
                reason = "not run"
            elif not run["external"]:
                reason = "did not use the external backend"
            elif not run["healthy_after"]:
                reason = "members unhealthy after the package"
            elif run["converter_exit"] != 0:
                reason = f"test2json exit {run['converter_exit']}"
            elif run["unfinished"]:
                reason = "no result for " + ", ".join(run["unfinished"][:5])
            elif run["exit_code"] not in (0, 1):
                # Go exits 1 for failed tests. Another status is a timeout, a signal, or a crash.
                reason = f"abnormal exit {run['exit_code']}"
            elif run["exit_code"] == 1 and "fail" not in run["results"].values():
                # For example a leak check of EtcdMain after all tests passed.
                reason = "exit 1 without a failed test"
            else:
                continue
            reasons[package] = f"{backend}: {reason}"
            break
    # A package without tests is permitted. A comparison without a test on a backend is not.
    for backend in backends:
        ran = [runs[backend] for runs in summary["packages"].values() if backend in runs]
        if ran and not any(run["results"] for run in ran):
            run = summary.get("run")
            reasons[ALL_PACKAGES] = f"{backend}: no test ran" + (
                f", --run {run!r} matched no test" if run else "")
            break
    return reasons


def finish(summary, packages, backends, path):
    """Add the verdict to the summary and write it. Return True for a passed comparison."""
    summary["incomplete"] = incomplete(summary, packages, backends)
    summary["service_only"] = [{"package": package, "test": name, "message": message}
                               for package, name, message in service_only(summary)]
    summary["complete"] = not summary["incomplete"]
    summary["passed"] = summary["complete"] and not summary["service_only"]
    path.write_text(json.dumps(summary, indent=2) + "\n")
    return summary["passed"]


def healthy(ctl, endpoints):
    check = subprocess.run([ctl, "--endpoints", endpoints, "--command-timeout=5s", "endpoint",
                            "health"], capture_output=True, text=True, timeout=60)
    return check.returncode == 0


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git(kubernetes, *arguments):
    # Do not refresh the index of the checkout.
    result = subprocess.run(["git", "--no-optional-locks", *arguments], cwd=kubernetes,
                            capture_output=True, encoding="utf-8", errors="surrogateescape")
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(arguments)} failed in {kubernetes}: "
                         f"{result.stderr.strip()}")
    return result.stdout


def check_source(kubernetes, packages):
    """Stop if the Kubernetes checkout is not the expected commit with clean test inputs.

    A staged or unstaged change anywhere can change the tests. An untracked file in a selected
    package directory can add a test.
    """
    commit = git(kubernetes, "rev-parse", "HEAD").strip()
    if commit != KUBERNETES_COMMIT:
        raise SystemExit(f"Expected Kubernetes {KUBERNETES_TAG} at commit {KUBERNETES_COMMIT}, "
                         f"found {commit}")
    directories = tuple(f"test/integration/{package}/" for package in packages)
    dirty = []
    # With -z, git does not quote the paths, for example a path with non-ASCII characters.
    entries = iter(git(kubernetes, "status", "--porcelain=v1", "-z", "--untracked-files=all")
                   .split("\0"))
    for entry in entries:
        if not entry:
            continue
        status, path = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            # The next entry is the source path of a rename or a copy.
            path = f"{next(entries, '')} -> {path}"
        if status != "??":
            dirty.append(f"changed: {path}")
        elif path.startswith(directories):
            dirty.append(f"untracked: {path}")
    if dirty:
        raise SystemExit(f"The Kubernetes checkout {kubernetes} has changed test inputs. "
                         "Remove the changes and the untracked files:\n  " + "\n  ".join(dirty))


def describe(kubernetes, executables, backends):
    """Return the summary header with the tool versions."""
    etcd = executables["etcd"]
    return {
        "kubernetes": KUBERNETES_TAG,
        "kubernetes_commit": KUBERNETES_COMMIT,
        "go": subprocess.check_output(["go", "version"], text=True).strip(),
        "etcd": subprocess.check_output([etcd, "--version"], text=True).splitlines()[0],
        "service_sha256": sha256(executables["service"]) if "service" in backends else None,
        "deployment": "three members per backend on one host; tests use member 1",
        "packages": {},
    }


def new_run(work):
    """Create and return the next free `run-N` directory below `work`.

    Each run gets new member data directories, so that a repeated command does not reuse old data.
    The script never deletes a file. A sentinel file marks the directories that it created.
    """
    work.mkdir(parents=True, exist_ok=True)
    number = 1 + max((int(p.name[4:]) for p in work.glob("run-*") if p.name[4:].isdigit()),
                     default=0)
    while True:
        run = work / f"run-{number}"
        try:
            run.mkdir()
        except FileExistsError:
            number += 1
            continue
        (run / SENTINEL).write_text("Created by scripts/check-kubernetes-integration.py\n")
        (run / "bin").mkdir()
        return run


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kubernetes", type=Path, required=True,
                        help=f"Kubernetes checkout at {KUBERNETES_TAG}")
    parser.add_argument("--etcd", type=Path, required=True,
                        help="etcd v3.6.5 release binary; etcdctl must be in the same directory")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/slatedb-etcd")
    parser.add_argument("--work", type=Path, default=ROOT / "tmp/kubernetes-integration")
    parser.add_argument("--backends", default="etcd,service")
    parser.add_argument("--packages", default="all",
                        help="Comma-separated paths below test/integration, or main, extra, all")
    parser.add_argument("--run", default="", help="Go test name expression")
    parser.add_argument("--timeout", default="60m", help="Timeout of one package run")
    args = parser.parse_args()
    # Stop the members also on SIGTERM.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    backends, packages = args.backends.split(","), expand(args.packages)
    if not backends or not set(backends) <= {"etcd", "service"}:
        parser.error("--backends takes etcd, service, or both")
    if not packages:
        parser.error("--packages selects no package")
    kubernetes, work = args.kubernetes.resolve(), args.work.resolve()
    args.etcd = args.etcd.resolve()
    executables = {"etcd": args.etcd, "service": args.binary.resolve()}
    check_source(kubernetes, packages)
    summary = describe(kubernetes, executables, backends)
    summary["run"] = args.run
    work = new_run(work)
    print("Run directory:", work, flush=True)
    ctl = args.etcd.parent / "etcdctl"
    try:
        compare(summary, kubernetes, work, backends, packages, executables, ctl, args)
    finally:
        # Write the summary also after an error, so that it lists the packages without a result.
        passed = finish(summary, packages, backends, work / "summary.json")
    print(table(summary, backends))
    for package, reason in summary["incomplete"].items():
        print(f"Incomplete: {package}: {reason}")
    for row in summary["service_only"]:
        print(f"\nService-only failure: {row['package']} {row['test']}\n{row['message'][-1500:]}")
    print("Summary:", work / "summary.json")
    raise SystemExit(0 if passed else 1)


def compare(summary, kubernetes, work, backends, packages, executables, ctl, args):
    with ExitStack() as stack:
        urls, members = {}, {}
        for backend in backends:
            directory = work / backend
            directory.mkdir(parents=True)
            endpoints = start_cluster(stack, directory, executables[backend], backend, 3, ctl,
                                      1000, QUOTA)
            urls[backend], members[backend] = "http://" + endpoints.split(",")[0], endpoints
            print(backend, "members at", endpoints, flush=True)
        summary["urls"] = urls
        for package in packages:
            if not (kubernetes / "test/integration" / package).is_dir():
                summary["packages"][package] = {"error": "no such package"}
                print(f"{package}: no such package", flush=True)
                continue
            try:
                binary = build(kubernetes, package, work / "bin")
            except subprocess.CalledProcessError as error:
                summary["packages"][package] = {"error": f"build exit {error.returncode}"}
                continue
            runs = summary["packages"].setdefault(package, {})
            for backend in backends:
                log = work / backend / (package.replace("/", "_") + ".jsonl")
                code, converted, seconds = run_package(kubernetes, binary, package,
                                                       urls[backend], log, args)
                runs[backend] = dict(summarize(log, urls[backend]), exit_code=code,
                                     converter_exit=converted, seconds=round(seconds), log=str(log),
                                     healthy_after=healthy(ctl, members[backend]))
                top = runs[backend]["top"]
                print(f"{package} {backend}: exit {code}, {seconds:.0f} s, top {top}", flush=True)
                if not runs[backend]["external"]:
                    print(f"{package} {backend}: WARNING: tests did not use {urls[backend]}",
                          flush=True)
            (work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
