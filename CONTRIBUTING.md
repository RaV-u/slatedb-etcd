# Contributing

Open a GitHub issue for a proposed change or a reproducible bug.
Use [private reporting](SECURITY.md) for security details.
Keep changes focused and state which compatibility behavior they add or change.
Ask questions in [Discussions](https://github.com/slatedb/slatedb-etcd/discussions).

## Your first pull request

1. Pick an issue labelled `good first issue` or `help wanted`. Comment on it to take it.
   The [roadmap](ROADMAP.md) lists larger work.
2. Install the [prerequisites](docs/getting-started.md#prerequisites), fork the repository, and
   create a topic branch.
3. Make the change and add a test for it. Run these three checks:

   ```sh
   scripts/cargo.sh fmt --check
   scripts/cargo.sh clippy --locked --all-targets -- -D warnings
   scripts/cargo.sh test --locked --lib
   ```

   The integration tests need an object store. The fixture starts RustFS for one command:

   ```sh
   python3 scripts/rustfs_fixture.py -- \
     scripts/cargo.sh test --locked --test shared_state one_voter_serves_the_workload
   ```

4. Commit with `git commit --signoff`, push, and open a pull request with the template.

## Find the test for a change

- **MVCC, Lease, Watch, Auth, or codec logic in `src/`:** `#[cfg(test)]` modules in the same
  file. Run `scripts/cargo.sh test --locked --lib <name>`.
- **Raft, log, apply, or read scheduling in `src/node/`:** unit tests and the simulation in
  `src/node/dst.rs`. Run `python3 scripts/check-dst.py --seeds 1,2,42`.
- **Shared state, checkpoints, or S3 in `src/state/` and `src/object/`:** `tests/shared_state.rs`
  and `tests/recovery.rs`. Run them with the RustFS fixture command above.
- **etcd behavior that a client sees:** Go tests in `tests/compat/`.
  Run `python3 scripts/check-compat.py --run '^TestName$'`.
- **Kubernetes or CoreDNS behavior:** `tests/downstream/`.
  Run `python3 scripts/check-compat.py --suite downstream`.

Go process tests need a release build: `scripts/cargo.sh build --locked --release`.
[docs/modules.md](docs/modules.md) maps each module to its responsibility.

CI runs the full set of checks below on each pull request. You do not need to run all of them
before your first pull request. A maintainer helps when a check fails.

## Repository layout

| Path | Purpose |
| --- | --- |
| `src/grpc/` | etcd wire adapters, request identity, and streaming |
| `src/node/` | Raft ownership, log I/O, apply scheduling, and DST |
| `src/state/` | State-machine administration and native backup recovery |
| `src/mvcc.rs`, `src/lease.rs`, `src/watch.rs` | Data, lease, and event semantics |
| `proto/` | Adapted etcd protocol definitions |
| `tests/compat/` | Official-client, differential, imported, and process fault tests |
| `tests/compat/cmd/slatedb-snapshot/` | Native backup export with the official Go client |
| `tests/jepsen/` | Knossos and Elle history checks |
| `scripts/` | Build wrappers, test runners, and repository checks |
| `results/` | Selected validation and historical benchmark records |
| `docs/` | Setup, design, operations, and publication notes |

The [quick start](docs/getting-started.md) lists build prerequisites.
The [test guide](tests/README.md) documents extended and targeted checks.

## Full checks

Use a topic branch. Keep secrets, generated keys, databases, and raw traces out of commits.
Put local test outputs under `tmp/`; promote only reviewed summaries into `results/`.

```sh
scripts/cargo.sh fmt --check
scripts/cargo.sh clippy --locked --all-targets -- -D warnings
scripts/cargo.sh test --locked
python3 scripts/check-public.py
python3 scripts/test_history.py
python3 scripts/check-history.py --range origin/main..HEAD
python3 scripts/test_reporting.py
python3 scripts/check-secrets.py
```

The secret check requires Gitleaks 8.30.1. See [publication checks](docs/publication.md).
Run `gofmt` on changed Go files. Build the release binary before process tests.
Use a focused Go `-run` expression during development, then run the affected compatibility profile.
Add a regression test for a correctness fix. Keep the original model and error assertions intact.
Do not mark a failing behavior as supported by skipping its test.

Use concise English, active voice, and lines of at most 100 characters in prose and comments.
Keep sentences below 30 words. Follow `AGENTS.md` and the pull request template.
State the concrete behavior, validation results, and remaining limits.

Each commit needs a DCO sign-off trailer. Any author email is fine:

```sh
git commit --signoff
```

Your first pull request also needs the SlateDB Contributor License Agreement (CLA). The CLA
assistant bot comments on the pull request with a link. Sign once, and the `license/cla` check
passes for all SlateDB repositories. We cannot merge a pull request until this check passes.

Merge commits and commits that GitHub creates, such as web squash merges, need no sign-off.
A sign-off is not a cryptographic signature.
Do not add another person's sign-off without their authorization.
Do not claim full etcd or Jepsen coverage from the imported common suite.

## Import upstream tests

```sh
python3 scripts/fetch-test-references.py
python3 scripts/import-etcd-tests.py
```

The importer requires the pinned etcd revision and preserves upstream license notices.
It applies the Maintenance adapter patch and replaces static JWT fixture paths with temporary keys.
A second import must produce no further diff.
Review the [inventory and integration map](tests/upstream/README.md) after changing an adapter.
Record source revisions for new copied code. Preserve its notices and license text.

## Reports

The report writers replace workstation roots with `<repo>`, `<home>`, and `<tmp>` labels.
They retain commands, binary and trace hashes, outcomes, seeds, and measurements.
Raw local logs can contain payloads and paths. Review them before attaching an issue or PR.
Never remove failed operations from a correctness history to obtain a passing result.

The CI checks all required test stages and prints JSON reports in its logs.
Artifact upload is optional because GitHub storage can be unavailable.
The repository uses Apache License 2.0; see [LICENSE](LICENSE) and [NOTICE](NOTICE).
