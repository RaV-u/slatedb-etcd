#!/usr/bin/env python3
"""Run selected Kubernetes integration packages against etcd and against the service.

The Kubernetes tests start kube-apiserver in the test process. `KUBE_INTEGRATION_ETCD_URL`
names the external etcd. The script starts two three-member clusters: etcd from the `--etcd`
release binary, and the service on one RustFS server. It builds each test package once, then runs
it on each backend in turn, so that both backends see the same host load.

Raw `test2json` logs and `summary.json` go to `--work`. The script prints a Markdown table and the
tests that fail only on the service. Run it on a host with Go, from any directory:

    python3 scripts/rustfs_fixture.py -- python3 scripts/check-kubernetes-integration.py \
        --kubernetes ~/src/kubernetes --etcd ~/etcd-v3.6.5-linux-amd64/etcd --work tmp/k8s-it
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
QUOTA = 8 * 1024 * 1024 * 1024  # The quota that the Kubernetes test etcd uses.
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


def go_env():
    # Use the Go toolchain on PATH and the vendor tree of the Kubernetes checkout.
    return dict(os.environ, GOTOOLCHAIN="local", GOFLAGS="-mod=vendor")


def build(kubernetes, package, output):
    target = output / (package.replace("/", "_") + ".test")
    subprocess.run(["go", "test", "-c", "-o", target, "./test/integration/" + package],
                   cwd=kubernetes, env=go_env(), check=True)
    return target


def run_package(kubernetes, binary, package, url, log, args):
    """Run one test binary through test2json. Return the exit code and the run time."""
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
        converter.wait()
    return code, time.monotonic() - started


def failure_message(lines):
    """Keep the assertion lines of a failed test, or the end of its output without them."""
    assertions = [line.strip() for line in lines if re.match(r"\s+\w+_test\.go:\d+: ", line)]
    return "\n".join(assertions[-20:])[-4000:] if assertions else "".join(lines)[-4000:]


def summarize(log, url):
    """Count the final result of each test and keep the output of each failed test."""
    results, output, package_output = {}, {}, []
    for line in log.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        name, action = event.get("Test"), event.get("Action")
        if action == "output":
            (output.setdefault(name, []) if name else package_output).append(event["Output"])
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


def healthy(ctl, endpoints):
    check = subprocess.run([ctl, "--endpoints", endpoints, "--command-timeout=5s", "endpoint",
                            "health"], capture_output=True, text=True, timeout=60)
    return check.returncode == 0


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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
    parser.add_argument("--packages", default=",".join(PACKAGES),
                        help="Comma-separated paths below test/integration")
    parser.add_argument("--run", default="", help="Go test name expression")
    parser.add_argument("--timeout", default="60m", help="Timeout of one package run")
    args = parser.parse_args()
    # Stop the members also on SIGTERM.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    kubernetes, work = args.kubernetes.resolve(), args.work.resolve()
    args.etcd = args.etcd.resolve()
    tag = subprocess.run(["git", "describe", "--tags", "--exact-match"], cwd=kubernetes,
                         capture_output=True, text=True).stdout.strip()
    if tag != KUBERNETES_TAG:
        raise SystemExit(f"Expected Kubernetes {KUBERNETES_TAG}, found {tag or 'no tag'}")
    backends = args.backends.split(",")
    packages = [p for p in args.packages.split(",") if p]
    executables = {"etcd": args.etcd, "service": args.binary.resolve()}
    summary = {
        "kubernetes": tag,
        "kubernetes_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=kubernetes,
                                                     text=True).strip(),
        "go": subprocess.check_output(["go", "version"], text=True).strip(),
        "etcd": subprocess.check_output([args.etcd, "--version"], text=True).splitlines()[0],
        "service_sha256": sha256(executables["service"]) if "service" in backends else None,
        "deployment": "three members per backend on one host; tests use member 1",
        "packages": {},
    }
    (work / "bin").mkdir(parents=True, exist_ok=True)
    ctl = args.etcd.parent / "etcdctl"
    with ExitStack() as stack:
        urls, members = {}, {}
        for backend in backends:
            directory = work / backend
            directory.mkdir(parents=True, exist_ok=True)
            endpoints = start_cluster(stack, directory, executables[backend], backend, 3, ctl,
                                      1000, QUOTA)
            urls[backend], members[backend] = "http://" + endpoints.split(",")[0], endpoints
            print(backend, "members at", endpoints, flush=True)
        summary["urls"] = urls
        for package in packages:
            try:
                binary = build(kubernetes, package, work / "bin")
            except subprocess.CalledProcessError as error:
                summary["packages"][package] = {"build_error": error.returncode}
                continue
            runs = summary["packages"].setdefault(package, {})
            for backend in backends:
                log = work / backend / (package.replace("/", "_") + ".jsonl")
                code, seconds = run_package(kubernetes, binary, package, urls[backend], log, args)
                runs[backend] = dict(summarize(log, urls[backend]), exit_code=code,
                                     seconds=round(seconds), log=str(log),
                                     healthy_after=healthy(ctl, members[backend]))
                top = runs[backend]["top"]
                print(f"{package} {backend}: exit {code}, {seconds:.0f} s, top {top}", flush=True)
                if not runs[backend]["external"]:
                    print(f"{package} {backend}: WARNING: tests did not use {urls[backend]}",
                          flush=True)
            (work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(table(summary, backends))
    for package, name, message in service_only(summary):
        print(f"\nService-only failure: {package} {name}\n{message[-1500:]}")


if __name__ == "__main__":
    main()
