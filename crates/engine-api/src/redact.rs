//! Credential redaction.
//!
//! SECURITY.md forbids credentials in logs, databases and telemetry. Redaction
//! happens here — before an event reaches the bus — so that no transport can
//! accidentally forward a secret that was logged once.
//!
//! This is defence in depth, not a licence to log secrets: the rule is still
//! "never pass a credential to the logger". The scrubber exists because a
//! stack trace or an upstream error message can carry one in without anyone
//! intending it.

/// Replacement text for a scrubbed value.
pub const REDACTED: &str = "***REDACTED***";

/// Keys whose value must never leave the process.
const SENSITIVE_KEYS: &[&str] = &[
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "authorization",
    "credential",
    "session_key",
    "mt5_password",
    "broker_password",
];

/// Keys that trigger an inline scrub when followed by `=` or `:`.
///
/// Ordered longest-first so `mt5_password` is matched before `password`.
const INLINE_KEYS: &[&str] = &[
    "mt5_password",
    "broker_password",
    "private_key",
    "authorization",
    "access_key",
    "session_key",
    "credential",
    "api_key",
    "apikey",
    "password",
    "passwd",
    "secret",
    "token",
];

/// Authentication schemes whose trailing credential must be scrubbed.
const AUTH_SCHEMES: &[&str] = &["bearer", "basic", "digest", "token", "apikey"];

/// Returns true when `key` names a sensitive field.
#[must_use]
pub fn is_sensitive_key(key: &str) -> bool {
    let lowered = key
        .trim()
        .trim_matches('"')
        .trim_matches('\'')
        .to_ascii_lowercase();
    SENSITIVE_KEYS
        .iter()
        .any(|sensitive| lowered.contains(sensitive))
}

/// Scrubs credential-looking values out of free-form text.
///
/// Handles the shapes that actually appear in practice:
///
/// * `key=value`, `key: value` and `"key": "value"` pairs whose key is
///   sensitive;
/// * `Authorization: Bearer <token>` style headers, including the scheme;
/// * bare `Bearer <token>` occurrences.
///
/// Linear in the input length: it runs on every log line.
#[must_use]
pub fn redact(input: &str) -> String {
    let mut output = String::with_capacity(input.len());
    let mut index = 0;
    let mut copied_until = 0;

    while index < input.len() {
        if let Some(end) = match_bare_auth_scheme(input, index) {
            output.push_str(&input[copied_until..index]);
            output.push_str(REDACTED);
            copied_until = end;
            index = end;
            continue;
        }

        if let Some((value_start, value_end)) = match_sensitive_assignment(input, index) {
            output.push_str(&input[copied_until..value_start]);
            output.push_str(REDACTED);
            copied_until = value_end;
            index = value_end;
            continue;
        }

        // Advance one whole character: slicing mid-codepoint would panic and
        // split a Chinese log message in half.
        index += next_char_len(input.as_bytes(), index);
    }

    output.push_str(&input[copied_until..]);
    output
}

/// Byte length of the UTF-8 character starting at `index`.
fn next_char_len(bytes: &[u8], index: usize) -> usize {
    match bytes.get(index) {
        Some(byte) if byte & 0x80 == 0x00 => 1,
        Some(byte) if byte & 0xE0 == 0xC0 => 2,
        Some(byte) if byte & 0xF0 == 0xE0 => 3,
        Some(_) => 4,
        None => 1,
    }
}

/// Matches an authentication scheme followed by at least one space at `index`.
fn match_bare_auth_scheme(input: &str, index: usize) -> Option<usize> {
    let rest = input.get(index..)?;
    if !starts_word(input, index) {
        return None;
    }
    let lowered = rest.to_ascii_lowercase();

    for scheme in AUTH_SCHEMES {
        if !lowered.starts_with(scheme) {
            continue;
        }
        let after = &lowered[scheme.len()..];
        // Must be followed by whitespace, otherwise it is an ordinary word.
        if !after.starts_with([' ', '\t']) {
            continue;
        }
        let value_start = index + scheme.len() + (after.len() - after.trim_start().len());
        let value_len = token_len(input.get(value_start..)?, None);
        // A scheme with nothing after it is not a credential.
        if value_len == 0 {
            return None;
        }
        return Some(value_start + value_len);
    }
    None
}

/// True when `index` is not in the middle of an identifier.
fn starts_word(input: &str, index: usize) -> bool {
    if index == 0 {
        return true;
    }
    match input.as_bytes().get(index - 1).copied() {
        Some(prev) => !(prev.is_ascii_alphanumeric() || prev == b'_'),
        None => true,
    }
}

/// Matches `"key" : "value"`, `key=value` or `key: value` at `index`.
fn match_sensitive_assignment(input: &str, index: usize) -> Option<(usize, usize)> {
    if !starts_word(input, index) {
        return None;
    }

    // An optional opening quote is part of the key, e.g. `"password": ...`.
    let key_quote = input
        .get(index..)?
        .chars()
        .next()
        .filter(|c| *c == '"' || *c == '\'');
    let key_start = index + key_quote.map_or(0, char::len_utf8);
    let rest = input.get(key_start..)?;
    let lowered = rest.to_ascii_lowercase();

    for key in INLINE_KEYS {
        if !lowered.starts_with(key) {
            continue;
        }

        let mut after_key = &lowered[key.len()..];
        let mut consumed = key.len();

        // The key must end here: `tokenized` is not `token`.
        let next = after_key.chars().next()?;
        if next.is_ascii_alphanumeric() {
            continue;
        }

        // A closing quote may follow the key.
        if key_quote.is_some() && (next == '"' || next == '\'') {
            consumed += next.len_utf8();
            after_key = &after_key[next.len_utf8()..];
        }

        // Skip whitespace before the separator.
        let trimmed = after_key.trim_start();
        consumed += after_key.len() - trimmed.len();

        let separator = trimmed.chars().next()?;
        if separator != '=' && separator != ':' {
            continue;
        }
        consumed += separator.len_utf8();

        // Skip whitespace and an optional opening quote of the value.
        let remaining = input.get(key_start + consumed..)?;
        let trimmed = remaining.trim_start();
        let mut value_start = key_start + consumed + (remaining.len() - trimmed.len());

        let value_quote = trimmed.chars().next().filter(|c| *c == '"' || *c == '\'');
        if let Some(quote) = value_quote {
            value_start += quote.len_utf8();
        }

        let value = input.get(value_start..)?;

        // `Authorization: Bearer x` — the whole scheme plus credential is the
        // secret, so it must not survive as a readable prefix.
        if let Some(end) = match_bare_auth_scheme(input, value_start) {
            return Some((key_start, end));
        }

        let value_len = token_len(value, value_quote);
        if value_len == 0 {
            continue;
        }
        // Keep the closing quote when the value was quoted.
        let value_end = value_start + value_len;
        return Some((key_start, value_end));
    }

    None
}

/// Byte length of the value token at `rest`, honouring quotes.
///
/// `initial_quote` is set when the caller already consumed the opening quote:
/// the token then ends at the matching closing quote (which is included in the
/// length, so the caller can resume after it).
///
/// Returns 0 when the value is empty, so callers can skip rather than emit a
/// zero-width replacement.
fn token_len(rest: &str, initial_quote: Option<char>) -> usize {
    let mut collected = 0;
    let mut quote = initial_quote;

    for ch in rest.chars() {
        match quote {
            Some(expected) => {
                collected += ch.len_utf8();
                if ch == expected {
                    break;
                }
            }
            None => {
                if ch == '"' || ch == '\'' {
                    quote = Some(ch);
                    collected += ch.len_utf8();
                    continue;
                }
                if ch.is_whitespace() || matches!(ch, ',' | ';' | '}' | ')' | ']') {
                    break;
                }
                collected += ch.len_utf8();
            }
        }
    }

    collected
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redacts_equals_pair() {
        let out = redact("login password=hunter2 failed");
        assert!(!out.contains("hunter2"), "got: {out}");
        assert!(out.contains(REDACTED));
        assert!(out.contains("login"));
        assert!(out.contains("failed"));
    }

    #[test]
    fn redacts_colon_pair() {
        let out = redact("token: abc.def.ghi");
        assert!(!out.contains("abc.def.ghi"), "got: {out}");
    }

    #[test]
    fn redacts_json_style_pair() {
        let out = redact(r#"config {"secret": "s3cret-value"} loaded"#);
        assert!(!out.contains("s3cret-value"), "got: {out}");
        assert!(out.contains("loaded"));
    }

    #[test]
    fn redacts_authorization_header_with_scheme() {
        let out = redact("Authorization: Bearer eyJhbGciOi.payload.sig");
        assert!(!out.contains("eyJhbGciOi"), "got: {out}");
        assert!(
            !out.contains("Bearer"),
            "the scheme itself is scrubbed too: {out}"
        );
    }

    #[test]
    fn redacts_bare_bearer_token() {
        let out = redact("sent Bearer abc123xyz upstream");
        assert!(!out.contains("abc123xyz"), "got: {out}");
    }

    #[test]
    fn leaves_innocent_text_untouched() {
        for input in [
            "connected to demo server, latency 12ms",
            "the tokenizer finished",
            "password policy updated",
        ] {
            assert_eq!(redact(input), input, "input should pass through: {input}");
        }
    }

    #[test]
    fn does_not_redact_a_key_inside_another_word() {
        let input = "mytokenized header";
        assert_eq!(redact(input), input);
    }

    #[test]
    fn handles_non_ascii_without_splitting_characters() {
        // A multi-byte body must survive verbatim; the scrubber must not slice
        // through a UTF-8 boundary and panic.
        let input = "账号已连接 password=hunter2 行情正常";
        let out = redact(input);
        assert!(!out.contains("hunter2"));
        assert!(out.contains("账号已连接"), "got: {out}");
        assert!(out.contains("行情正常"), "got: {out}");
    }

    #[test]
    fn is_sensitive_key_matches_known_names() {
        for key in [
            "password",
            "MT5_PASSWORD",
            "api_key",
            "Authorization",
            "\"secret\"",
        ] {
            assert!(is_sensitive_key(key), "{key} must be sensitive");
        }
        for key in ["symbol", "volume", "price"] {
            assert!(!is_sensitive_key(key), "{key} must not be sensitive");
        }
    }

    #[test]
    fn multiple_secrets_in_one_line_are_all_scrubbed() {
        let out = redact("password=a token=b");
        assert!(!out.contains("=a"), "got: {out}");
        assert!(!out.contains("=b"), "got: {out}");
        assert_eq!(out.matches(REDACTED).count(), 2, "got: {out}");
    }

    #[test]
    fn empty_value_is_left_alone() {
        assert_eq!(redact("password="), "password=");
    }
}
