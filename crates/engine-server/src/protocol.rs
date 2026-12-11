//! Classification of the server-to-client frame vocabulary.
//!
//! The WebSocket push transport and the gRPC control plane share one protocol
//! crate. gRPC never carries a `ServerMessage` (its methods are unary request/
//! response), so there is exactly one place where a `ServerMessage` body is
//! classified. Keeping it here, outside the WebSocket module, makes that a
//! property of the crate rather than of one transport.
//!
//! The `match` below is deliberately exhaustive with no wildcard arm: adding a
//! new `oneof body` variant is a compile error until it has been classified.
//! That is what stops a future control frame from being silently treated as a
//! business event in one transport and not the other.

use quant_proto::v1::events::{ServerMessage, server_message::Body};

/// What a frame is, independent of which channel it belongs to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FrameKind {
    /// Connection-private protocol frame. Carries no journal position and must
    /// never advance a client's business watermark.
    Control,
    /// A recorded hole in the journal. Carries a positive journal position but
    /// describes lost history rather than an applicable event.
    Gap,
    /// A journaled event addressed to one or more channels.
    Event,
}

/// Classifies a frame body.
///
/// `Gap` is intentionally not `Control`: it has a positive journal sequence
/// and can be replayed. It is also not an ordinary event: delivery filters
/// must pass it unconditionally and clients must not apply it as data.
#[must_use]
pub fn classify_body(body: &Body) -> FrameKind {
    match body {
        Body::Welcome(_)
        | Body::Error(_)
        | Body::Pong(_)
        | Body::Ack(_)
        | Body::GoingAway(_)
        | Body::ReplayComplete(_) => FrameKind::Control,
        Body::Gap(_) => FrameKind::Gap,
        Body::Log(_) | Body::MarketTick(_) | Body::OrderStatus(_) | Body::Health(_) => {
            FrameKind::Event
        }
    }
}

/// Classifies a whole message; `None` when the body is missing.
#[must_use]
pub fn classify(message: &ServerMessage) -> Option<FrameKind> {
    message.body.as_ref().map(classify_body)
}

/// Whether the frame is a connection-private control frame.
#[must_use]
pub fn is_control(message: &ServerMessage) -> bool {
    classify(message) == Some(FrameKind::Control)
}

/// Whether the frame records a hole in the journal.
#[must_use]
pub fn is_gap(message: &ServerMessage) -> bool {
    classify(message) == Some(FrameKind::Gap)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn message(body: Body) -> ServerMessage {
        ServerMessage {
            sequence: 1,
            at: None,
            request_id: String::new(),
            body: Some(body),
        }
    }

    #[test]
    fn every_control_frame_is_classified_as_control() {
        let bodies = [
            Body::Welcome(quant_proto::v1::events::Welcome::default()),
            Body::Error(quant_proto::v1::common::ErrorDetail::default()),
            Body::Pong(quant_proto::v1::events::Pong::default()),
            Body::Ack(quant_proto::v1::common::Ack::default()),
            Body::GoingAway(quant_proto::v1::events::GoingAway::default()),
            Body::ReplayComplete(quant_proto::v1::events::ReplayComplete::default()),
        ];
        for body in bodies {
            let message = message(body);
            assert_eq!(classify(&message), Some(FrameKind::Control));
            assert!(is_control(&message));
            assert!(!is_gap(&message));
        }
    }

    #[test]
    fn gap_is_its_own_kind_not_a_control_or_an_event() {
        let message = message(Body::Gap(quant_proto::v1::events::Gap {
            after_sequence: 4,
            lost_count: 2,
        }));
        assert_eq!(classify(&message), Some(FrameKind::Gap));
        assert!(is_gap(&message));
        assert!(!is_control(&message));
    }

    #[test]
    fn business_frames_are_events() {
        let message = message(Body::Health(Default::default()));
        assert_eq!(classify(&message), Some(FrameKind::Event));
        assert!(!is_control(&message));
        assert!(!is_gap(&message));
    }

    #[test]
    fn a_message_without_a_body_is_unclassified() {
        let message = ServerMessage {
            sequence: 0,
            at: None,
            request_id: String::new(),
            body: None,
        };
        assert_eq!(classify(&message), None);
        assert!(!is_control(&message));
        assert!(!is_gap(&message));
    }
}
