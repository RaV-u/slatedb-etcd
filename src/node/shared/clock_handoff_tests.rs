//! Clocks of three voters: a leader whose clock is ahead of the voters, and a leader whose
//! clock is behind the shared writer clock.

use super::super::tests::status;
use super::tests::{channel, health, publishes, until, Cluster};
use super::*;
use crate::proto::etcdserverpb::{maintenance_client::MaintenanceClient, MoveLeaderRequest};

fn wall_ms() -> i64 {
    (Clock::system(None).now_ms)()
}

/// The shared manifest.
async fn manifest(cluster: &Cluster) -> slatedb::VersionedManifest {
    let admin = slatedb::admin::Admin::builder("root/shared/state", cluster.store.clone()).build();
    admin.read_manifest(None).await.unwrap().unwrap()
}

/// Case 2 of issue #101. The leader's clock steps 10 s ahead of two correct voters. A client Put
/// still succeeds, with no fault and no handoff. The leader writes at its own clock.
#[tokio::test(flavor = "multi_thread", worker_threads = 8)]
async fn a_fast_leader_writes_at_its_clock() {
    let cluster = Cluster::start(|_| {}).await;
    let fast = cluster.leader().await;
    cluster.put("k-before").await.unwrap();
    publishes(&cluster, fast).await;
    let before = status(cluster.member(fast)).await;
    let written = before["shared_state"]["writer"]["written"]
        .as_u64()
        .unwrap();
    cluster.skew(fast, 10_000);
    cluster.put("k-fast").await.unwrap();
    until("a flush of the Put", Duration::from_secs(30), async || {
        manifest(&cluster).await.last_l0_seq() > written
    })
    .await;
    let after = status(cluster.member(fast)).await;
    assert_eq!(cluster.leading().await, Some(fast));
    assert_eq!(
        health(&after)["faults"],
        health(&before)["faults"],
        "{after}"
    );
    assert!(clock::floor(&manifest(&cluster).await) >= wall_ms() + 9_000);
    cluster.shutdown().await;
}

/// Case 1 of issue #101. MoveLeader hands the lead to a voter whose clock is 60 s behind. It
/// keeps the lead and writes at once at the stored time, with no clock fault. `/status` shows
/// the lag.
#[tokio::test(flavor = "multi_thread", worker_threads = 8)]
async fn a_slow_leader_writes_at_once() {
    let cluster = Cluster::start(|_| {}).await;
    let old = cluster.leader().await;
    cluster.put("k-before").await.unwrap();
    publishes(&cluster, old).await;
    let slow = (1..=3).find(|id| *id != old).unwrap();
    cluster.skew(slow, -60_000);
    MaintenanceClient::new(channel(cluster.member(old)).await)
        .move_leader(MoveLeaderRequest { target_id: slow })
        .await
        .unwrap();
    until("the slow leader", Duration::from_secs(20), async || {
        cluster.leading().await == Some(slow)
    })
    .await;
    let announced = status(cluster.member(slow)).await["shared_state"]["writer"]["announced"]
        .as_u64()
        .unwrap_or(0);
    cluster.put("k-after").await.unwrap();
    until("a publication", Duration::from_secs(30), async || {
        let status = status(cluster.member(slow)).await;
        status["shared_state"]["writer"]["announced"].as_u64() > Some(announced)
    })
    .await;
    let status = status(cluster.member(slow)).await;
    assert_eq!(cluster.leading().await, Some(slow), "{status}");
    assert_eq!(health(&status)["faults"], 0, "{status}");
    let behind = status["shared_state"]["writer"]["clock"]["behind_ms"].as_i64();
    assert!(behind > Some(50_000), "{status}");
    cluster.shutdown().await;
}
