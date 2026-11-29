# Kubernetes results

Kubernetes is not a supported backend yet. This page records what we tested and the result.

## k3s on the Docker Compose demo

On 2026-11-29, the `kubernetes` Compose profile started k3s v1.34.1+k3s1 on a
three-member cluster at `5e41fe3`, on macOS arm64 with Colima.

- The node became Ready. CoreDNS, the local-path provisioner, and metrics-server started.
- A three-replica nginx Deployment rolled out, and its Service answered HTTP requests.
- k3s stored its objects under `/registry` in slatedb-etcd.

## Kubernetes storage tests

`tests/downstream/storage_test.go` runs every exported test function of the Kubernetes storage
test package (`k8s.io/apiserver` v0.34.1 `pkg/storage/testing`), against slatedb-etcd and
against etcd v3.6.5. Full CI runs them on each push to main, daily, and on pull requests with the
`ci:full` label. The local command is `python3 scripts/check-compat.py --suite downstream`.

| Store under test | Cases | slatedb-etcd | etcd |
| --- | --- | --- | --- |
| etcd3 store | 55 | 55 pass | 55 pass |
| Watch cache over the etcd3 store | 53 | 53 pass | 53 pass |

Three full runs gave the same result. Upstream skips eight `RunTestList` subtests for the watch
cache on both backends. The cacher `WatchFromZero` case is left out, because its compaction
helper changes unexported fields.

## Kubernetes integration tests

[integration.md](integration.md) runs 53 original integration packages of Kubernetes v1.34.1
against slatedb-etcd and etcd v3.6.5. kube-apiserver runs in each test process.

| Backend | Top-level pass | Fail | Skip |
| --- | --- | --- | --- |
| etcd v3.6.5 | 527 | 2 | 4 |
| slatedb-etcd | 523 | 6 | 4 |

Five top-level tests (6 leaf cases) failed only on slatedb-etcd. One KMS timing test failed only
on etcd, and passed on a second run. The tracing test failed on both. The net difference is 4.

The 5 slatedb-etcd failures have one cause. slatedb-etcd rejects a request of 1.5 MiB to 2 MiB
with a gRPC `OutOfRange` error. etcd returns `InvalidArgument` "etcdserver: request is too large",
and kube-apiserver then retries the write without `managedFields`.

## Open work

- Return etcd's error for a request above 1.5 MiB.
- Run the Kubernetes conformance tests on the k3s demo.
- Run kind and kubeadm with an external slatedb-etcd cluster.
