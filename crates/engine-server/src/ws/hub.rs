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

/// The sequence carried by connection-private control frames.
///
/// `Welcome`, `Error`, `Pong`, `Ack`, `GoingAway` and `ReplayComplete` belong
/// to one connection only: replaying them to a different client would be
/// wrong, and recording them would make that possible. They therefore take no
/// slot in the sequence space at all — the journal is the single source of
/// positive sequence numbers, and it only numbers what it records.
///
/// Clients must treat a non-positive sequence as "not a stream position",
/// which is the behaviour every already-shipped client has: the browser
/// channel ignores `sequence <= 0` when advancing its position.
pub const SEQUENCE_CONTROL: u64 = 0;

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
    ///
    /// This outcome implies complete history: a position at `last_sequence`
    /// cannot be behind `evicted_before`, because eviction never outruns the
    /// counter that assigned the sequence.
    UpToDate,
    /// The missed messages, in order.
    Messages {
        /// The frames to send, oldest first.
        messages: Vec<pb_events::ServerMessage>,
        /// Whether every recorded frame after the client's position is still
        /// in the ring.
        ///
        /// False means the client's position is bridgeable only because it is
        /// *fresh* (it asked for no position at all) — the retained suffix is
        /// all it gets. That is not a resync: a client that never held the
        /// evicted frames cannot have applied them.
        history_complete: bool,
    },
    /// The client asked for a position that cannot be honoured.
    Unavailable {
        /// Lowest sequence a client could resume from, `evicted_before + 1`,
        /// when the client's position belongs to this sequence space but the
        /// frames after it are gone.
        ///
        /// `0` when nothing can be said about a range the client does not
        /// actually hold: its `epoch` names another process, or its position is
        /// one this journal never issued. Reporting a number there would invite
        /// a resume from a frame the client never saw.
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
    /// Only [`EventJournal::push`] assigns positive sequences, and only it
    /// records frames, so the recorded range is dense: `1..=last_sequence`, of
    /// which `1..=evicted_before` is gone and `evicted_before + 1..=last` is
    /// retained. Connection-private control frames carry `sequence = 0` and
    /// therefore never consume a number, which is what makes that density
    /// hold — see [`SEQUENCE_CONTROL`].
    ///
    /// This is the watermark resumability is decided from; `oldest_sequence`
    /// cannot answer it, because an empty ring reports 0.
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

    /// Highest sequence that has been evicted, 0 when nothing was lost.
    #[must_use]
    pub fn evicted_before(&self) -> u64 {
        self.evicted_before
    }

    /// Lowest sequence a client could resume from.
    ///
    /// Always `evicted_before + 1`, by definition rather than by scanning the
    /// ring: the recorded range is dense, so the first number still available
    /// is exactly one past what was lost. When the journal has never recorded
    /// anything this is 1 and therefore greater than [`Self::last_sequence`],
    /// which is the only reliable "empty" test.
    #[must_use]
    pub fn first_available_sequence(&self) -> u64 {
        self.evicted_before.saturating_add(1)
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

        // A fresh client holds no position at all: `SEQUENCE_CONTROL` is what a
        // client sends before it has applied anything. Such a client cannot be
        // missing something it never had, so it starts at the oldest retained
        // frame instead of being pushed into a resync it does not need. This
        // must be decided *before* the retention check, otherwise any eviction
        // would permanently resync every newcomer. (AUD-18.)
        let fresh = resume_after == SEQUENCE_CONTROL;
        // Whether the gap is bridgeable is decided by what was actually lost.
        // The recorded range is dense (only `push` numbers and records), so
        // "nothing between the position and the ring is gone" is exactly
        // `resume_after >= evicted_before`.
        let history_complete = resume_after >= self.evicted_before;

        if !fresh && !history_complete {
            return Replay::Unavailable {
                oldest: self.first_available_sequence(),
            };
        }

        let messages = self
            .entries
            .iter()
            .filter(|message| message.sequence > resume_after)
            .filter(|message| keep(message))
            .cloned()
            .collect();
        Replay::Messages {
            messages,
            history_complete,
        }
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

    /// Highest sequence evicted from the ring.
    #[must_use]
    pub fn evicted_before(&self) -> u64 {
        match self.inner.lock() {
            Ok(journal) => journal.evicted_before(),
            Err(poisoned) => poisoned.into_inner().evicted_before(),
        }
    }

    /// Lowest sequence a client could resume from, `evicted_before + 1`.
    #[must_use]
    pub fn first_available_sequence(&self) -> u64 {
        match self.inner.lock() {
            Ok(journal) => journal.first_available_sequence(),
            Err(poisoned) => poisoned.into_inner().first_available_sequence(),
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
            Replay::Messages { messages, .. } => {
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
            Replay::Messages { messages, .. } => assert_eq!(messages.len(), 2),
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
            Replay::Messages { messages, .. } => assert!(messages.is_empty()),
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

    // ---- S-01: recorded sequences are dense and increase by one ------------

    #[test]
    fn s01_recorded_sequences_are_dense_across_eviction() {
        let mut journal = EventJournal::with_capacity(4);
        for i in 0..10 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        assert_eq!(journal.last_sequence(), 10);
        assert_eq!(journal.evicted_before(), 6);

        let epoch = journal.epoch().to_owned();
        match journal.replay_after(0, &epoch, always) {
            Replay::Messages { messages, .. } => {
                let sequences: Vec<u64> = messages.iter().map(|m| m.sequence).collect();
                // The retained range is a dense suffix, and it starts exactly
                // one past the eviction watermark.
                assert_eq!(sequences, [7, 8, 9, 10]);
                assert_eq!(sequences[0], journal.first_available_sequence());
                assert!(sequences.windows(2).all(|w| w[1] == w[0] + 1));
            }
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn s01_consecutive_pushes_never_leave_a_hole() {
        // A hole would mean some frame took a number without being recorded —
        // the defect that `reserve()` used to cause.
        let mut journal = EventJournal::with_capacity(32);
        let mut previous = 0;
        for i in 0..32 {
            let message = journal.push(None, lifecycle(&format!("e{i}")));
            assert_eq!(message.sequence, previous + 1);
            previous = message.sequence;
        }
    }

    #[test]
    fn s01_an_empty_journal_reports_first_available_after_last() {
        let journal = EventJournal::with_capacity(4);
        assert_eq!(journal.last_sequence(), 0);
        assert_eq!(journal.evicted_before(), 0);
        // first_available > last_sequence is the only reliable "empty" test.
        assert_eq!(journal.first_available_sequence(), 1);
        assert!(journal.first_available_sequence() > journal.last_sequence());
    }

    #[test]
    fn s01_control_frames_are_outside_the_sequence_space() {
        // `SEQUENCE_CONTROL` exists so the choice is named at the one place
        // control frames are built. Anything non-positive is "not a position".
        assert_eq!(SEQUENCE_CONTROL, 0);
        let journal = EventJournal::with_capacity(4);
        // A control frame can never be mistaken for a position the journal
        // issued, because the journal starts numbering at 1.
        assert!(SEQUENCE_CONTROL < journal.first_available_sequence());
    }

    // ---- S-04: concurrent writers share one sequence space -----------------

    #[test]
    fn s04_concurrent_pushes_never_repeat_or_regress() {
        let journal = SharedJournal::with_capacity(4096);
        let workers: Vec<_> = (0..8)
            .map(|worker| {
                let journal = journal.clone();
                std::thread::spawn(move || {
                    (0..50)
                        .map(|i| {
                            journal
                                .push(None, lifecycle(&format!("w{worker}-{i}")))
                                .sequence
                        })
                        .collect::<Vec<u64>>()
                })
            })
            .collect();

        let mut all: Vec<u64> = workers
            .into_iter()
            .flat_map(|worker| worker.join().expect("worker thread must not panic"))
            .collect();
        all.sort_unstable();

        assert_eq!(all.len(), 400);
        assert_eq!(all.first(), Some(&1));
        assert_eq!(all.last(), Some(&400));
        // Dense and unique: no duplicate, no regression, no hole.
        assert!(
            all.windows(2).all(|w| w[1] == w[0] + 1),
            "sequence space must be dense"
        );
        assert_eq!(journal.last_sequence(), 400);
    }

    // ---- F-02 / AUD-18: a fresh client is never resynced by eviction -------

    #[test]
    fn f02_eviction_does_not_resync_a_fresh_client() {
        let mut journal = EventJournal::with_capacity(2);
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        let epoch = journal.epoch().to_owned();

        match journal.replay_after(0, &epoch, always) {
            Replay::Messages {
                messages,
                history_complete,
            } => {
                assert_eq!(
                    messages.iter().map(|m| m.sequence).collect::<Vec<_>>(),
                    [4, 5]
                );
                // The client never held frames 1..=3, so it is not "missing"
                // them — but the server must still say history is incomplete.
                assert!(!history_complete);
            }
            other => panic!("a fresh client must never be sent to resync: {other:?}"),
        }
    }

    #[test]
    fn f01_a_fresh_client_within_retention_has_complete_history() {
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));
        let epoch = journal.epoch().to_owned();

        match journal.replay_after(0, &epoch, always) {
            Replay::Messages {
                messages,
                history_complete,
            } => {
                assert_eq!(messages.len(), 1);
                assert!(history_complete);
            }
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn a_position_that_is_still_retained_has_complete_history() {
        let mut journal = EventJournal::with_capacity(4);
        for i in 0..10 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        // evicted_before == 6, so a position at 6 lost nothing.
        let epoch = journal.epoch().to_owned();
        match journal.replay_after(6, &epoch, always) {
            Replay::Messages {
                messages,
                history_complete,
            } => {
                assert!(history_complete);
                assert_eq!(messages.first().map(|m| m.sequence), Some(7));
            }
            other => panic!("unexpected replay result: {other:?}"),
        }
    }

    #[test]
    fn a_fresh_session_needs_no_epoch() {
        // resume_after = 0 means "no position yet", so there is nothing whose
        // epoch could be checked. A client that never connected before must
        // still receive the retained ring.
        let mut journal = EventJournal::with_capacity(8);
        journal.push(None, lifecycle("a"));

        match journal.replay_after(0, "", always) {
            Replay::Messages { messages, .. } => assert_eq!(messages.len(), 1),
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
            Replay::Messages { messages, .. } => assert_eq!(messages.len(), 1),
            other => panic!("unexpected replay result: {other:?}"),
        }
    }
}
