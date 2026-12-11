//! Single writer of the replay journal.
//!
//! Every frame that ends up in the journal is produced here, by one task, from
//! the event bus. The alternative — each session journaling what it forwards —
//! makes the journal's contents a function of how many clients happen to be
//! connected: two subscribers turn one event into two journal entries and two
//! sequence numbers, and a reconnecting client then replays duplicates. One
//! writer makes "one published event, one sequence, one entry" a structural
//! property instead of a coincidence.
//!
//! The pump also closes a loss window that no per-session design can close: a
//! session only observes the bus while it is connected, so events published
//! with nobody listening would never be recorded. The pump subscribes at
//! startup and keeps recording, which is what lets a reconnect bridge a gap
//! that happened while the client was away.

use std::sync::Arc;

use quant_engine_api::EngineApp;
use quant_engine_api::events::EngineEvent;
use tokio::sync::broadcast;
use tracing::{debug, warn};

use crate::conversion;
use crate::ws::hub::{FrameBus, SharedJournal};

/// Records events into the journal and fans the numbered frames out.
///
/// Runs until the bus closes (engine shutdown) or the task is aborted.
/// A lagging pump loses events, which is reported in the log; it does not
/// silently pretend the ring is complete.
pub async fn run(
    app: EngineApp,
    journal: SharedJournal,
    frames: Arc<FrameBus>,
    mut shutdown: broadcast::Receiver<()>,
) {
    let mut bus = app.events().subscribe();
    // Continuity state of the journal. `anchor` is the last frame the pump
    // actually recorded; `lost` accumulates events the bus dropped since
    // that frame. A second `Lagged` before the next event therefore reports
    // the same anchor with a larger loss count, which is the only honest
    // description of what happened.
    let mut state = PumpState::default();
    loop {
        tokio::select! {
            event = bus.recv() => {
                match event {
                    Ok(event) => {
                        record_and_publish(&journal, &frames, &mut state, &event);
                    }
                    Err(quant_engine_api::events::BusError::Lagged { skipped }) => {
                        // The ring cannot be made complete retroactively. Record
                        // the hole at the next journal position instead of only
                        // logging it: a client that reconnects must be able to
                        // see that a range is missing.
                        record_gap(&journal, &frames, &mut state, skipped);
                    }
                    Err(quant_engine_api::events::BusError::Closed) => {
                        debug!("event bus closed; journal pump stopping");
                        return;
                    }
                }
            }
            _ = shutdown.recv() => {
                debug!("shutdown signalled; journal pump stopping");
                return;
            }
        }
    }
}

/// Continuity watermark of the journal writer.
#[derive(Debug, Default)]
struct PumpState {
    /// Sequence of the last frame the pump recorded contiguously.
    anchor: u64,
    /// Events the bus dropped since `anchor`.
    lost: u64,
}

/// Turns one bus event into a journaled frame and publishes it.
fn record_and_publish(
    journal: &SharedJournal,
    frames: &FrameBus,
    state: &mut PumpState,
    event: &EngineEvent,
) {
    let Some(body) = crate::ws::session::event_body(event) else {
        return;
    };
    if !is_pushable(event) {
        return;
    }
    let message = journal.push(Some(conversion::now_timestamp()), body);
    // The frame was recorded, so everything before it is contiguous again.
    state.anchor = message.sequence;
    state.lost = 0;
    // A publish with no subscriber just means nobody is watching; the entry is
    // already recorded, so a later reconnect can still replay it.
    let _ = frames.publish(message);
}

/// Records one `Gap` for events the bus dropped.
///
/// The frame is numbered by the journal like any other, so a subscriber that
/// is behind cannot skip it. Repeated calls without an intervening event keep
/// the same `after_sequence` and accumulate `lost_count`.
fn record_gap(journal: &SharedJournal, frames: &FrameBus, state: &mut PumpState, skipped: u64) {
    state.lost = state.lost.saturating_add(skipped);
    let message = journal.push_gap(Some(conversion::now_timestamp()), state.anchor, state.lost);
    warn!(
        skipped,
        gap_sequence = message.sequence,
        after_sequence = state.anchor,
        lost_count = state.lost,
        "journal pump lagged; recorded a gap"
    );
    let _ = frames.publish(message);
}

/// Whether an event belongs in the journal at all.
///
/// Everything the bus carries today is client-visible on some channel, so the
/// filter is a placeholder for the first internal-only event kind. It exists so
/// that adding one does not mean auditing every session.
#[must_use]
pub fn is_pushable(_event: &EngineEvent) -> bool {
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ws::hub::Replay;
    use quant_engine::error::BuildInfo;
    use quant_engine_api::events::LogEvent;
    use quant_proto::v1::events as pb_events;

    fn log_event(message: &str) -> EngineEvent {
        EngineEvent::Log(LogEvent {
            target: "engine".into(),
            level: "info".into(),
            message: message.to_owned(),
            request_id: String::new(),
        })
    }

    #[tokio::test]
    async fn one_event_produces_exactly_one_journal_entry() {
        let journal = SharedJournal::with_capacity(16).unwrap();
        let frames = FrameBus::with_capacity(16);
        let mut rx = frames.subscribe();

        record_and_publish(
            &journal,
            &frames,
            &mut PumpState::default(),
            &log_event("once"),
        );

        assert_eq!(journal.len(), 1, "one event must journal one frame");
        assert_eq!(journal.last_sequence(), 1);
        let frame = rx.try_recv().expect("the frame must be fanned out");
        assert_eq!(frame.sequence, 1);
    }

    #[tokio::test]
    async fn frames_are_numbered_strictly_increasing() {
        let journal = SharedJournal::with_capacity(16).unwrap();
        let frames = FrameBus::with_capacity(16);
        let mut rx = frames.subscribe();

        for i in 0..5 {
            record_and_publish(
                &journal,
                &frames,
                &mut PumpState::default(),
                &log_event(&format!("e{i}")),
            );
        }

        let mut last = 0;
        while let Ok(frame) = rx.try_recv() {
            assert!(frame.sequence > last, "sequences must strictly increase");
            last = frame.sequence;
        }
        assert_eq!(last, 5);
        assert_eq!(journal.len(), 5, "no entry may be duplicated");
    }

    #[tokio::test]
    async fn the_pump_records_events_published_with_no_subscriber() {
        // The gap window: nobody is connected while the engine keeps working.
        // A session-side journal cannot record these; the pump can.
        let app = EngineApp::new(BuildInfo::current());
        let journal = SharedJournal::with_capacity(16).unwrap();
        let frames = Arc::new(FrameBus::with_capacity(16));
        let (shutdown_tx, shutdown_rx) = broadcast::channel(4);

        let pump = tokio::spawn(run(
            app.clone(),
            journal.clone(),
            Arc::clone(&frames),
            shutdown_rx,
        ));

        // Give the pump a chance to subscribe before publishing.
        tokio::task::yield_now().await;
        app.events().log(
            &quant_engine_api::RequestContext::new(None, "test/1.0").expect("valid"),
            "info",
            "t",
            "orphan",
        );
        app.events().log(
            &quant_engine_api::RequestContext::new(None, "test/1.0").expect("valid"),
            "info",
            "t",
            "orphan2",
        );

        // Wait for both to land without depending on a fixed sleep duration.
        for _ in 0..100 {
            if journal.len() >= 2 {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
        assert_eq!(journal.len(), 2, "orphaned events must still be journaled");

        let _ = shutdown_tx.send(());
        let _ = pump.await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn a_real_lagged_pump_writes_a_gap_before_resuming() {
        // G-01 at the real pump boundary: a current-thread runtime cannot run
        // the pump while this loop publishes, so a flood larger than the bus
        // capacity forces the `Lagged` branch instead of a mock calling it.
        let app = EngineApp::new(BuildInfo::current());
        let journal = SharedJournal::with_capacity(4096).unwrap();
        let frames = Arc::new(FrameBus::with_capacity(4096));
        let (shutdown_tx, shutdown_rx) = broadcast::channel(4);
        let pump = tokio::spawn(run(
            app.clone(),
            journal.clone(),
            Arc::clone(&frames),
            shutdown_rx,
        ));
        tokio::task::yield_now().await;

        let context =
            quant_engine_api::RequestContext::new(None, "test/1.0").expect("valid context");
        for i in 0..3_000 {
            app.events()
                .log(&context, "info", "test", &format!("flood-{i}"));
        }

        let mut gap = None;
        for _ in 0..500 {
            if let Replay::Messages { messages, .. } =
                journal.replay_after(0, &journal.epoch(), |_| true)
            {
                if let Some(message) = messages.iter().find(|message| {
                    matches!(message.body, Some(pb_events::server_message::Body::Gap(_)))
                }) {
                    gap = Some(message.clone());
                    break;
                }
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }

        let gap = gap.expect("a real Lagged must journal a Gap");
        assert!(
            gap.sequence > 0,
            "G-01: the Gap occupies a journal position"
        );
        let (after_sequence, lost_count) = gap_fields(&gap);
        assert!(
            lost_count > 0,
            "the recorded hole must say how much was lost"
        );
        assert!(
            after_sequence < gap.sequence,
            "G-03: the anchor precedes the Gap frame itself"
        );

        let _ = shutdown_tx.send(());
        let _ = pump.await;
    }

    #[test]
    fn a_lagged_pump_records_a_numbered_gap_instead_of_only_logging_it() {
        let journal = SharedJournal::with_capacity(16).unwrap();
        let frames = FrameBus::with_capacity(16);
        let mut rx = frames.subscribe();
        let mut state = PumpState::default();

        record_and_publish(&journal, &frames, &mut state, &log_event("before-the-hole"));
        record_gap(&journal, &frames, &mut state, 3);

        let before = rx.try_recv().expect("event before the hole");
        let gap = rx.try_recv().expect("the gap must be published");
        assert_eq!(before.sequence, 1);
        assert_eq!(gap.sequence, 2, "G-01: a gap gets a positive sequence");
        match gap.body.expect("a body") {
            pb_events::server_message::Body::Gap(gap) => {
                assert_eq!(gap.after_sequence, 1, "anchor is the last recorded frame");
                assert_eq!(gap.lost_count, 3);
            }
            other => panic!("expected a Gap, got {other:?}"),
        }
        assert_eq!(journal.len(), 2, "the gap is recorded, not just logged");
    }

    #[test]
    fn consecutive_lags_share_the_anchor_and_accumulate_the_loss() {
        let journal = SharedJournal::with_capacity(16).unwrap();
        let frames = FrameBus::with_capacity(16);
        let mut rx = frames.subscribe();
        let mut state = PumpState::default();

        record_gap(&journal, &frames, &mut state, 3);
        record_gap(&journal, &frames, &mut state, 4);
        record_and_publish(&journal, &frames, &mut state, &log_event("after"));

        let first = rx.try_recv().expect("first gap");
        let second = rx.try_recv().expect("second gap");
        let next = rx.try_recv().expect("event after the gaps");
        assert_eq!(first.sequence, 1);
        assert_eq!(second.sequence, 2);
        assert_eq!(next.sequence, 3);
        assert!(
            first.sequence < next.sequence,
            "G-03: gap precedes the next event"
        );

        let (first_after, first_lost) = gap_fields(&first);
        let (second_after, second_lost) = gap_fields(&second);
        assert_eq!(first_after, 0);
        assert_eq!(
            second_after, first_after,
            "G-04: a second lag before any event keeps the same anchor"
        );
        assert_eq!(first_lost, 3);
        assert_eq!(
            second_lost, 7,
            "loss counts accumulate while the hole grows"
        );
    }

    fn gap_fields(message: &pb_events::ServerMessage) -> (u64, u64) {
        match message.body.as_ref().expect("a body") {
            pb_events::server_message::Body::Gap(gap) => (gap.after_sequence, gap.lost_count),
            other => panic!("expected a Gap, got {other:?}"),
        }
    }
}
