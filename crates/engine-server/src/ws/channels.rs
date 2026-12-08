//! Channel selection and event filtering.
//!
//! A client subscribes to a set of [`Channel`]s; the server maps every
//! [`EngineEvent`] onto the channel it belongs to and drops what the client did
//! not ask for. Keeping the mapping here means the session loop never grows a
//! second `match` over event kinds.

use std::collections::BTreeSet;

use quant_engine_api::events::EngineEvent;
use quant_proto::v1::events as pb_events;

/// Channels granted when a client asks for nothing.
///
/// A quiet default: health and lifecycle are cheap and let a client show
/// status immediately, while log and market traffic is opt-in.
pub fn default_channels() -> BTreeSet<i32> {
    BTreeSet::from([
        pb_events::Channel::Health as i32,
        pb_events::Channel::System as i32,
    ])
}

/// Every channel the server understands.
pub fn all_channels() -> BTreeSet<i32> {
    BTreeSet::from([
        pb_events::Channel::Health as i32,
        pb_events::Channel::Log as i32,
        pb_events::Channel::Market as i32,
        pb_events::Channel::Orders as i32,
        pb_events::Channel::System as i32,
    ])
}

/// Normalises a requested channel list.
///
/// Unknown enum values are dropped rather than rejected: a newer client
/// asking for a channel this server does not implement should still connect.
/// An empty result falls back to [`default_channels`].
#[must_use]
pub fn normalize(requested: &[i32]) -> BTreeSet<i32> {
    let known = all_channels();
    let accepted: BTreeSet<i32> = requested
        .iter()
        .copied()
        .filter(|value| known.contains(value))
        .collect();
    if accepted.is_empty() {
        default_channels()
    } else {
        accepted
    }
}

/// Channel an engine event is delivered on.
///
/// An unrecognised variant is delivered on the system channel rather than
/// dropped: [`EngineEvent`] is `#[non_exhaustive]`, so a newer producer may emit
/// a kind this build was not compiled against, and silently discarding it would
/// turn a version skew into missing telemetry with no trace. A client that does
/// not understand the payload ignores it; one that does gets the event.
#[must_use]
pub fn channel_of(event: &EngineEvent) -> i32 {
    match event {
        EngineEvent::Log(_) => pb_events::Channel::Log as i32,
        EngineEvent::Health(_) => pb_events::Channel::Health as i32,
        EngineEvent::Lifecycle(_) => pb_events::Channel::System as i32,
        _ => pb_events::Channel::System as i32,
    }
}

/// Whether an event should be delivered to a subscriber.
#[must_use]
pub fn accepts(subscribed: &BTreeSet<i32>, event: &EngineEvent) -> bool {
    subscribed.contains(&channel_of(event))
}

#[cfg(test)]
mod tests {
    use super::*;
    use quant_engine_api::events::{LifecycleEvent, LogEvent};

    fn log_event() -> EngineEvent {
        EngineEvent::Log(LogEvent {
            target: "engine".into(),
            level: "info".into(),
            message: "hello".into(),
            request_id: String::new(),
        })
    }

    #[test]
    fn an_empty_request_falls_back_to_the_quiet_default() {
        let channels = normalize(&[]);
        assert!(channels.contains(&(pb_events::Channel::Health as i32)));
        assert!(channels.contains(&(pb_events::Channel::System as i32)));
        assert!(!channels.contains(&(pb_events::Channel::Log as i32)));
    }

    #[test]
    fn unknown_channels_are_dropped() {
        let channels = normalize(&[
            pb_events::Channel::Log as i32,
            9_999,
            pb_events::Channel::Unspecified as i32,
        ]);
        assert_eq!(channels.len(), 1);
        assert!(channels.contains(&(pb_events::Channel::Log as i32)));
    }

    #[test]
    fn a_request_of_only_unknown_channels_still_falls_back() {
        let channels = normalize(&[9_999]);
        assert!(channels.contains(&(pb_events::Channel::Health as i32)));
    }

    #[test]
    fn events_map_to_their_channel() {
        assert_eq!(channel_of(&log_event()), pb_events::Channel::Log as i32);
        assert_eq!(
            channel_of(&EngineEvent::Lifecycle(LifecycleEvent {
                phase: "ready".into(),
                detail: String::new(),
            })),
            pb_events::Channel::System as i32
        );
    }

    #[test]
    fn unsubscribed_events_are_filtered_out() {
        let subscribed = BTreeSet::from([pb_events::Channel::System as i32]);
        assert!(!accepts(&subscribed, &log_event()));
        assert!(accepts(
            &subscribed,
            &EngineEvent::Lifecycle(LifecycleEvent {
                phase: "ready".into(),
                detail: String::new(),
            })
        ));
    }
}
