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
    loop {
        tokio::select! {
            event = bus.recv() => {
                match event {
                    Ok(event) => record_and_publish(&journal, &frames, &event),
                    Err(quant_engine_api::events::BusError::Lagged { skipped }) => {
                        // The ring cannot be made complete retroactively; the
                        // honest response is to say so and let detection happen
                        // rather than papering over the gap.
                        warn!(skipped, "journal pump lagged; replay window has a hole");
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

/// Turns one bus event into a journaled frame and publishes it.
fn record_and_publish(
    journal: &SharedJournal,
    frames: &FrameBus,
    event: &EngineEvent,
) {
    let Some(body) = crate::ws::session::event_body(event) else {
        return;
    };
    if !is_pushable(event) {
        return;
    }
    let message = journal.push(Some(conversion::now_timestamp()), body);
    // A publish with no subscriber just means nobody is watching; the entry is
    // already recorded, so a later reconnect can still replay it.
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
    use quant_engine::error::BuildInfo;
    use quant_engine_api::events::LogEvent;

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
        let journal = SharedJournal::with_capacity(16);
        let frames = FrameBus::with_capacity(16);
        let mut rx = frames.subscribe();

        record_and_publish(&journal, &frames, &log_event("once"));

        assert_eq!(journal.len(), 1, "one event must journal one frame");
        assert_eq!(journal.last_sequence(), 1);
        let frame = rx.try_recv().expect("the frame must be fanned out");
        assert_eq!(frame.sequence, 1);
    }

    #[tokio::test]
    async fn frames_are_numbered_strictly_increasing() {
        let journal = SharedJournal::with_capacity(16);
        let frames = FrameBus::with_capacity(16);
        let mut rx = frames.subscribe();

        for i in 0..5 {
            record_and_publish(&journal, &frames, &log_event(&format!("e{i}")));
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
        let journal = SharedJournal::with_capacity(16);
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
        app.events()
            .log(&quant_engine_api::RequestContext::new(None, "test/1.0").expect("valid"), "info", "t", "orphan");
        app.events()
            .log(&quant_engine_api::RequestContext::new(None, "test/1.0").expect("valid"), "info", "t", "orphan2");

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
}
