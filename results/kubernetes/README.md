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

## Open work

- Run the Kubernetes conformance tests on the k3s demo.
- Run the Kubernetes integration tests.
- Run kind and kubeadm with an external slatedb-etcd cluster.
