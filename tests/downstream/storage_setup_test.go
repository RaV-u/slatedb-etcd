/*
Copyright 2015 The Kubernetes Authors.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

// This file adapts the test setup of k8s.io/apiserver v0.34.1 in these files:
// pkg/storage/etcd3/store_test.go, pkg/storage/etcd3/watcher_test.go,
// pkg/storage/cacher/cacher_test.go, and pkg/storage/cacher/cacher_testing_utils_test.go.
// The upstream helpers use unexported fields. These copies use only the exported API.

package downstream

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	clientv3 "go.etcd.io/etcd/client/v3"
	"go.etcd.io/etcd/client/v3/kubernetes"
	"k8s.io/apimachinery/pkg/api/apitesting"
	apiequality "k8s.io/apimachinery/pkg/api/equality"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/fields"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/runtime/serializer"
	utilruntime "k8s.io/apimachinery/pkg/util/runtime"
	"k8s.io/apimachinery/pkg/util/wait"
	"k8s.io/apiserver/pkg/apis/example"
	examplev1 "k8s.io/apiserver/pkg/apis/example/v1"
	"k8s.io/apiserver/pkg/features"
	"k8s.io/apiserver/pkg/storage"
	"k8s.io/apiserver/pkg/storage/cacher"
	"k8s.io/apiserver/pkg/storage/etcd3"
	storagetesting "k8s.io/apiserver/pkg/storage/testing"
	"k8s.io/apiserver/pkg/storage/value"
	"k8s.io/apiserver/pkg/storage/value/encrypt/identity"
	utilfeature "k8s.io/apiserver/pkg/util/feature"
	"k8s.io/client-go/tools/cache"
	"k8s.io/utils/clock"
)

var (
	scheme = runtime.NewScheme()
	codecs = serializer.NewCodecFactory(scheme)
)

const (
	defaultTestPrefix = "test!"
	// maxLimit copies the unexported page size limit of pkg/storage/etcd3/store.go.
	maxLimit = 10000
)

func init() {
	metav1.AddToGroupVersion(scheme, metav1.SchemeGroupVersion)
	utilruntime.Must(example.AddToScheme(scheme))
	utilruntime.Must(examplev1.AddToScheme(scheme))
}

func newPod() runtime.Object     { return &example.Pod{} }
func newPodList() runtime.Object { return &example.PodList{} }

// env holds one test case's backend client and the recorded client that the store uses.
type env struct {
	ctx    context.Context
	api    *clientv3.Client
	client *kubernetes.Client
}

// newEnv deletes all keys that an earlier case wrote, because each upstream case starts a new etcd.
// This includes compact_rev_key: the compaction helpers expect version 0 of this key.
func newEnv(t *testing.T, api *clientv3.Client) *env {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	t.Cleanup(cancel)
	_, err := api.Delete(ctx, "\x00", clientv3.WithFromKey())
	require.NoError(t, err)
	client, err := kubernetes.New(clientv3.Config{Endpoints: api.Endpoints(), DialTimeout: 5 * time.Second})
	require.NoError(t, err)
	t.Cleanup(func() { client.Close() })
	// The same recorders as pkg/storage/etcd3/testserver.RunEtcd.
	client.KV = storagetesting.NewKVRecorder(client.KV)
	client.Kubernetes = storagetesting.NewKubernetesRecorder(client.Kubernetes)
	return &env{ctx: ctx, api: api, client: client}
}

func (e *env) recorder() *storagetesting.KubernetesRecorder {
	return e.client.Kubernetes.(*storagetesting.KubernetesRecorder)
}

func newEtcd3Store(t *testing.T, client *kubernetes.Client, prefix string,
	transformer value.Transformer, leases etcd3.LeaseManagerConfig) storage.Interface {
	codec := apitesting.TestCodec(codecs, examplev1.SchemeGroupVersion)
	versioner := storage.APIObjectVersioner{}
	compactor := etcd3.NewCompactor(client.Client, 0, clock.RealClock{}, nil)
	t.Cleanup(compactor.Stop)
	store := etcd3.New(client, compactor, codec, newPod, newPodList, prefix, "/pods",
		schema.GroupResource{Resource: "pods"}, transformer, leases,
		etcd3.NewDefaultDecoder(codec, versioner), versioner)
	t.Cleanup(store.Close)
	return store
}

// swappable lets a test replace the transformer that the store and its watcher share.
// The upstream helpers set the unexported transformer fields instead.
type swappable struct {
	lock        sync.RWMutex
	transformer value.Transformer
}

func (s *swappable) get() value.Transformer {
	s.lock.RLock()
	defer s.lock.RUnlock()
	return s.transformer
}

func (s *swappable) set(transformer value.Transformer) {
	s.lock.Lock()
	defer s.lock.Unlock()
	s.transformer = transformer
}

func (s *swappable) TransformFromStorage(ctx context.Context, data []byte,
	dataCtx value.Context) ([]byte, bool, error) {
	return s.get().TransformFromStorage(ctx, data, dataCtx)
}

func (s *swappable) TransformToStorage(ctx context.Context, data []byte,
	dataCtx value.Context) ([]byte, error) {
	return s.get().TransformToStorage(ctx, data, dataCtx)
}

// etcd3Store implements InterfaceWithPrefixTransformer and InterfaceWithCorruptTransformer.
type etcd3Store struct {
	storage.Interface
	prefix *storagetesting.PrefixTransformer
	swap   *swappable
}

// etcd3 returns the store of upstream testSetup in pkg/storage/etcd3/store_test.go.
func (e *env) etcd3(t *testing.T) *etcd3Store {
	prefix := storagetesting.NewPrefixTransformer([]byte(defaultTestPrefix), false)
	swap := &swappable{transformer: prefix}
	leases := etcd3.NewDefaultLeaseManagerConfig()
	leases.ReuseDurationSeconds = 1
	return &etcd3Store{Interface: newEtcd3Store(t, e.client, "", swap, leases), prefix: prefix, swap: swap}
}

func (s *etcd3Store) UpdatePrefixTransformer(modifier storagetesting.PrefixTransformerModifier) func() {
	transformer := *s.prefix
	s.swap.set(modifier(&transformer))
	return func() { s.swap.set(s.prefix) }
}

type corruptedTransformer struct {
	value.Transformer
}

func (corruptedTransformer) TransformFromStorage(context.Context, []byte, value.Context) ([]byte, bool, error) {
	return nil, true, errors.New("bits flipped")
}

// CorruptTransformer wraps the error in the unexported corrupt object error, as upstream does.
func (s *etcd3Store) CorruptTransformer() func() {
	s.swap.set(etcd3.WithCorruptObjErrorHandlingTransformer(corruptedTransformer{s.prefix}))
	return func() { s.swap.set(s.prefix) }
}

func checkStorageInvariants(etcdClient *clientv3.Client, codec runtime.Codec) storagetesting.KeyValidation {
	return func(ctx context.Context, t *testing.T, key string) {
		getResp, err := etcdClient.KV.Get(ctx, key)
		if err != nil {
			t.Fatalf("etcdClient.KV.Get failed: %v", err)
		}
		if len(getResp.Kvs) == 0 {
			t.Fatalf("expecting non empty result on key: %s", key)
		}
		decoded, err := runtime.Decode(codec, getResp.Kvs[0].Value[len(defaultTestPrefix):])
		if err != nil {
			t.Fatalf("expecting successful decode of object from %v\n%v", err, string(getResp.Kvs[0].Value))
		}
		obj := decoded.(*example.Pod)
		if obj.ResourceVersion != "" {
			t.Errorf("stored object should have empty resource version")
		}
		if obj.SelfLink != "" {
			t.Errorf("stored output should have empty selfLink")
		}
	}
}

func checkStorageCallsInvariants(transformer *storagetesting.PrefixTransformer,
	recorder *storagetesting.KVRecorder) storagetesting.CallsValidation {
	return func(t *testing.T, pageSize, estimatedProcessedObjects uint64) {
		if reads := transformer.GetReadsAndReset(); reads != estimatedProcessedObjects {
			t.Errorf("unexpected reads: %d, expected: %d", reads, estimatedProcessedObjects)
		}
		estimatedGetCalls := uint64(1)
		if pageSize != 0 {
			// The store doubles the page size after each page that is not full.
			currLimit := pageSize
			for sum := uint64(1); sum < estimatedProcessedObjects; {
				currLimit *= 2
				if currLimit > maxLimit {
					currLimit = maxLimit
				}
				sum += currLimit
				estimatedGetCalls++
			}
		}
		if reads := recorder.GetReadsAndReset(); reads != estimatedGetCalls {
			t.Fatalf("unexpected reads: %d, want: %d", reads, estimatedGetCalls)
		}
	}
}

func compactStorage(s storage.Interface, client *clientv3.Client) storagetesting.Compaction {
	return func(ctx context.Context, t *testing.T, resourceVersion string) {
		rv := compact(ctx, t, client, resourceVersion)
		// Wait for compaction to be observed.
		if utilfeature.DefaultFeatureGate.Enabled(features.ListFromCacheSnapshot) {
			waitFor(ctx, t, func() bool { return s.CompactRevision() == rv })
		}
	}
}

func compact(ctx context.Context, t *testing.T, client *clientv3.Client, resourceVersion string) int64 {
	rv, err := storage.APIObjectVersioner{}.ParseResourceVersion(resourceVersion)
	if err != nil {
		t.Fatal(err)
	}
	var currentVersion int64
	currentVersion, _, _, err = etcd3.Compact(ctx, client, currentVersion, int64(rv))
	if err != nil {
		_, _, _, err = etcd3.Compact(ctx, client, currentVersion, int64(rv))
	}
	if err != nil {
		t.Fatal(err)
	}
	return int64(rv)
}

func waitFor(ctx context.Context, t *testing.T, condition func() bool) {
	for !condition() {
		select {
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		case <-time.After(100 * time.Millisecond):
		}
	}
}

func increaseRV(client *clientv3.Client) storagetesting.IncreaseRVFunc {
	return func(ctx context.Context, t *testing.T) {
		if _, err := client.KV.Put(ctx, "increaseRV", "ok"); err != nil {
			t.Fatalf("Could not update increaseRV: %v", err)
		}
	}
}

// keysFunc copies the unexported getKeys method of the etcd3 store.
func keysFunc(client *clientv3.Client) storage.KeysFunc {
	return func(ctx context.Context) ([]string, error) {
		resp, err := client.KV.Get(ctx, "/pods/", clientv3.WithPrefix(), clientv3.WithKeysOnly())
		if err != nil {
			return nil, err
		}
		keys := make([]string, 0, len(resp.Kvs))
		for _, kv := range resp.Kvs {
			keys = append(keys, string(kv.Key))
		}
		return keys, nil
	}
}

// GetPodAttrs returns labels and fields of a given object for filtering purposes.
func GetPodAttrs(obj runtime.Object) (labels.Set, fields.Set, error) {
	pod, ok := obj.(*example.Pod)
	if !ok {
		return nil, nil, fmt.Errorf("not a pod")
	}
	return labels.Set(pod.ObjectMeta.Labels), PodToSelectableFields(pod), nil
}

// PodToSelectableFields returns a field set that represents the object.
func PodToSelectableFields(pod *example.Pod) fields.Set {
	podSpecificFieldsSet := make(fields.Set, 5)
	podSpecificFieldsSet["spec.nodeName"] = pod.Spec.NodeName
	podSpecificFieldsSet["spec.restartPolicy"] = string(pod.Spec.RestartPolicy)
	podSpecificFieldsSet["status.phase"] = string(pod.Status.Phase)
	podSpecificFieldsSet["metadata.name"] = pod.ObjectMeta.Name
	podSpecificFieldsSet["metadata.namespace"] = pod.ObjectMeta.Namespace
	return podSpecificFieldsSet
}

type cacherOptions struct {
	resourcePrefix string
	keyFunc        func(runtime.Object) (string, error)
	indexerFuncs   map[string]storage.IndexerFunc
	indexers       cache.Indexers
}

type cacherOption func(*cacherOptions)

func withClusterScopedKeyFunc(options *cacherOptions) {
	options.keyFunc = func(obj runtime.Object) (string, error) {
		return storage.NoNamespaceKeyFunc(options.resourcePrefix, obj)
	}
}

// withNodeNameAndNamespaceIndex mirrors the indexers of pkg/registry/core/pod/strategy.go.
func withNodeNameAndNamespaceIndex(options *cacherOptions) {
	options.indexerFuncs = map[string]storage.IndexerFunc{
		"spec.nodeName": func(obj runtime.Object) string {
			pod, ok := obj.(*example.Pod)
			if !ok {
				return ""
			}
			return pod.Spec.NodeName
		},
	}
	options.indexers = map[string]cache.IndexFunc{
		"f:spec.nodeName": func(obj interface{}) ([]string, error) {
			pod := obj.(*example.Pod)
			return []string{pod.Spec.NodeName}, nil
		},
		"f:metadata.namespace": func(obj interface{}) ([]string, error) {
			pod := obj.(*example.Pod)
			return []string{pod.ObjectMeta.Namespace}, nil
		},
	}
}

// watchCache holds the cacher of upstream testSetupWithEtcdServer and its etcd3 store.
type watchCache struct {
	*cacher.CacheDelegator
	cacher *cacher.Cacher
	etcd   storage.Interface
}

func (e *env) cacher(t *testing.T, opts ...cacherOption) *watchCache {
	options := cacherOptions{resourcePrefix: "/pods"}
	options.keyFunc = func(obj runtime.Object) (string, error) {
		return storage.NamespaceKeyFunc(options.resourcePrefix, obj)
	}
	for _, opt := range opts {
		opt(&options)
	}
	etcdStorage := newEtcd3Store(t, e.client, "/registry", identity.NewEncryptCheckTransformer(),
		etcd3.NewDefaultLeaseManagerConfig())
	// Inject one list error to make sure we test the relist case.
	wrappedStorage := &storagetesting.StorageInjectingListErrors{Interface: etcdStorage, Errors: 1}
	config := cacher.Config{
		Storage:             wrappedStorage,
		Versioner:           storage.APIObjectVersioner{},
		GroupResource:       schema.GroupResource{Resource: "pods"},
		EventsHistoryWindow: cacher.DefaultEventFreshDuration,
		ResourcePrefix:      options.resourcePrefix,
		KeyFunc:             options.keyFunc,
		GetAttrsFunc:        GetPodAttrs,
		NewFunc:             newPod,
		NewListFunc:         newPodList,
		IndexerFuncs:        options.indexerFuncs,
		Indexers:            &options.indexers,
		Codec:               codecs.LegacyCodec(examplev1.SchemeGroupVersion),
		Clock:               clock.RealClock{},
	}
	c, err := cacher.NewCacherFromConfig(config)
	require.NoError(t, err)
	// Some tests depend on a GetList call that does not fail.
	// Wait until the cacher consumes the error from the storage.
	require.NoError(t, wait.PollUntilContextTimeout(e.ctx, 100*time.Millisecond, time.Minute, true,
		func(context.Context) (bool, error) { return wrappedStorage.ErrorsConsumed() }))
	if utilfeature.DefaultFeatureGate.Enabled(features.ResilientWatchCacheInitialization) {
		// The tests expect Get, GetList, and Watch calls that do not fail with 429.
		require.NoError(t, c.Wait(e.ctx))
	}
	delegator := cacher.NewCacheDelegator(c, wrappedStorage)
	t.Cleanup(func() {
		delegator.Stop()
		c.Stop()
	})
	return &watchCache{CacheDelegator: delegator, cacher: c, etcd: etcdStorage}
}

// compact copies compactStore of pkg/storage/cacher/cacher_testing_utils_test.go.
// Upstream calls the unexported cacher compactor. This copy waits for its 15 second poll.
func (c *watchCache) compact(client *clientv3.Client) storagetesting.Compaction {
	return func(ctx context.Context, t *testing.T, resourceVersion string) {
		rv := compact(ctx, t, client, resourceVersion)
		if utilfeature.DefaultFeatureGate.Enabled(features.ListFromCacheSnapshot) {
			waitFor(ctx, t, func() bool { return c.etcd.CompactRevision() == rv })
			waitFor(ctx, t, func() bool { return c.CompactRevision() >= rv })
		}
	}
}

// createWrapper waits until the cacher shows each created object.
type createWrapper struct {
	*cacher.CacheDelegator
}

func (e *env) cacherWithCreateWrapper(t *testing.T) storage.Interface {
	c := e.cacher(t)
	require.NoError(t, c.cacher.Wait(e.ctx))
	return &createWrapper{CacheDelegator: c.CacheDelegator}
}

func (c *createWrapper) Create(ctx context.Context, key string, obj, out runtime.Object, ttl uint64) error {
	if err := c.CacheDelegator.Create(ctx, key, obj, out, ttl); err != nil {
		return err
	}
	return wait.PollUntilContextTimeout(ctx, 100*time.Millisecond, wait.ForeverTestTimeout, true,
		func(ctx context.Context) (bool, error) {
			currentObj := newPod()
			err := c.CacheDelegator.Get(ctx, key, storage.GetOptions{ResourceVersion: "0"}, currentObj)
			if err != nil {
				if storage.IsNotFound(err) {
					return false, nil
				}
				return false, err
			}
			return apiequality.Semantic.DeepEqual(currentObj, out), nil
		})
}
