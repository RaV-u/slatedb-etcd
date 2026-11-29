//! Make an applied prefix durable for local log truncation.

use super::*;

/// The index, the ConfState, and the image of one checkpoint.
pub(crate) type CheckpointParts = (u64, raft::eraftpb::ConfState, Vec<u8>);

impl StateMachine {
    /// Start a checkpoint of the applied prefix. The state takes its base: the record is a
    /// format 6 descriptor at `F`, with the ConfState of the checkpoint. It needs no flush.
    pub(crate) async fn checkpoint_parts(&self) -> Result<CheckpointParts> {
        let (index, data, conf) = self
            .base_snapshot()
            .await?
            .context("shared state has no checkpoint yet")?;
        Ok((index, conf, data))
    }
}
