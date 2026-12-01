# Kubernetes integration tests

This report runs 53 original Kubernetes integration packages against etcd and against the
service. Each test starts kube-apiserver in the test process. `KUBE_INTEGRATION_ETCD_URL` names the
backend. [scripts/check-kubernetes-integration.py](../../scripts/check-kubernetes-integration.py)
starts both backends and runs the packages.

## Result

A [rerun after #225](#rerun-after-225) ran seven tests at commit beaa1ab on both backends: the 5
service-only failures of the main run, plus the KMS and tracing tests. All 5 passed on both. The
rest of this report describes the main run at commit 5e41fe3.

Seven top-level tests failed on etcd or on the service:

- 5 top-level tests (6 leaf cases) failed only on the service. They have one cause. The service
  rejects a request of 1.5 MiB to 2 MiB with a different gRPC error from etcd.
- 1 test failed only on etcd. It is a KMS timing case, and it passed on a second run.
- 1 test failed on both backends. It is the tracing test.

Thus the service has 6 top-level failures and etcd has 2. The net difference is 4.
All other results are the same on both backends.

| Backend | Top-level pass | Fail | Skip | Leaf pass | Fail | Skip |
| --- | --- | --- | --- | --- | --- | --- |
| etcd v3.6.5 | 527 | 2 | 4 | 6,572 | 7 | 28 |
| Service | 523 | 6 | 4 | 6,567 | 12 | 28 |

The 53 packages ran in two commands with new clusters each time. The main run had 42 packages:
424/2/3 top-level tests on etcd and 420/6/3 on the service. The [second run](#second-run) had
11 packages, with 103/0/1 on both backends.

## Environment

- Service commit 5e41fe3, release build. Binary SHA-256
  `5b7acb95663edb723bd4d37b7f1a1beb553ea66050d6a95717e3efeadeecb899`.
- Kubernetes v1.34.1, commit `93248f9ae092f571eb870b7664c534bfc7d00f03`. This matches the
  `k8s.io` v0.34.1 libraries in `tests/downstream/go.mod`.
- etcd v3.6.5 release binary, `etcd-v3.6.5-linux-amd64.tar.gz`, checked against `SHA256SUMS`.
- Go 1.25.4, linux/amd64. RustFS 1.0.6 from `scripts/rustfs_fixture.py`.
- One shared x86-64 Linux host, 8 CPUs, 30 GiB. Other users had processes on the host.
- Run date: November 29, 2026. The main run took 2 h 40 min.

Each backend has three members on loopback, with a quota of 8 GiB and a snapshot interval of 1,000.
The tests use member 1 only, because `KUBE_INTEGRATION_ETCD_URL` takes one URL.
On the service, member 1 was a follower. Both clusters ran for the full run.
The script builds each package once. It then runs the package on etcd and next on the service.
Thus both backends see the same build and nearly the same host load.
It runs the test binary through `go tool test2json` with `-test.timeout=60m`.
This is equal to `go test -json -timeout 60m`.

The script checks that each package used the external backend. If `EtcdMain` cannot reach the
URL, it starts its own etcd from `PATH`. The log line `etcd already running at` was present in all
runs. All members were healthy after each package.

## Packages

Counts are top-level tests: pass/fail/skip.

| Package | etcd | Service |
| --- | --- | --- |
| etcd | 5/0/0 | 5/0/0 |
| apiserver | 48/0/0 | 48/0/0 |
| apimachinery | 6/0/0 | 6/0/0 |
| apimachinery/apply | 1/0/0 | 1/0/0 |
| controlplane | 29/0/1 | **28/1/1** |
| controlplane/transformation | 18/1/0 | 19/0/0 |
| storageversion | 2/0/0 | 2/0/0 |
| storageversionmigrator | 3/0/0 | 3/0/0 |
| garbagecollector | 15/0/0 | 15/0/0 |
| namespace | 2/0/0 | 2/0/0 |
| quota | 3/0/0 | 3/0/0 |
| apiserver/apply | 55/0/0 | **51/4/0** |
| apiserver/discovery | 6/0/0 | 6/0/0 |
| apiserver/openapi | 8/0/1 | 8/0/1 |
| apiserver/flowcontrol | 4/0/0 | 4/0/0 |
| apiserver/cel | 34/0/0 | 34/0/0 |
| apiserver/admissionwebhook | 18/0/0 | 18/0/0 |
| apiserver/coordinatedleaderelection | 1/0/0 | 1/0/0 |
| apiserver/anonymous | 1/0/0 | 1/0/0 |
| apiserver/podlogs | 2/0/0 | 2/0/0 |
| apiserver/portforward | 1/0/0 | 1/0/0 |
| apiserver/peerproxy | 2/0/0 | 2/0/0 |
| apiserver/certreload | 5/0/0 | 5/0/0 |
| apiserver/oidc | 7/0/0 | 7/0/0 |
| apiserver/tracing | 3/1/0 | 3/1/0 |
| controlplane/audit | 1/0/0 | 1/0/0 |
| configmap | 1/0/0 | 1/0/0 |
| secrets | 1/0/0 | 1/0/0 |
| serviceaccount | 7/0/0 | 7/0/0 |
| deployment | 15/0/0 | 15/0/0 |
| replicaset | 14/0/0 | 14/0/0 |
| daemonset | 12/0/0 | 12/0/0 |
| statefulset | 9/0/0 | 9/0/0 |
| job | 32/0/0 | 32/0/0 |
| pods | 11/0/0 | 11/0/0 |
| endpointslice | 4/0/0 | 4/0/0 |
| defaulttolerationseconds | 1/0/0 | 1/0/0 |
| events | 2/0/0 | 2/0/0 |
| dryrun | 1/0/0 | 1/0/0 |
| objectmeta | 0/0/0 | 0/0/0 |
| client | 26/0/1 | 26/0/1 |
| scheduler | 8/0/0 | 8/0/0 |

`objectmeta` has no test functions at v1.34.1. `scheduler` is the top-level package only.
The scheduler subpackages did not run.

## Service-only failures

#225 fixed these failures. This section and its cause describe commit 5e41fe3.

Each test failed with a Tonic decode error. The two `controlplane` cases got:

```text
got: rpc error: code = OutOfRange desc = Error, decoded message length too large: found 1764857
bytes, the limit is: 1572864 bytes;want: etcdserver: request is too large
```

The four `apiserver/apply` cases got this error from Create, Update, or Patch:

```text
unable to create large test configMap: rpc error: code = OutOfRange desc = Error, decoded message
length too large: found 1648017 bytes, the limit is: 1572864 bytes
```

| Package | Test | Request bytes |
| --- | --- | --- |
| controlplane | `TestObjectSizeResponses/1_MB_labels` | 1,764,857 |
| controlplane | `TestObjectSizeResponses/1_MB_finalizers` | 1,801,777 |
| apiserver/apply | `TestCreateVeryLargeObject` | 1,648,017 |
| apiserver/apply | `TestUpdateVeryLargeObject` | 1,648,127 |
| apiserver/apply | `TestPatchVeryLargeObject` | 1,648,123 |
| apiserver/apply | `TestPatchVeryLargeObjectCBORApply` | 1,648,123 |

The apply tests then report `expected to fail to update object using Apply patch, but
succeeded`. This is a consequence: the create failed, so the Apply creates a small object.
A second run of these tests gave the same failures. etcd passed them again.

### Cause

etcd has two request limits. Its gRPC server accepts a message up to `--max-request-bytes` plus
512 KiB, 2 MiB by default. Then the Raft proposal path rejects a request above
`--max-request-bytes`, 1.5 MiB by default. That rejection is `InvalidArgument` with
`etcdserver: request is too large`.

The service sets the Tonic decode limit of the KV service to 1.5 MiB (`src/grpc.rs`,
`max_decoding_message_size(1536 * 1024)`). A request from 1.5 MiB to 2 MiB thus fails in Tonic,
before the service code runs. The status is `OutOfRange` with a Tonic message.
The size check in `execute` has the etcd message, but returns `ResourceExhausted`.

kube-apiserver depends on the exact etcd error. `isTooLargeError` in
`k8s.io/apiserver/pkg/endpoints/handlers/rest.go` accepts two forms:

- `InvalidArgument` with `etcdserver: request is too large`, and
- client-side `ResourceExhausted` with `trying to send message larger than max`.

For a recognized error, Create, Update, and Patch remove `managedFields` and write again.
The apply test request is 1.65 MB with `managedFields`. The stored object without them is 0.82 MB.
On etcd the second write succeeds. On the service, kube-apiserver does not recognize the first
error, so the request fails with HTTP 500. `TestObjectSizeResponses` checks the error text.

A direct client probe on the same clusters gave this result:

| Put or Txn value | etcd | Service |
| --- | --- | --- |
| 1,560,000 bytes | OK | OK |
| 1,600,000 to 2,000,000 bytes | `InvalidArgument`, "request is too large" | `OutOfRange` |
| 2,100,000 bytes | Client `ResourceExhausted` | Client `ResourceExhausted` |

The two backends accept the same sizes. Only the error status differs.

## Failures on both backends or on etcd only

- `apiserver/tracing` `TestAPIServerTracing`: `Timed out waiting for trace` on both backends.
  The test does not depend on the backend.
- `controlplane/transformation` `TestKMSv2ProviderKeyIDStaleness/regular_gcm` failed once on etcd.
  The message was `encryptedDEKSource ... expired`, a timing failure. It passed on a second run.

## Tests that do not use the external backend

`apiserver` `TestWatchCacheUpdatedByEtcd` and `apimachinery` `TestReflectorWatchListFallback`
call `RunCustomEtcd`. They start a private etcd from `PATH` on a Unix socket. The script puts the
etcd v3.6.5 binary on `PATH` for both backends. These two tests therefore did not test the service.

## Second run

Eleven more packages ran against new clusters, with the same binary. Both backends had 103 passes
and one skip at the top level, and 2,049 leaf passes and 23 leaf skips.

| Package | etcd | Service |
| --- | --- | --- |
| auth | 36/0/0 | 36/0/0 |
| cronjob | 1/0/0 | 1/0/0 |
| disruption | 5/0/0 | 5/0/0 |
| evictions | 6/0/0 | 6/0/0 |
| podgc | 3/0/0 | 3/0/0 |
| scale | 1/0/0 | 1/0/0 |
| servicecidr | 11/0/1 | 11/0/1 |
| replicationcontroller | 11/0/0 | 11/0/0 |
| ttlcontroller | 1/0/0 | 1/0/0 |
| service | 23/0/0 | 23/0/0 |
| endpoints | 5/0/0 | 5/0/0 |

## Rerun after #225

On December 1, 2026, the script ran the 5 service-only tests on service commit beaa1ab, with new
clusters. It used the same Kubernetes checkout, etcd binary, Go version, and host as the main run.
Release build, binary SHA-256 `ca09fabb177d4d03f95b03fb96a18fa36a13aa8a7e6e22688c82952b8a2fdf36`.

| Package | Test | etcd | Service |
| --- | --- | --- | --- |
| controlplane | `TestObjectSizeResponses` (7 leaf cases) | pass | pass |
| apiserver/apply | `TestCreateVeryLargeObject` | pass | pass |
| apiserver/apply | `TestUpdateVeryLargeObject` | pass | pass |
| apiserver/apply | `TestPatchVeryLargeObject` | pass | pass |
| apiserver/apply | `TestPatchVeryLargeObjectCBORApply` | pass | pass |
| controlplane/transformation | `TestKMSv2ProviderKeyIDStaleness` (2 leaf cases) | pass | pass |
| apiserver/tracing | `TestAPIServerTracing` (6 leaf cases) | fail | fail |

Both backends returned `etcdserver: request is too large` for the large requests. The KMS and
tracing tests ran again for reference. The tracing test failed on both backends with
`Timed out waiting for trace`, as in the main run.

```sh
tests='TestObjectSizeResponses|TestCreateVeryLargeObject|TestUpdateVeryLargeObject'
tests+='|TestPatchVeryLargeObject|TestPatchVeryLargeObjectCBORApply'
tests+='|TestKMSv2ProviderKeyIDStaleness|TestAPIServerTracing'
python3 scripts/rustfs_fixture.py -- python3 scripts/check-kubernetes-integration.py \
  --kubernetes "$K8S" --etcd "$ETCD" --work "$WORK" \
  --packages controlplane,apiserver/apply,controlplane/transformation,apiserver/tracing \
  --run "^($tests)$"
```

## Reproduce

This command runs all 53 packages. `--packages all` is the default.

```sh
git clone --depth 1 --branch v1.34.1 https://github.com/kubernetes/kubernetes.git ../kubernetes
python3 scripts/rustfs_fixture.py -- python3 scripts/check-kubernetes-integration.py \
    --kubernetes ../kubernetes --etcd ../etcd-v3.6.5-linux-amd64/etcd --packages all
```

This report used two commands, each with its own `--work` directory. The first selected
`--packages main` (42 packages). The second selected `--packages extra` (11 packages).
A rerun of the failed tests added `--run` and selected three packages.

Before it starts a cluster, the script checks that the checkout is at commit `93248f9`. The
checkout must have no staged or unstaged change. A selected package directory must have no
untracked file.

Each run creates a new `run-N` directory below `--work`, with new member data. The script deletes
no files. The exit status is 1 for an incomplete comparison or a service-only failure.
A comparison is incomplete if a package is missing, does not build, or has no usable result.
A test that started without a final result, an abnormal exit, or a test2json error leaves no
usable result. A comparison in which no test ran on a backend is also incomplete, for example if
`--run` matches no test. One package without tests, such as `objectmeta`, is permitted.
`summary.json` lists these packages under `incomplete`.

Raw `test2json` logs and `summary.json` go to `tmp/kubernetes-integration/run-N/`.
One package log can exceed 600 MB. The raw logs of this report are not in the repository.

Passing these tests does not make the service a supported Kubernetes backend.
