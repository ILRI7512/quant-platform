//! Frame encoding for the WebSocket channel.
//!
//! One protobuf message per binary frame, no length prefix. Keeping the
//! encoding in one place means the framing rule is stated once and the
//! session loop never has to think about bytes.

use prost::Message;
use quant_proto::v1::events as pb_events;

/// Error produced while turning a frame into a message or back.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CodecError {
    /// The frame was not valid protobuf for the expected message type.
    Decode(String),
    /// The frame exceeded the configured size limit.
    TooLarge {
        /// Size of the offending frame.
        size: usize,
        /// Configured limit.
        limit: usize,
    },
}

impl std::fmt::Display for CodecError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Decode(detail) => write!(f, "cannot decode frame: {detail}"),
            Self::TooLarge { size, limit } => {
                write!(f, "frame of {size} bytes exceeds the {limit} byte limit")
            }
        }
    }
}

impl std::error::Error for CodecError {}

/// Encodes a server message into a binary frame.
///
/// # Errors
///
/// Returns [`CodecError::TooLarge`] when the encoded message would exceed
/// `limit`, so an oversized payload is rejected by the sender rather than by
/// the peer's transport.
pub fn encode(message: &pb_events::ServerMessage, limit: usize) -> Result<Vec<u8>, CodecError> {
    let bytes = message.encode_to_vec();
    if bytes.len() > limit {
        return Err(CodecError::TooLarge {
            size: bytes.len(),
            limit,
        });
    }
    Ok(bytes)
}

/// Decodes a binary frame into a client message.
///
/// # Errors
///
/// Returns [`CodecError::TooLarge`] for oversized input and
/// [`CodecError::Decode`] for malformed protobuf.
pub fn decode(bytes: &[u8], limit: usize) -> Result<pb_events::ClientMessage, CodecError> {
    if bytes.len() > limit {
        return Err(CodecError::TooLarge {
            size: bytes.len(),
            limit,
        });
    }
    pb_events::ClientMessage::decode(bytes).map_err(|err| CodecError::Decode(err.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn welcome() -> pb_events::ServerMessage {
        pb_events::ServerMessage {
            sequence: 7,
            at: None,
            request_id: "r1".into(),
            body: Some(pb_events::server_message::Body::Welcome(
                pb_events::Welcome {
                    client: "test/1.0".into(),
                    protocol: None,
                    channels: vec![pb_events::Channel::Health as i32],
                    connection_id: "c1".into(),
                    resync_required: false,
                    replayed_from: 0,
                    epoch: "test-epoch".into(),
                    first_available_sequence: 1,
                    history_complete: true,
                    features: None,
                },
            )),
        }
    }

    #[test]
    fn server_messages_round_trip_through_a_frame() {
        let encoded = encode(&welcome(), 1024).expect("must encode");
        let decoded = pb_events::ServerMessage::decode(encoded.as_slice()).expect("must decode");
        assert_eq!(decoded.sequence, 7);
        assert!(decoded.body.is_some());
    }

    #[test]
    fn client_messages_round_trip_through_a_frame() {
        let message = pb_events::ClientMessage {
            request_id: "ping-1".into(),
            body: Some(pb_events::client_message::Body::Ping(pb_events::Ping {})),
        };
        let bytes = message.encode_to_vec();
        let decoded = decode(&bytes, 1024).expect("must decode");
        assert_eq!(decoded.request_id, "ping-1");
    }

    #[test]
    fn oversized_frames_are_rejected_before_decoding() {
        let error = decode(&[0u8; 32], 8).expect_err("must reject");
        assert_eq!(error, CodecError::TooLarge { size: 32, limit: 8 });
    }

    #[test]
    fn oversized_output_is_rejected_before_sending() {
        let error = encode(&welcome(), 4).expect_err("must reject");
        assert!(matches!(error, CodecError::TooLarge { .. }));
    }

    #[test]
    fn malformed_frames_report_a_decode_error() {
        // Field 1 declared as varint but carrying a truncated value.
        let error = decode(&[0x08, 0xFF], 16).expect_err("must reject");
        assert!(matches!(error, CodecError::Decode(_)));
    }
}
