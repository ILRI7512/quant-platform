//! Replay journal backing reconnection.
//!
//! Every server message is assigned a monotonically increasing `sequence` and
//! kept in a bounded ring. A reconnecting client sends the last sequence it
//! processed; the journal answers either with the missed range or with an
//! explicit "you cannot be caught up, resynchronise".
//!
//! The ring is deliberately per-process and in-memory: M0 has no durable
//! store, and a restart is exactly the case where a full resync is the honest
//! answer.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

use quant_proto::v1::events as pb_events;
use tokio::sync::broadcast;

/// Default number of messages retained for replay.
pub const DEFAULT_JOURNAL_CAPACITY: usize = 512;

/// Outcome of a replay request.
#[derive(Debug, Clone, PartialEq)]
pub enum Replay {
    /// The client is up to date; nothing to send.
    UpToDate,
    /// The missed messages, in order.
    Messages(Vec<pb_events::ServerMessage>),
    /// The client asked for a range the journal no longer holds.
    Unavailable {
        /// Oldest sequence still retained, 0 when the journal is empty.
        oldest: u64,
    },
}

/// Bounded, sequenced message journal.
#[derive(Debug)]
pub struct EventJournal {
    entries: VecDeque<pb_events::ServerMessage>,
    capacity: usize,
    last_sequence: u64,
    /// Highest sequence that has ever been evicted from the ring.
    ///
    /// The retained set is a suffix of the *recorded* frames, but the sequence
    /// space itself has holes: per-connection control frames (Welcome, Ack,
    /// Pong) take a number without being recorded, because replaying them to a
    /// different client would be wrong. Resumability therefore cannot be
    /// decided from `oldest_sequence` alone — this watermark records what was
    /// actually lost.
    evicted_before: u64,
}

impl EventJournal {
    /// Creates a journal with the default capacity.
    #[must_use]
    pub fn new() -> Self {
        Self::with_capacity(DEFAULT_JOURNAL_CAPACITY)
    }

    /// Creates a journal holding at most `capacity` messages.
    #[must_use]
    pub fn with_capacity(capacity: usize) -> Self {
        Self {
            entries: VecDeque::with_capacity(capacity.max(1)),
            capacity: capacity.max(1),
            last_sequence: 0,
            evicted_before: 0,
        }
    }

    /// Assigns the next sequence number and records the message.
    ///
    /// The caller sets `sequence` on the message from the returned value, so
    /// there is a single source of truth for ordering.
    pub fn push(&mut self, at: Option<prost_types::Timestamp>, body: pb_events::server_message::Body)
    -> pb_events::ServerMessage {
        self.last_sequence = self.last_sequence.saturating_add(1);
        let message = pb_events::ServerMessage {
            sequence: self.last_sequence,
            at,
            request_id: String::new(),
            body: Some(body),
        };
        self.entries.push_back(message.clone());
        while self.entries.len() > self.capacity {
            if let Some(dropped) = self.entries.pop_front() {
                self.evicted_before = self.evicted_before.max(dropped.sequence);
            }
        }
        message
    }

    /// Allocates a sequence number for a frame that must not be retained.
    ///
    /// Per-connection control frames use this: they need a strictly increasing
    /// position on the client's stream, but recording them would make one
    /// client's `Welcome` replayable to another.
    pub fn reserve(&mut self) -> u64 {
        self.last_sequence = self.last_sequence.saturating_add(1);
        self.last_sequence
    }

    /// Highest sequence that has been evicted, 0 when nothing was lost.
    #[must_use]
    pub fn evicted_before(&self) -> u64 {
        self.evicted_before
    }

    /// Records a message that already carries its sequence.
    pub fn record(&mut self, message: pb_events::ServerMessage) {
        self.last_sequence = self.last_sequence.max(message.sequence);
        self.entries.push_back(message);
        while self.entries.len() > self.capacity {
            if let Some(dropped) = self.entries.pop_front() {
                self.evicted_before = self.evicted_before.max(dropped.sequence);
            }
        }
    }

    /// Sequence of the most recent message, 0 when none was recorded.
    #[must_use]
    pub fn last_sequence(&self) -> u64 {
        self.last_sequence
    }

    /// Oldest sequence still retained, 0 when the journal is empty.
    #[must_use]
    pub fn oldest_sequence(&self) -> u64 {
        self.entries.front().map_or(0, |m| m.sequence)
    }

    /// Number of retained messages.
    #[must_use]
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// Whether the journal holds nothing.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Answers a client that last processed `resume_after`.
    ///
    /// `keep` filters by the channels the client subscribed to, so a client
    /// that never asked for market data does not receive it on replay either.
    #[must_use]
    pub fn replay_after(
        &self,
        resume_after: u64,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> Replay {
        if resume_after > self.last_sequence {
            // The client has processed frames this process never issued, so its
            // state comes from a previous process (or a bug). Its number cannot
            // be trusted and there is nothing to replay from: force a resync.
            // Without this branch a restarted server would answer "up to date"
            // to every reconnecting client and leave them permanently stale.
            return Replay::Unavailable { oldest: 0 };
        }
        if resume_after == self.last_sequence {
            return Replay::UpToDate;
        }

        // Whether the gap is bridgeable is decided by what was actually lost,
        // not by the oldest retained number: control frames leave holes in the
        // sequence space that were never recorded and never will be.
        if resume_after < self.evicted_before {
            return Replay::Unavailable {
                oldest: self.oldest_sequence(),
            };
        }

        let messages = self
            .entries
            .iter()
            .filter(|message| message.sequence > resume_after)
            .filter(|message| keep(message))
            .cloned()
            .collect();
        Replay::Messages(messages)
    }
}

impl Default for EventJournal {
    fn default() -> Self {
        Self::new()
    }
}

/// Fan-out of already-sequenced frames to live sessions.
///
/// The bus delivers *domain* events; this type delivers *evidence*: each frame
/// has exactly one sequence number and one journal entry, produced once by the
/// single writer in [`crate::ws::pump`]. Sessions therefore have nothing to
/// assign and cannot disagree about numbering.
#[derive(Debug, Clone)]
pub struct FrameBus {
    sender: broadcast::Sender<pb_events::ServerMessage>,
}

impl FrameBus {
    /// Creates a fan-out with the given per-subscriber capacity.
    #[must_use]
    pub fn with_capacity(capacity: usize) -> Self {
        let (sender, _rx) = broadcast::channel(capacity.max(1));
        Self { sender }
    }

    /// Publishes one frame. Returns `false` when nobody is subscribed.
    #[must_use]
    pub fn publish(&self, frame: pb_events::ServerMessage) -> bool {
        self.sender.send(frame).is_ok()
    }

    /// Subscribes a session to the frame stream.
    #[must_use]
    pub fn subscribe(&self) -> broadcast::Receiver<pb_events::ServerMessage> {
        self.sender.subscribe()
    }

    /// Number of live subscribers.
    #[must_use]
    pub fn subscriber_count(&self) -> usize {
        self.sender.receiver_count()
    }
}

impl Default for FrameBus {
    fn default() -> Self {
        Self::with_capacity(FRAME_BUS_CAPACITY)
    }
}

/// Capacity of the frame fan-out per session.
pub const FRAME_BUS_CAPACITY: usize = 1024;

/// The journal shared by every session of one process.
///
/// A per-session journal cannot do the job it looks like it does: a session
/// that starts with an empty ring reports every reconnect as "up to date",
/// because the client's `resume_after` is beyond a journal that has forgotten
/// everything. Sequence numbers and retention only mean something across
/// connections, so the ring lives here and every session writes into it.
///
/// Ordering matters: the sequence number and the retention are one atomic
/// step, so two sessions cannot interleave and hand out the same number or
/// leave the ring with a hole.
#[derive(Debug, Clone)]
pub struct SharedJournal {
    inner: Arc<Mutex<EventJournal>>,
}

impl SharedJournal {
    /// Creates a shared journal with the default capacity.
    #[must_use]
    pub fn new() -> Self {
        Self::with_capacity(DEFAULT_JOURNAL_CAPACITY)
    }

    /// Creates a shared journal holding at most `capacity` messages.
    #[must_use]
    pub fn with_capacity(capacity: usize) -> Self {
        Self {
            inner: Arc::new(Mutex::new(EventJournal::with_capacity(capacity))),
        }
    }

    /// Assigns the next sequence number, records the message and returns it.
    pub fn push(
        &self,
        at: Option<prost_types::Timestamp>,
        body: pb_events::server_message::Body,
    ) -> pb_events::ServerMessage {
        // A poisoned lock means a previous holder panicked while inside; the
        // ring itself is still structurally sound, so recovering beats
        // propagating a panic into every session.
        let mut journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.push(at, body)
    }

    /// Allocates a sequence for a frame that must not enter the replay ring.
    pub fn reserve(&self) -> u64 {
        let mut journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.reserve()
    }

    /// Records a frame that already carries its sequence.
    pub fn record(&self, message: pb_events::ServerMessage) {
        let mut journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.record(message);
    }

    /// Highest sequence evicted from the ring.
    #[must_use]
    pub fn evicted_before(&self) -> u64 {
        match self.inner.lock() {
            Ok(journal) => journal.evicted_before(),
            Err(poisoned) => poisoned.into_inner().evicted_before(),
        }
    }

    /// Answers a client that last processed `resume_after`.
    #[must_use]
    pub fn replay_after(
        &self,
        resume_after: u64,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> Replay {
        let journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.replay_after(resume_after, keep)
    }

    /// Sequence of the most recent message, 0 when none was recorded.
    #[must_use]
    pub fn last_sequence(&self) -> u64 {
        match self.inner.lock() {
            Ok(journal) => journal.last_sequence(),
            Err(poisoned) => poisoned.into_inner().last_sequence(),
        }
    }

    /// Number of retained messages.
    #[must_use]
    pub fn len(&self) -> usize {
        match self.inner.lock() {
            Ok(journal) => journal.len(),
            Err(poisoned) => poisoned.into_inner().len(),
        }
    }

    /// Whether the journal holds nothing.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

impl Default for SharedJournal {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lifecycle(phase: &str) -> pb_events::server_message::Body {
        pb_events::server_message::Body::Log(pb_events::LogRecord {
            at: None,
            level: "info".into(),
            target: "engine".into(),
            message: phase.to_owned(),
            request_id: String::new(),
            fields: Default::default(),
        })
    }

    fn always(_: &pb_events::ServerMessage) -> bool {
        true
    }

    #[test]
    fn sequences_start_at_one_and_increase() {
        let mut journal = EventJournal::with_capacity(8);
        assert_eq!(journal.push(None, lifecycle("a")).sequence, 1);
        assert_eq!(journal.push(None, lifecycle("b")).sequence, 2);
        assert_eq!(journal.last_sequence(), 2);
    }

    #[test]
    fn capacity_evicts_oldest_first() {
        let mut journal = EventJournal::with_capacity(3);
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        assert_eq!(journal.len(), 3);
        assert_eq!(journal.oldest_sequence(), 3);
        assert_eq!(journal.last_sequence(), 5);
    }

    #[test]
    fn replay_returns_only_missed_messages() {
        let mut journal = EventJournal::with_capacity(8);
        for i in 0..4 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }

        match journal.replay_after(2, always) {
            Replay::Messages(messages) => {
                let sequences: Vec<u64> = messages.iter().map(|m| m.sequence).collect();
                assert_eq!(sequences, [3, 4]);
            }
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn a_current_client_is_up_to_date() {
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));
        assert_eq!(journal.replay_after(1, always), Replay::UpToDate);
    }

    #[test]
    fn a_fresh_client_gets_the_whole_ring() {
        let mut journal = EventJournal::with_capacity(4);
        journal.push(None, lifecycle("a"));
        journal.push(None, lifecycle("b"));
        match journal.replay_after(0, always) {
            Replay::Messages(messages) => assert_eq!(messages.len(), 2),
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn a_gap_beyond_retention_requires_resync() {
        let mut journal = EventJournal::with_capacity(2);
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        // Oldest retained is 4, so resuming from 1 cannot be satisfied.
        assert_eq!(
            journal.replay_after(1, always),
            Replay::Unavailable { oldest: 4 }
        );
    }

    #[test]
    fn replay_honours_the_channel_filter() {
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));
        journal.push(None, lifecycle("b"));

        match journal.replay_after(0, |_| false) {
            Replay::Messages(messages) => assert!(messages.is_empty()),
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn a_client_ahead_of_the_journal_must_resync() {
        // A restarted server starts its sequence space at zero, so a client
        // resuming from its pre-restart position claims frames this process
        // never issued. Trusting that number would answer "up to date" and
        // leave the client silently stale.
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));
        assert_eq!(
            journal.replay_after(1_000_000, always),
            Replay::Unavailable { oldest: 0 }
        );
    }

    #[test]
    fn a_shared_journal_is_the_same_ring_across_clones() {
        let journal = SharedJournal::with_capacity(8);
        let other = journal.clone();
        journal.push(None, lifecycle("a"));

        // The clone is a handle, not a copy: retention spans connections.
        assert_eq!(other.last_sequence(), 1);
        assert_eq!(other.len(), 1);
    }

    #[test]
    fn a_shared_journal_numbers_frames_once_across_writers() {
        let journal = SharedJournal::with_capacity(8);
        let clone = journal.clone();
        journal.push(None, lifecycle("a"));
        clone.push(None, lifecycle("b"));

        assert_eq!(journal.last_sequence(), 2);
        match journal.replay_after(1, always) {
            Replay::Messages(messages) => assert_eq!(messages.len(), 1),
            other => panic!("unexpected replay result: {other:?}"),
        }
    }
}
