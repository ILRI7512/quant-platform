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
use std::io;
use std::sync::{Arc, Mutex};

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

/// Mints an identifier for one process's sequence space.
///
/// The value never reaches persistent storage: it exists only to let a
/// reconnecting client notice that the process which issued its `resume_after`
/// is gone. The identifier is 128 bits from the operating system's secure
/// random source, encoded as 32 lowercase hexadecimal characters. That makes a
/// collision between two process starts vanishingly unlikely, but it is not a
/// mathematical guarantee.
///
/// Randomness failure is deliberately not papered over: it is returned to
/// the caller so startup fails loudly. There is no fallback to a timestamp,
/// process ID or counter, because those would silently weaken the guarantee.
///
/// # Errors
///
/// Returns the platform error when the operating system random source cannot
/// provide bytes.
pub fn new_epoch() -> io::Result<String> {
    new_epoch_from(getrandom::fill)
}

/// Builds an epoch from bytes supplied by `fill`.
///
/// Keeping the source injectable lets tests prove that a failure is surfaced
/// rather than replaced by a weak default.
fn new_epoch_from<F>(fill: F) -> io::Result<String>
where
    F: FnOnce(&mut [u8]) -> Result<(), getrandom::Error>,
{
    let mut bytes = [0_u8; 16];
    fill(&mut bytes).map_err(io::Error::from)?;
    Ok(format!("{:032x}", u128::from_be_bytes(bytes)))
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

/// A replay decision taken as one atomic step.
///
/// The watermark, the retention watermark and the frames are read inside a
/// single journal lock, so they cannot describe different moments. That
/// matters because recovery decides *what to send* from `through` and
/// `evicted_before`: sampling them separately lets a `push()` land in between
/// and produce a decision that matches neither the frames sent nor the
/// watermark announced afterwards.
#[derive(Debug, Clone, PartialEq)]
pub struct ReplaySnapshot {
    /// Global `last_sequence` at the instant of the snapshot. This is the
    /// recovery watermark the client is later told about.
    pub through: u64,
    /// `evicted_before` at the same instant. `resume_after >= evicted_before`
    /// is exactly "every frame after the position is still retained".
    pub evicted_before: u64,
    /// What the caller should do.
    pub outcome: ReplayOutcome,
}

impl ReplaySnapshot {
    /// Whether every recorded frame after `resume_after` is still retained.
    ///
    /// Derived rather than carried: the answer is a comparison between two
    /// numbers the snapshot already froze, so storing it separately would only
    /// create a value that can disagree with them.
    #[must_use]
    pub fn history_complete(&self, resume_after: u64) -> bool {
        match self.outcome {
            ReplayOutcome::Unavailable { .. } => false,
            _ => resume_after >= self.evicted_before,
        }
    }
}

/// What a [`ReplaySnapshot`] decided.
#[derive(Debug, Clone, PartialEq)]
pub enum ReplayOutcome {
    /// Nothing to send: the client already holds everything.
    UpToDate,
    /// The frames to send, oldest first.
    Messages(Vec<pb_events::ServerMessage>),
    /// The position cannot be honoured at all.
    Unavailable {
        /// Lowest sequence a client could resume from, `0` when nothing
        /// meaningful can be said (foreign epoch, or a position never issued).
        oldest: u64,
    },
}

/// The bridge between the initial replay and the live stream, taken atomically.
///
/// After the initial replay the session subscribes and then asks for
/// `(N1, N2]`. Both bounds and the frames between them come from one lock:
/// reading `last_sequence()` and then the range separately can observe an
/// eviction in between and hand back a prefix-less range as if it were whole.
#[derive(Debug, Clone, PartialEq)]
pub struct BridgeSnapshot {
    /// The bridge watermark: every frame after `after` up to here is described
    /// by `frames`.
    pub through: u64,
    /// Frames in `(after, through]`, oldest first, already filtered.
    pub frames: Vec<pb_events::ServerMessage>,
    /// Whether `(after, through]` was fully retained at the instant of the
    /// snapshot. `false` means part of the interval is gone and the caller
    /// must treat the recovery as failed rather than send a truncated bridge.
    pub complete: bool,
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
    pub fn new() -> io::Result<Self> {
        Self::with_capacity(DEFAULT_JOURNAL_CAPACITY)
    }

    /// Creates a journal holding at most `capacity` messages.
    ///
    /// # Errors
    ///
    /// Returns the operating system error when the secure epoch cannot be
    /// generated.
    pub fn with_capacity(capacity: usize) -> io::Result<Self> {
        Ok(Self {
            entries: VecDeque::with_capacity(capacity.max(1)),
            capacity: capacity.max(1),
            last_sequence: 0,
            epoch: new_epoch()?,
            evicted_before: 0,
        })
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

    /// Records a `Gap` frame at the next sequence number.
    ///
    /// The gap goes through the same `push` as every other frame, so it gets
    /// the only sequence number there is. It is not a second numbering entry
    /// point: `after_sequence` is data carried by the frame, not its own
    /// position in the ring.
    pub fn push_gap(
        &mut self,
        at: Option<prost_types::Timestamp>,
        after_sequence: u64,
        lost_count: u64,
    ) -> pb_events::ServerMessage {
        self.push(
            at,
            pb_events::server_message::Body::Gap(pb_events::Gap {
                after_sequence,
                lost_count,
            }),
        )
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

    /// Answers a client that last processed `resume_after`, and freezes the
    /// watermarks the answer describes.
    ///
    /// Equivalent to [`Self::replay_snapshot`] without the watermarks; kept
    /// because most callers only want the decision. The decision logic lives in
    /// exactly one place so the two cannot drift.
    #[must_use]
    pub fn replay_after(
        &self,
        resume_after: u64,
        epoch: &str,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> Replay {
        let snapshot = self.replay_snapshot(resume_after, epoch, keep);
        let history_complete = snapshot.history_complete(resume_after);
        let ReplaySnapshot { outcome, .. } = snapshot;
        match outcome {
            ReplayOutcome::UpToDate => Replay::UpToDate,
            ReplayOutcome::Messages(messages) => Replay::Messages {
                messages,
                history_complete,
            },
            ReplayOutcome::Unavailable { oldest } => Replay::Unavailable { oldest },
        }
    }

    /// Decides a replay request and freezes both watermarks in one step.
    ///
    /// See [`ReplaySnapshot`] for why the pairing matters. `keep` must be a
    /// pure, non-blocking predicate: it runs while the journal is locked.
    #[must_use]
    pub fn replay_snapshot(
        &self,
        resume_after: u64,
        epoch: &str,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> ReplaySnapshot {
        // Read the watermarks first. `push` is the only writer and it is
        // excluded for the whole call, so these two numbers cannot move while
        // the decision below is being taken.
        let through = self.last_sequence;
        let evicted_before = self.evicted_before;

        let outcome = self.decide(resume_after, epoch, evicted_before, keep);
        ReplaySnapshot {
            through,
            evicted_before,
            outcome,
        }
    }

    /// The decision itself, kept separate so both entry points share it.
    fn decide(
        &self,
        resume_after: u64,
        epoch: &str,
        evicted_before: u64,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> ReplayOutcome {
        if resume_after > 0 && epoch != self.epoch {
            // The position was issued by a process that no longer exists. Its
            // number may well fall inside this process's range — a restarted
            // server reaches any given count quickly — so comparing it against
            // `last_sequence` would wrongly answer "up to date" or replay
            // unrelated frames. Only a resync is correct.
            return ReplayOutcome::Unavailable { oldest: 0 };
        }
        if resume_after > self.last_sequence {
            // Same epoch but a position we never issued: the client is corrupt
            // or has processed frames from a source we do not know about, so
            // its number cannot be trusted either.
            return ReplayOutcome::Unavailable { oldest: 0 };
        }

        if resume_after == self.last_sequence {
            return ReplayOutcome::UpToDate;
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
        let history_complete = resume_after >= evicted_before;

        if !fresh && !history_complete {
            return ReplayOutcome::Unavailable {
                oldest: evicted_before.saturating_add(1),
            };
        }

        let messages = self
            .entries
            .iter()
            .filter(|message| message.sequence > resume_after)
            .filter(|message| keep(message))
            .cloned()
            .collect();
        ReplayOutcome::Messages(messages)
    }

    /// Copies the range `(after, last_sequence]` and reports whether it was
    /// complete at the instant of the call.
    ///
    /// Used to bridge the gap between the initial replay and the live stream.
    /// `keep` must be pure and non-blocking: it runs while the journal is
    /// locked.
    #[must_use]
    pub fn bridge_snapshot(
        &self,
        after: u64,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> BridgeSnapshot {
        let through = self.last_sequence;
        // The retained range is `evicted_before + 1 ..= last_sequence`, so the
        // requested interval is intact exactly when it starts at or after the
        // eviction watermark. Comparing against it rather than scanning also
        // answers the empty-journal case correctly: nothing was evicted, so an
        // empty bridge is complete.
        let complete = after >= self.evicted_before;
        let frames = self
            .entries
            .iter()
            .filter(|message| message.sequence > after)
            .filter(|message| keep(message))
            .cloned()
            .collect();
        BridgeSnapshot {
            through,
            frames,
            complete,
        }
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
    ///
    /// # Errors
    ///
    /// Returns the operating system error when the secure epoch cannot be
    /// generated.
    pub fn new() -> io::Result<Self> {
        Self::with_capacity(DEFAULT_JOURNAL_CAPACITY)
    }

    /// Creates a shared journal holding at most `capacity` messages.
    ///
    /// # Errors
    ///
    /// Returns the operating system error when the secure epoch cannot be
    /// generated.
    pub fn with_capacity(capacity: usize) -> io::Result<Self> {
        Ok(Self {
            inner: Arc::new(Mutex::new(EventJournal::with_capacity(capacity)?)),
        })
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

    /// Records a `Gap` frame through the shared journal.
    pub fn push_gap(
        &self,
        at: Option<prost_types::Timestamp>,
        after_sequence: u64,
        lost_count: u64,
    ) -> pb_events::ServerMessage {
        let mut journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.push_gap(at, after_sequence, lost_count)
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

    /// Takes the initial replay decision and its watermarks under one lock.
    ///
    /// This is the only supported way to learn `N1`: composing it from
    /// [`Self::last_sequence`] and [`Self::replay_after`] runs two separate
    /// critical sections, and a single `push()` between them is enough for the
    /// watermark to describe frames that were not copied.
    ///
    /// `keep` runs while the journal is locked, so it must be pure,
    /// non-blocking and must not call back into this journal.
    #[must_use]
    pub fn replay_snapshot(
        &self,
        resume_after: u64,
        epoch: &str,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> ReplaySnapshot {
        let journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.replay_snapshot(resume_after, epoch, keep)
    }

    /// Copies the bridge interval and its watermark under one lock.
    ///
    /// `keep` runs while the journal is locked; see [`Self::replay_snapshot`].
    #[must_use]
    pub fn bridge_snapshot(
        &self,
        after: u64,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> BridgeSnapshot {
        let journal = match self.inner.lock() {
            Ok(journal) => journal,
            Err(poisoned) => poisoned.into_inner(),
        };
        journal.bridge_snapshot(after, keep)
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

#[cfg(test)]
mod tests {
    use std::sync::atomic::Ordering;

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

    fn is_epoch(value: &str) -> bool {
        value.len() == 32
            && value
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    }

    #[test]
    fn an_epoch_encodes_known_bytes_as_lowercase_hex() {
        let bytes = [
            0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d,
            0x0e, 0x0f,
        ];
        let epoch = new_epoch_from(|destination| {
            destination.copy_from_slice(&bytes);
            Ok(())
        })
        .expect("known bytes cannot fail");

        assert_eq!(epoch, "000102030405060708090a0b0c0d0e0f");
        assert!(is_epoch(&epoch));
    }

    #[test]
    fn a_generated_epoch_is_128_bits_of_lowercase_hex() {
        let epoch = new_epoch().expect("the OS random source must be available");
        assert!(is_epoch(&epoch), "unexpected epoch encoding: {epoch}");
    }

    #[test]
    fn two_generated_epochs_differ() {
        let first = new_epoch().expect("the OS random source must be available");
        let second = new_epoch().expect("the OS random source must be available");

        assert_ne!(first, second);
        assert!(is_epoch(&first));
        assert!(is_epoch(&second));
    }

    #[test]
    fn a_random_source_failure_is_returned_and_never_replaced() {
        let result = new_epoch_from(|_| Err(getrandom::Error::UNEXPECTED));

        assert!(
            result.is_err(),
            "a failed random source must not fall back to a weak epoch"
        );
    }

    #[test]
    fn sequences_start_at_one_and_increase() {
        let mut journal = EventJournal::with_capacity(8).unwrap();
        assert_eq!(journal.push(None, lifecycle("a")).sequence, 1);
        assert_eq!(journal.push(None, lifecycle("b")).sequence, 2);
        assert_eq!(journal.last_sequence(), 2);
    }

    #[test]
    fn capacity_evicts_oldest_first() {
        let mut journal = EventJournal::with_capacity(3).unwrap();
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        assert_eq!(journal.len(), 3);
        assert_eq!(journal.oldest_sequence(), 3);
        assert_eq!(journal.last_sequence(), 5);
    }

    #[test]
    fn replay_returns_only_missed_messages() {
        let mut journal = EventJournal::with_capacity(8).unwrap();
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
        let mut journal = EventJournal::with_capacity(8).unwrap();
        journal.push(None, lifecycle("a"));
        let epoch = journal.epoch().to_owned();
        assert_eq!(journal.replay_after(1, &epoch, always), Replay::UpToDate);
    }

    #[test]
    fn a_fresh_client_gets_the_whole_ring() {
        let mut journal = EventJournal::with_capacity(4).unwrap();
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
        let mut journal = EventJournal::with_capacity(2).unwrap();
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
        let mut journal = EventJournal::with_capacity(8).unwrap();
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
        let mut journal = EventJournal::with_capacity(8).unwrap();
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
        let mut journal = EventJournal::with_capacity(8).unwrap();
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
        let mut journal = EventJournal::with_capacity(8).unwrap();
        journal.push(None, lifecycle("a"));

        assert_eq!(
            journal.replay_after(1, "", always),
            Replay::Unavailable { oldest: 0 }
        );
    }

    // ---- S-01: recorded sequences are dense and increase by one ------------

    #[test]
    fn s01_recorded_sequences_are_dense_across_eviction() {
        let mut journal = EventJournal::with_capacity(4).unwrap();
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
        let mut journal = EventJournal::with_capacity(32).unwrap();
        let mut previous = 0;
        for i in 0..32 {
            let message = journal.push(None, lifecycle(&format!("e{i}")));
            assert_eq!(message.sequence, previous + 1);
            previous = message.sequence;
        }
    }

    #[test]
    fn s01_an_empty_journal_reports_first_available_after_last() {
        let journal = EventJournal::with_capacity(4).unwrap();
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
        let journal = EventJournal::with_capacity(4).unwrap();
        // A control frame can never be mistaken for a position the journal
        // issued, because the journal starts numbering at 1.
        assert!(SEQUENCE_CONTROL < journal.first_available_sequence());
    }

    // ---- S-04: concurrent writers share one sequence space -----------------

    #[test]
    fn s04_concurrent_pushes_never_repeat_or_regress() {
        let journal = SharedJournal::with_capacity(4096).unwrap();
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
        let mut journal = EventJournal::with_capacity(2).unwrap();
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
        let mut journal = EventJournal::with_capacity(8).unwrap();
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
        let mut journal = EventJournal::with_capacity(4).unwrap();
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
        let mut journal = EventJournal::with_capacity(8).unwrap();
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
        let first = EventJournal::with_capacity(4).unwrap();
        let second = EventJournal::with_capacity(4).unwrap();
        assert_ne!(first.epoch(), second.epoch());
        assert!(is_epoch(first.epoch()));
        assert!(is_epoch(second.epoch()));
    }

    #[test]
    fn a_shared_journal_is_the_same_ring_across_clones() {
        let journal = SharedJournal::with_capacity(8).unwrap();
        let other = journal.clone();
        journal.push(None, lifecycle("a"));

        // The clone is a handle, not a copy: retention spans connections.
        assert_eq!(other.last_sequence(), 1);
        assert_eq!(other.len(), 1);
        assert_eq!(journal.epoch(), other.epoch());
    }

    #[test]
    fn a_shared_journal_numbers_frames_once_across_writers() {
        let journal = SharedJournal::with_capacity(8).unwrap();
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

    // ---- atomic snapshots (D-13-B) -------------------------------------

    #[test]
    fn the_replay_snapshot_reports_the_watermark_it_copied() {
        // NX-04. The watermark and the copied frames must describe the same
        // moment: a push after the snapshot may not appear in it, and may not
        // move the watermark it reported either.
        let mut journal = EventJournal::with_capacity(8).unwrap();
        for i in 0..3 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        let epoch = journal.epoch().to_owned();

        let snapshot = journal.replay_snapshot(0, &epoch, always);
        assert_eq!(snapshot.through, 3);
        assert_eq!(snapshot.evicted_before, 0);
        match &snapshot.outcome {
            ReplayOutcome::Messages(messages) => {
                let sequences: Vec<u64> = messages.iter().map(|m| m.sequence).collect();
                assert_eq!(sequences, [1, 2, 3]);
            }
            other => panic!("unexpected outcome: {other:?}"),
        }

        journal.push(None, lifecycle("after"));
        // The snapshot taken above is unchanged; a later one sees the new frame.
        assert_eq!(snapshot.through, 3);
        match &snapshot.outcome {
            ReplayOutcome::Messages(messages) => assert_eq!(messages.len(), 3),
            other => panic!("unexpected outcome: {other:?}"),
        }
        assert_eq!(journal.replay_snapshot(0, &epoch, always).through, 4);
    }

    #[test]
    fn a_fresh_snapshot_after_eviction_starts_at_the_retained_range() {
        // The watermark is the snapshot's last sequence, never
        // `first_available - 1`: the latter would make the bridge re-send the
        // frames the initial replay already delivered.
        let mut journal = EventJournal::with_capacity(3).unwrap();
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        let epoch = journal.epoch().to_owned();

        let snapshot = journal.replay_snapshot(0, &epoch, always);
        assert_eq!(snapshot.through, 5);
        assert_eq!(snapshot.evicted_before, 2);
        match &snapshot.outcome {
            ReplayOutcome::Messages(messages) => {
                let sequences: Vec<u64> = messages.iter().map(|m| m.sequence).collect();
                assert_eq!(sequences, [3, 4, 5]);
            }
            other => panic!("unexpected outcome: {other:?}"),
        }
        assert!(
            !snapshot.history_complete(0),
            "a fresh client joining mid-ring did not get complete history"
        );
    }

    #[test]
    fn a_position_below_the_eviction_watermark_is_unavailable() {
        let mut journal = EventJournal::with_capacity(3).unwrap();
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        let epoch = journal.epoch().to_owned();

        let snapshot = journal.replay_snapshot(1, &epoch, always);
        assert_eq!(snapshot.through, 5);
        assert_eq!(
            snapshot.outcome,
            ReplayOutcome::Unavailable { oldest: 3 },
            "a position below the watermark must ask for a resync from the retained floor"
        );
        assert!(!snapshot.history_complete(1));
    }

    #[test]
    fn a_position_at_the_eviction_watermark_is_still_bridgeable() {
        let mut journal = EventJournal::with_capacity(3).unwrap();
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        let epoch = journal.epoch().to_owned();

        let snapshot = journal.replay_snapshot(2, &epoch, always);
        match &snapshot.outcome {
            ReplayOutcome::Messages(messages) => {
                let sequences: Vec<u64> = messages.iter().map(|m| m.sequence).collect();
                assert_eq!(sequences, [3, 4, 5]);
            }
            other => panic!("unexpected outcome: {other:?}"),
        }
        assert!(snapshot.history_complete(2));
    }

    #[test]
    fn the_bridge_snapshot_refuses_an_interval_it_no_longer_holds() {
        // NX-05. `false` is the whole point: a truncated interval must not be
        // handed back as if it were whole.
        let mut journal = EventJournal::with_capacity(3).unwrap();
        for i in 0..5 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }

        let bridge = journal.bridge_snapshot(0, always);
        assert_eq!(bridge.through, 5);
        assert!(
            !bridge.complete,
            "the interval (0, 5] is not retained in a ring that evicted 1 and 2"
        );
    }

    #[test]
    fn an_empty_bridge_between_equal_watermarks_is_complete() {
        let mut journal = EventJournal::with_capacity(8).unwrap();
        journal.push(None, lifecycle("a"));
        journal.push(None, lifecycle("b"));

        let bridge = journal.bridge_snapshot(2, always);
        assert_eq!(bridge.through, 2);
        assert!(bridge.frames.is_empty());
        assert!(bridge.complete);
    }

    #[test]
    fn a_bridge_on_an_empty_journal_is_complete_and_empty() {
        let journal = EventJournal::with_capacity(8).unwrap();
        let bridge = journal.bridge_snapshot(0, always);
        assert_eq!(bridge.through, 0);
        assert!(bridge.frames.is_empty());
        assert!(bridge.complete);
    }

    #[test]
    fn the_bridge_snapshot_carries_the_watermark_of_what_it_copied() {
        let mut journal = EventJournal::with_capacity(8).unwrap();
        for i in 0..3 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }

        let bridge = journal.bridge_snapshot(1, always);
        assert_eq!(bridge.through, 3);
        let sequences: Vec<u64> = bridge.frames.iter().map(|m| m.sequence).collect();
        assert_eq!(sequences, [2, 3]);
        assert!(bridge.complete);

        journal.push(None, lifecycle("later"));
        // The old snapshot keeps describing the moment it was taken.
        assert_eq!(bridge.through, 3);
        assert_eq!(bridge.frames.len(), 2);
    }

    #[test]
    fn the_snapshots_only_copy_what_the_filter_keeps() {
        let mut journal = EventJournal::with_capacity(8).unwrap();
        for i in 0..4 {
            journal.push(None, lifecycle(&format!("e{i}")));
        }
        let epoch = journal.epoch().to_owned();
        let keep_odd = |message: &pb_events::ServerMessage| message.sequence % 2 == 1;

        match &journal.replay_snapshot(1, &epoch, keep_odd).outcome {
            ReplayOutcome::Messages(messages) => {
                let sequences: Vec<u64> = messages.iter().map(|m| m.sequence).collect();
                assert_eq!(sequences, [3]);
            }
            other => panic!("unexpected outcome: {other:?}"),
        }

        let bridge = journal.bridge_snapshot(0, keep_odd);
        let sequences: Vec<u64> = bridge.frames.iter().map(|m| m.sequence).collect();
        assert_eq!(sequences, [1, 3]);
    }

    #[test]
    fn a_snapshot_watermark_is_never_below_the_frames_it_describes() {
        // The invariant that makes the atomic snapshot worth having, checked
        // while another thread keeps writing.
        let journal = SharedJournal::with_capacity(64).unwrap();
        let writer = journal.clone();
        let epoch = journal.epoch();
        let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        let stop_for_writer = std::sync::Arc::clone(&stop);

        let handle = std::thread::spawn(move || {
            let mut i = 0u32;
            while !stop_for_writer.load(Ordering::Relaxed) {
                writer.push(None, lifecycle(&format!("w{i}")));
                i = i.wrapping_add(1);
            }
        });

        for _ in 0..200 {
            let snapshot = journal.replay_snapshot(0, &epoch, always);
            if let ReplayOutcome::Messages(messages) = &snapshot.outcome {
                for message in messages {
                    assert!(
                        message.sequence <= snapshot.through,
                        "frame {} appeared in a snapshot whose watermark is {}",
                        message.sequence,
                        snapshot.through
                    );
                }
            }

            let bridge = journal.bridge_snapshot(snapshot.through, always);
            assert!(bridge.through >= snapshot.through);
            for frame in &bridge.frames {
                assert!(frame.sequence <= bridge.through);
            }
        }

        stop.store(true, Ordering::Relaxed);
        handle.join().expect("writer thread must not panic");
    }
}
