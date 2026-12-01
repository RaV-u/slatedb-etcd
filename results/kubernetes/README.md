# Kubernetes results

Kubernetes is not a supported backend yet. This page records what we tested and the result.

## k3s on the Docker Compose demo

On 2026-11-29, the `kubernetes` Compose profile started k3s v1.34.1+k3s1 on a
three-member cluster at `5e41fe3`, on macOS arm64 with Colima.

- The node became Ready. CoreDNS, the local-path provisioner, and metrics-server started.
- A three-replica nginx Deployment rolled out, and its Service answered HTTP requests.
- k3s stored its objects under `/registry` in slatedb-etcd.

## Kubernetes storage tests

`tests/downstream/storage_test.go` runs original tests of the Kubernetes etcd3 storage layer
(`k8s.io/apiserver` v0.34.1) against slatedb-etcd and against etcd v3.6.5.
CI runs them on each pull request with `python3 scripts/check-compat.py --suite downstream`.

## Open work

- Run the Kubernetes conformance tests on the k3s demo.
- Run more of the Kubernetes storage and integration tests.
- Run kind and kubeadm with an external slatedb-etcd cluster.
