"""Locate the pinned etcd checkout and build its tools."""

from collections import Counter
from contextlib import ExitStack
import json
from pathlib import Path
import re
import socket
import subprocess
import time

from rustfs_fixture import shared_args, shared_store, unique_prefix

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "tests/upstream/etcd-inventory.json"


def require_clean_tests(source):
    """Reject staged, unstaged, and untracked Go test files in the checkout.

    The pin names a commit, not the working tree. A changed test file would change the tests
    that run, and the discovered list, while HEAD still matches the pin.
    """
    changed = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all",
                                       "--", "*_test.go"], cwd=source, text=True)
    if changed:
        raise ValueError(f"{source} has changed test files; restore the pinned checkout:\n"
                         + changed)


def checked_source(path):
    source = path.resolve()
    revision = json.loads(INVENTORY.read_text())["revision"]
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    if head != revision:
        raise ValueError(f"Expected etcd {revision}, found {head}")
    require_clean_tests(source)
    return source


def upstream_tests(source, imported=None):
    """Return the top-level Go test, fuzz, benchmark, and example functions of the checkout.

    `imported` holds the source paths of the imported files; the inventory supplies them by
    default. The inventory stores only the counts. Each reader takes the list from the checkout.
    """
    if imported is None:
        imported = {item["source"] for item in json.loads(INVENTORY.read_text())["imports"]}
    require_clean_tests(source)
    files = subprocess.check_output(["git", "ls-files", "*_test.go"], cwd=source,
                                    text=True).splitlines()
    tests = []
    for rel in sorted(files):
        text = (source / rel).read_text()
        family = "/".join(Path(rel).parts[:2])
        for match in re.finditer(r"^func ((?:Test|Fuzz|Benchmark|Example)\w*)\s*\(", text, re.M):
            if rel in imported:
                disposition = "imported-common-suite"
            elif rel.startswith("tests/robustness/model/"):
                disposition = "upstream-model-dependency"
            elif rel.startswith(("tests/e2e/", "tests/integration/")):
                disposition = "requires-etcd-server-or-process-adapter"
            else:
                disposition = "upstream-internal-test"
            tests.append({"file": rel, "line": text.count("\n", 0, match.start()) + 1,
                          "name": match[1], "family": family, "disposition": disposition})
    return tests


def test_counts(tests):
    """Count the functions by family and by disposition, as the inventory stores them."""
    return {"functions": len(tests),
            "families": dict(sorted(Counter(t["family"] for t in tests).items())),
            "dispositions": dict(sorted(Counter(t["disposition"] for t in tests).items()))}


def build_tool(source, output, name):
    packages = {"etcd": ("server", "."), "etcdctl": ("etcdctl", "."),
                "etcdutl": ("etcdutl", "."), "benchmark": (".", "./tools/benchmark")}
    module, package = packages[name]
    output.mkdir(parents=True, exist_ok=True)
    path = output.resolve() / name
    subprocess.run(["go", "build", "-mod=readonly", "-o", path, package],
                   cwd=source / module, check=True)
    return path


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def start_cluster(stack, directory, executable, target, members, ctl, snapshot, quota, extra=()):
    with ExitStack() as reservations:
        ports = []
        for _ in range(2 * members):
            sock = reservations.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports.append(f"127.0.0.1:{sock.getsockname()[1]}")
    clients, peers = ports[:members], ports[members:]
    cluster = ",".join(f"m{i}=http://{addr}" for i, addr in enumerate(peers))
    store = []
    if target != "etcd":
        # Service members run in shared state mode on RustFS. An outer `shared_store` supplies one
        # server for all clusters of a run.
        stack.enter_context(shared_store())
        store = shared_args(unique_prefix("upstream"))
    processes = []
    for i, (client, peer) in enumerate(zip(clients, peers)):
        data = directory / f"data-{i}"
        if target == "etcd":
            argv = ["--name", f"m{i}", "--data-dir", data, "--listen-client-urls", "http://"+client,
                    "--advertise-client-urls", "http://"+client, "--listen-peer-urls", "http://"+peer,
                    "--initial-advertise-peer-urls", "http://"+peer, "--initial-cluster", cluster,
                    "--snapshot-count", str(snapshot), "--log-level", "error"]
        else:
            argv = ["--id", str(i+1), "--dir", data, "--listen", client, "--peer-listen", peer,
                    "--snapshot-every", str(snapshot)]
            for j in range(members):
                argv.extend(["--peer", f"{j+1}={peers[j]}", "--client-peer", f"{j+1}={clients[j]}"])
        argv.extend(["--quota-backend-bytes", str(quota), *store, *extra])
        log = stack.enter_context((directory / f"member-{i}.log").open("w"))
        process = subprocess.Popen([executable, *argv], stdout=log, stderr=log)
        stack.callback(stop, process)
        processes.append(process)
    endpoints = ",".join(clients)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and all(p.poll() is None for p in processes):
        check = subprocess.run([ctl, "--endpoints", endpoints, "--command-timeout=1s", "endpoint",
                                "health"], capture_output=True, timeout=10)
        if check.returncode == 0:
            return endpoints
        time.sleep(0.1)
    raise RuntimeError("Cluster did not become healthy")
