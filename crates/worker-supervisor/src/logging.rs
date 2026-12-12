//! Bounded, non-blocking log events for a supervised worker.
//!
//! A worker's stdout carries both lifecycle messages and ordinary logs, and its
//! stderr is ordinary log text only. The lifecycle coordinator must never wait
//! for a log consumer: if nobody reads the bounded queue, log lines are dropped
//! and counted while the operating-system pipes keep being drained.
//!
//! The queue is deliberately one shared, bounded channel for both streams. A
//! noisy stderr can therefore consume all slots and a quiet stdout gets none;
//! the bound is global, not a per-stream guarantee. That is the tradeoff that
//! keeps total memory predictable without a second consumer API.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;

use tokio::sync::mpsc;
use tokio::sync::mpsc::error::TrySendError;

/// Maximum number of log events buffered for an unread consumer.
pub const LOG_QUEUE_CAPACITY: usize = 256;

/// Maximum UTF-8 bytes of text carried by one log event.
///
/// The protocol line limit is larger; a line that fits the protocol can still
/// be truncated to this bound before it reaches a consumer.
pub const MAX_LOG_TEXT_BYTES: usize = 1024;

/// Maximum bytes of diagnostic detail for one failed reader.
pub const MAX_READER_DETAIL_BYTES: usize = 200;

/// Which operating-system pipe produced a log event.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LogStream {
    /// The worker's protocol stdout pipe.
    Stdout,
    /// The worker's stderr pipe.
    Stderr,
}

impl LogStream {
    /// Short stable name used in diagnostics.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Stdout => "stdout",
            Self::Stderr => "stderr",
        }
    }
}

/// Why a log event was produced.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LogKind {
    /// One ordinary line. Its text may itself be truncated; see LogEvent::truncated.
    Line,
    /// A line over the protocol line bound; only its size is reported.
    Truncated,
    /// The reader stopped because reading the pipe failed.
    ReaderError,
    /// The reader observed end of file.
    Eof,
}

/// One bounded log event.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LogEvent {
    /// Pipe that produced the event.
    pub stream: LogStream,
    /// Event category.
    pub kind: LogKind,
    /// Monotonic time at which the reader observed the event.
    pub at: Instant,
    /// Bounded text (empty for Truncated and Eof).
    pub text: String,
    /// Original line bytes, including the newline when one was consumed.
    pub bytes: u64,
    /// Whether text was shortened by MAX_LOG_TEXT_BYTES.
    pub truncated: bool,
    /// Total events dropped by this supervisor before this event was queued.
    pub dropped_before: u64,
}

/// Observable state of one pipe reader.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReaderStatus {
    /// The reader is still draining its pipe.
    Running,
    /// End of file was observed; this is a normal close, not a task abort.
    Eof,
    /// Reading failed, or a protocol failure made the reader stop.
    Failed(String),
    /// The supervisor closed the lifecycle channel before the reader reached EOF.
    Stopped,
    /// The reader task was aborted after a bounded settle timeout.
    Cancelled,
}

/// One consistent snapshot of log and reader diagnostics.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WorkerLogStats {
    /// Reader state for stdout.
    pub stdout_reader: ReaderStatus,
    /// Reader state for stderr.
    pub stderr_reader: ReaderStatus,
    /// Complete stdout lines observed, including truncated and dropped lines.
    pub stdout_lines: u64,
    /// Complete stderr lines observed, including truncated and dropped lines.
    pub stderr_lines: u64,
    /// Bytes consumed from stdout, including newlines.
    pub stdout_bytes: u64,
    /// Bytes consumed from stderr, including newlines.
    pub stderr_bytes: u64,
    /// Lines over the protocol bound.
    pub truncated_lines: u64,
    /// Events not queued because the bounded queue was full.
    pub dropped_overflow: u64,
    /// Events not queued because the consumer dropped its receiver.
    pub dropped_closed: u64,
}

impl WorkerLogStats {
    /// Total events dropped for either reason.
    #[must_use]
    pub fn dropped(&self) -> u64 {
        self.dropped_overflow.saturating_add(self.dropped_closed)
    }
}

/// Shared diagnostics behind one supervisor.
pub(crate) struct LogStatus {
    readers: Mutex<(ReaderStatus, ReaderStatus)>,
    stdout_lines: AtomicU64,
    stderr_lines: AtomicU64,
    stdout_bytes: AtomicU64,
    stderr_bytes: AtomicU64,
    truncated_lines: AtomicU64,
    dropped_overflow: AtomicU64,
    dropped_closed: AtomicU64,
}

impl LogStatus {
    fn new() -> Self {
        Self {
            readers: Mutex::new((ReaderStatus::Running, ReaderStatus::Running)),
            stdout_lines: AtomicU64::new(0),
            stderr_lines: AtomicU64::new(0),
            stdout_bytes: AtomicU64::new(0),
            stderr_bytes: AtomicU64::new(0),
            truncated_lines: AtomicU64::new(0),
            dropped_overflow: AtomicU64::new(0),
            dropped_closed: AtomicU64::new(0),
        }
    }

    /// Snapshot of all diagnostics.
    pub(crate) fn snapshot(&self) -> WorkerLogStats {
        let (stdout_reader, stderr_reader) = match self.readers.lock() {
            Ok(readers) => readers.clone(),
            Err(_) => (
                ReaderStatus::Failed("reader status lock poisoned".to_owned()),
                ReaderStatus::Failed("reader status lock poisoned".to_owned()),
            ),
        };
        WorkerLogStats {
            stdout_reader,
            stderr_reader,
            stdout_lines: self.stdout_lines.load(Ordering::Relaxed),
            stderr_lines: self.stderr_lines.load(Ordering::Relaxed),
            stdout_bytes: self.stdout_bytes.load(Ordering::Relaxed),
            stderr_bytes: self.stderr_bytes.load(Ordering::Relaxed),
            truncated_lines: self.truncated_lines.load(Ordering::Relaxed),
            dropped_overflow: self.dropped_overflow.load(Ordering::Relaxed),
            dropped_closed: self.dropped_closed.load(Ordering::Relaxed),
        }
    }

    fn set_reader(&self, stream: LogStream, status: ReaderStatus) {
        if let Ok(mut readers) = self.readers.lock() {
            match stream {
                LogStream::Stdout => readers.0 = status,
                LogStream::Stderr => readers.1 = status,
            }
        }
    }

    fn dropped(&self) -> u64 {
        self.dropped_overflow
            .load(Ordering::Relaxed)
            .saturating_add(self.dropped_closed.load(Ordering::Relaxed))
    }
}

/// Writer half of the bounded log queue, cloned by both pipe readers.
#[derive(Clone)]
pub(crate) struct LogSink {
    events: mpsc::Sender<LogEvent>,
    status: Arc<LogStatus>,
}

impl LogSink {
    /// Creates the single bounded queue and its shared diagnostics.
    pub(crate) fn new() -> (Self, mpsc::Receiver<LogEvent>, Arc<LogStatus>) {
        let (events, receiver) = mpsc::channel(LOG_QUEUE_CAPACITY);
        let status = Arc::new(LogStatus::new());
        (
            Self {
                events,
                status: Arc::clone(&status),
            },
            receiver,
            status,
        )
    }

    /// Records and queues one stdout protocol log line.
    pub(crate) fn stdout_line(&self, bytes: u64, text: &str) {
        self.status.stdout_lines.fetch_add(1, Ordering::Relaxed);
        self.status.stdout_bytes.fetch_add(bytes, Ordering::Relaxed);
        self.emit_text(LogStream::Stdout, LogKind::Line, bytes, text);
    }

    /// Records one stdout line that exceeded the protocol bound.
    pub(crate) fn stdout_truncated(&self, bytes: u64) {
        self.status.stdout_lines.fetch_add(1, Ordering::Relaxed);
        self.status.stdout_bytes.fetch_add(bytes, Ordering::Relaxed);
        self.status.truncated_lines.fetch_add(1, Ordering::Relaxed);
        self.emit_text(LogStream::Stdout, LogKind::Truncated, bytes, "");
    }

    /// Records and queues one stderr line.
    ///
    /// `truncated` reports that the caller already shortened the text, so the
    /// event stays observable even though its length is now within the bound.
    pub(crate) fn stderr_line(&self, bytes: u64, text: &str, truncated: bool) {
        self.status.stderr_lines.fetch_add(1, Ordering::Relaxed);
        self.status.stderr_bytes.fetch_add(bytes, Ordering::Relaxed);
        self.emit_text_with(LogStream::Stderr, LogKind::Line, bytes, text, truncated);
    }

    /// Records one stderr line that exceeded the protocol bound.
    pub(crate) fn stderr_truncated(&self, bytes: u64) {
        self.status.stderr_lines.fetch_add(1, Ordering::Relaxed);
        self.status.stderr_bytes.fetch_add(bytes, Ordering::Relaxed);
        self.status.truncated_lines.fetch_add(1, Ordering::Relaxed);
        self.emit_text(LogStream::Stderr, LogKind::Truncated, bytes, "");
    }

    /// Records normal end of file for one stream.
    pub(crate) fn reader_eof(&self, stream: LogStream) {
        self.status.set_reader(stream, ReaderStatus::Eof);
        self.emit_simple(stream, LogKind::Eof, 0, "");
    }

    /// Records a read or protocol failure and an observable diagnostic event.
    pub(crate) fn reader_failed(&self, stream: LogStream, detail: &str) {
        let detail = truncate_chars(detail, MAX_READER_DETAIL_BYTES);
        self.status
            .set_reader(stream, ReaderStatus::Failed(detail.to_owned()));
        self.emit_text(stream, LogKind::ReaderError, 0, detail);
    }

    /// Records that the supervisor closed the control channel first.
    pub(crate) fn reader_stopped(&self, stream: LogStream) {
        self.status.set_reader(stream, ReaderStatus::Stopped);
    }

    /// Records that the reader task had to be aborted.
    pub(crate) fn reader_cancelled(&self, stream: LogStream) {
        self.status.set_reader(stream, ReaderStatus::Cancelled);
    }

    fn emit_text(&self, stream: LogStream, kind: LogKind, bytes: u64, text: &str) {
        self.emit_text_with(stream, kind, bytes, text, false);
    }

    fn emit_text_with(
        &self,
        stream: LogStream,
        kind: LogKind,
        bytes: u64,
        text: &str,
        already_truncated: bool,
    ) {
        let (text, shortened_here) = bounded_text(text);
        let event = LogEvent {
            stream,
            kind,
            at: Instant::now(),
            text,
            bytes,
            truncated: already_truncated || shortened_here,
            dropped_before: self.status.dropped(),
        };
        self.send(event);
    }

    fn emit_simple(&self, stream: LogStream, kind: LogKind, bytes: u64, text: &str) {
        let event = LogEvent {
            stream,
            kind,
            at: Instant::now(),
            text: text.to_owned(),
            bytes,
            truncated: false,
            dropped_before: self.status.dropped(),
        };
        self.send(event);
    }

    fn send(&self, event: LogEvent) {
        match self.events.try_send(event) {
            Ok(()) => {}
            Err(TrySendError::Full(_)) => {
                self.status.dropped_overflow.fetch_add(1, Ordering::Relaxed);
            }
            Err(TrySendError::Closed(_)) => {
                self.status.dropped_closed.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}

/// Converts arbitrary pipe bytes to bounded, lossy UTF-8 text.
/// Converts arbitrary pipe bytes to bounded, lossy UTF-8 text.
///
/// The flag reports that the line was longer than MAX_LOG_TEXT_BYTES and was
/// shortened, so the loss cannot be mistaken for the worker's original text.
pub(crate) fn bounded_line_text(line: &[u8]) -> (String, bool) {
    let text = String::from_utf8_lossy(line);
    let text = text.trim_end_matches('\r');
    let truncated = text.len() > MAX_LOG_TEXT_BYTES;
    (
        truncate_chars(text, MAX_LOG_TEXT_BYTES).to_owned(),
        truncated,
    )
}

fn bounded_text(text: &str) -> (String, bool) {
    let truncated = text.len() > MAX_LOG_TEXT_BYTES;
    (
        truncate_chars(text, MAX_LOG_TEXT_BYTES).to_owned(),
        truncated,
    )
}

/// Cuts a string at a UTF-8 character boundary no later than max bytes.
pub(crate) fn truncate_chars(text: &str, max: usize) -> &str {
    if text.len() <= max {
        return text;
    }
    let mut end = max;
    while end > 0 && !text.is_char_boundary(end) {
        end -= 1;
    }
    &text[..end]
}

#[cfg(test)]
mod tests {
    use super::{
        LOG_QUEUE_CAPACITY, LogSink, MAX_LOG_TEXT_BYTES, bounded_line_text, bounded_text,
        truncate_chars,
    };

    #[test]
    fn truncation_respects_character_boundaries() {
        let shortened = truncate_chars("ab\u{00e9}cd", 3);
        assert_eq!(shortened, "ab");
        assert_eq!(truncate_chars("abc", 10), "abc");
    }

    #[test]
    fn try_send_accounts_for_overflow_and_a_closed_consumer() {
        let (sink, receiver, status) = LogSink::new();
        for _ in 0..LOG_QUEUE_CAPACITY {
            sink.stdout_line(1, "line");
        }
        let full = status.snapshot();
        assert_eq!(full.dropped_overflow, 0, "{full:?}");
        assert_eq!(full.dropped_closed, 0, "{full:?}");
        assert_eq!(full.stdout_lines, LOG_QUEUE_CAPACITY as u64, "{full:?}");

        for _ in 0..7 {
            sink.stdout_line(1, "line");
        }
        let overflowed = status.snapshot();
        assert_eq!(overflowed.dropped_overflow, 7, "{overflowed:?}");
        assert_eq!(overflowed.dropped_closed, 0, "{overflowed:?}");
        assert_eq!(
            overflowed.stdout_lines,
            LOG_QUEUE_CAPACITY as u64 + 7,
            "{overflowed:?}"
        );

        drop(receiver);
        sink.stdout_line(1, "line");
        let closed = status.snapshot();
        assert_eq!(closed.dropped_overflow, 7, "{closed:?}");
        assert_eq!(closed.dropped_closed, 1, "{closed:?}");
        assert_eq!(
            closed.stdout_lines,
            LOG_QUEUE_CAPACITY as u64 + 8,
            "{closed:?}"
        );
    }

    #[test]
    fn bounded_text_reports_truncation() {
        let (text, truncated) = bounded_text(&"x".repeat(MAX_LOG_TEXT_BYTES + 1));
        assert!(truncated);
        assert_eq!(text.len(), MAX_LOG_TEXT_BYTES);
    }

    #[test]
    fn bounded_line_text_reports_its_own_truncation() {
        let (text, truncated) = bounded_line_text(&"x".repeat(MAX_LOG_TEXT_BYTES + 1).into_bytes());
        assert!(truncated);
        assert_eq!(text.len(), MAX_LOG_TEXT_BYTES);

        let (text, truncated) = bounded_line_text(b"short line");
        assert!(!truncated);
        assert_eq!(text, "short line");
    }
}
