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
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use quant_proto::v1::events as pb_events;
use tokio::sync::broadcast;

/// Default number of messages retained for replay.
pub const DEFAULT_JOURNAL_CAPACITY: usize = 512;

/// Counter that makes two epochs minted in the same nanosecond distinct.
static EPOCH_COUNTER: AtomicU64 = AtomicU64::new(0);

/// Mints an identifier for one process's sequence space.
///
/// The value never reaches persistent storage: it exists only to let a
/// reconnecting client notice that the process which issued its `resume_after`
/// is gone. Uniqueness therefore only has to hold across restarts on one
/// machine, which a startup timestamp plus a counter provides without pulling
/// in a UUID dependency.
#[must_use]
pub fn new_epoch() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_nanos());
    let seq = EPOCH_COUNTER.fetch_add(1, Ordering::Relaxed);
    format!("{:x}-{:x}-{:x}", std::process::id(), nanos, seq)
}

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
    /// Identity of this process's sequence space.
    epoch: String,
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
            epoch: new_epoch(),
            evicted_before: 0,
        }
    }

    /// Identifier of this process's sequence space, as sent in `Welcome`.
    #[must_use]
    pub fn epoch(&self) -> &str {
        &self.epoch
    }

    /// Assigns the next sequence number and records the message.
    ///
    /// The caller sets `sequence` on the message from the returned value, so
    /// there is a single source of truth for ordering.
    pub fn push(
        &mut self,
        at: Option<prost_types::Timestamp>,
        body: pb_events::server_message::Body,
    ) -> pb_events::ServerMessage {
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

    /// Number of messages this journal retains before evicting.
    ///
    /// Exposed so a configuration test can prove the configured value reached
    /// the ring instead of asserting on a constant that merely looks right.
    #[must_use]
    pub fn capacity(&self) -> usize {
        self.capacity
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
    /// `epoch` is the sequence space the client's position belongs to. A
    /// mismatch — including a client that sends a position but no epoch — is
    /// answered with [`Replay::Unavailable`], because numbers from another
    /// process are not comparable with this one's.
    ///
    /// `keep` filters by the channels the client subscribed to, so a client
    /// that never asked for market data does not receive it on replay either.
    #[must_use]
    pub fn replay_after(
        &self,
        resume_after: u64,
        epoch: &str,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> Replay {
        if resume_after > 0 && epoch != self.epoch {
            // The position was issued by a process that no longer exists. Its
            // number may well fall inside this process's range — a restarted
            // server reaches any given count quickly — so comparing it against
            // `last_sequence` would wrongly answer "up to date" or replay
            // unrelated frames. Only a resync is correct.
            return Replay::Unavailable { oldest: 0 };
        }
        if resume_after > self.last_sequence {
            // Same epoch but a position we never issued: the client is corrupt
            // or has processed frames from a source we do not know about, so
            // its number cannot be trusted either.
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

    /// Number of messages the ring retains before evicting.
    #[must_use]
    pub fn capacity(&self) -> usize {
        match self.inner.lock() {
            Ok(journal) => journal.capacity(),
            // A poisoned lock means a writer panicked mid-update; the capacity
            // was fixed at construction and is still the honest answer.
            Err(poisoned) => poisoned.into_inner().capacity(),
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
        epoch: &str,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> Replay {
        let journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.replay_after(resume_after, epoch, keep)
    }

    /// Identifier of this process's sequence space.
    #[must_use]
    pub fn epoch(&self) -> String {
        let journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.epoch().to_owned()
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

        let epoch = journal.epoch().to_owned();
        match journal.replay_after(2, &epoch, always) {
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
        let epoch = journal.epoch().to_owned();
        assert_eq!(journal.replay_after(1, &epoch, always), Replay::UpToDate);
    }

    #[test]
    fn a_fresh_client_gets_the_whole_ring() {
        let mut journal = EventJournal::with_capacity(4);
        journal.push(None, lifecycle("a"));
        journal.push(None, lifecycle("b"));
        let epoch = journal.epoch().to_owned();
        match journal.replay_after(0, &epoch, always) {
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
        let epoch = journal.epoch().to_owned();
        assert_eq!(
            journal.replay_after(1, &epoch, always),
            Replay::Unavailable { oldest: 4 }
        );
    }

    #[test]
    fn replay_honours_the_channel_filter() {
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));
        journal.push(None, lifecycle("b"));

        let epoch = journal.epoch().to_owned();
        match journal.replay_after(0, &epoch, |_| false) {
            Replay::Messages(messages) => assert!(messages.is_empty()),
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn a_client_ahead_of_the_journal_must_resync() {
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));
        let epoch = journal.epoch().to_owned();
        assert_eq!(
            journal.replay_after(1_000_000, &epoch, always),
            Replay::Unavailable { oldest: 0 }
        );
    }

    #[test]
    fn a_position_from_another_process_must_resync() {
        // The critical restart case. A previous process issued sequence 7; the
        // new process has already reached 9, so a naive "resume_after <=
        // last_sequence" check would happily replay frames 8 and 9 as if they
        // continued the old stream. The epoch is what makes that detectable.
        let mut journal = EventJournal::with_capacity(8);
        for i in 0..9 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }

        assert_eq!(
            journal.replay_after(7, "a-previous-process", always),
            Replay::Unavailable { oldest: 0 }
        );
    }

    #[test]
    fn a_position_without_an_epoch_must_resync() {
        // Backwards compatibility must not turn into silent corruption: a
        // client that sends a position but never learned the epoch cannot be
        // resumed, because there is no way to tell which process issued it.
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));

        assert_eq!(
            journal.replay_after(1, "", always),
            Replay::Unavailable { oldest: 0 }
        );
    }

    #[test]
    fn a_fresh_session_needs_no_epoch() {
        // resume_after = 0 means "no position yet", so there is nothing whose
        // epoch could be checked. A client that never connected before must
        // still receive the retained ring.
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));

        match journal.replay_after(0, "", always) {
            Replay::Messages(messages) => assert_eq!(messages.len(), 1),
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn two_journals_have_different_epochs() {
        // Epochs must distinguish processes, including two created back to
        // back inside one test run.
        let first = EventJournal::with_capacity(4);
        let second = EventJournal::with_capacity(4);
        assert_ne!(first.epoch(), second.epoch());
        assert!(!first.epoch().is_empty());
    }

    #[test]
    fn a_shared_journal_is_the_same_ring_across_clones() {
        let journal = SharedJournal::with_capacity(8);
        let other = journal.clone();
        journal.push(None, lifecycle("a"));

        // The clone is a handle, not a copy: retention spans connections.
        assert_eq!(other.last_sequence(), 1);
        assert_eq!(other.len(), 1);
        assert_eq!(journal.epoch(), other.epoch());
    }

    #[test]
    fn a_shared_journal_numbers_frames_once_across_writers() {
        let journal = SharedJournal::with_capacity(8);
        let clone = journal.clone();
        journal.push(None, lifecycle("a"));
        clone.push(None, lifecycle("b"));

        assert_eq!(journal.last_sequence(), 2);
        let epoch = journal.epoch();
        match journal.replay_after(1, &epoch, always) {
            Replay::Messages(messages) => assert_eq!(messages.len(), 1),
            other => panic!("unexpected replay result: {other:?}"),
        }
    }
}
