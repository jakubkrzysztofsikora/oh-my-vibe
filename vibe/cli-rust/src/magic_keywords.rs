//! Magic keywords in prose toggle the session's thinking level: `ultrathink` raises it to `max`, `chillax` lowers it to `low`.

use std::sync::Arc;

use crate::app::{App, Severity};
use crate::config_write::{self, Scope};
use crate::server::Client;

/// A magic keyword detected in prose, with the thinking level it selects.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MagicKeyword {
    pub keyword: &'static str,
    pub level: &'static str,
}

const KEYWORDS: &[MagicKeyword] = &[
    MagicKeyword {
        keyword: "ultrathink",
        level: "max",
    },
    MagicKeyword {
        keyword: "chillax",
        level: "low",
    },
];

/// Scan `text` for magic keywords in prose, skipping code spans, code blocks, paths and identifiers.
pub fn detect(text: &str) -> Option<MagicKeyword> {
    let mut in_code = false;
    let mut in_block = false;
    let mut word_start: Option<usize> = None;
    let bytes = text.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        let b = bytes[i];
        // Track triple-backtick code blocks.
        if !in_code && i + 2 < bytes.len() && &bytes[i..i + 3] == b"```" {
            in_block = !in_block;
            word_start = None;
            i += 3;
            continue;
        }
        // Track single-backtick code spans (not inside a block).
        if !in_block && b == b'`' {
            in_code = !in_code;
            word_start = None;
            i += 1;
            continue;
        }
        if in_code || in_block {
            i += 1;
            continue;
        }
        // Prose: accumulate word characters, flush on boundaries.
        let is_word = b.is_ascii_alphanumeric() || b == b'_';
        if is_word {
            if word_start.is_none() {
                word_start = Some(i);
            }
        } else if let Some(start) = word_start.take() {
            if let Some(kw) = match_word(&text[start..i], text, start, i) {
                return Some(kw);
            }
        }
        i += 1;
    }
    if let Some(start) = word_start {
        if let Some(kw) = match_word(&text[start..], text, start, text.len()) {
            return Some(kw);
        }
    }
    None
}

/// Check a candidate word against the keyword table, rejecting paths and identifiers.
fn match_word(word: &str, text: &str, start: usize, end: usize) -> Option<MagicKeyword> {
    let lower = word.to_ascii_lowercase();
    let kw = KEYWORDS.iter().find(|k| k.keyword == lower)?;
    // Reject when adjacent to path separators or identifier characters.
    let before = if start > 0 {
        text.as_bytes()[start - 1]
    } else {
        b' '
    };
    let after = if end < text.len() {
        text.as_bytes()[end]
    } else {
        b' '
    };
    // Reject when adjacent to path separators, or when immediately followed by `(` (function call).
    if b"/\\~.".contains(&before) || b"/\\~.(".contains(&after) {
        return None;
    }
    Some(*kw)
}

/// Detect a magic keyword in `text` and, when found, write its thinking level for this session only.
pub fn apply(app: &mut App, client: &Arc<Client>, text: &str) {
    let Some(kw) = detect(text) else {
        return;
    };
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let target = app.model_picker.current_model.clone();
    if target.is_empty() {
        return;
    }
    let path = format!("/models/{}/thinking", escape_json_pointer(&target));
    let ops = config_write::pick_ops(&path, kw.level, Scope::Session);
    let client = client.clone();
    let keyword = kw.keyword;
    let level = kw.level;
    crate::work::spawn(async move {
        if let Err(error) = config_write::write(&client, &session_id, ops, "magic keyword").await {
            tracing::warn!(
                keyword,
                level,
                %error,
                "magic keyword thinking write failed"
            );
        }
    });
    let notice = format!("{keyword} — thinking set to {level} for this session.");
    crate::ui::notice::show(app, Severity::Information, &notice, 4);
}

/// Escape a JSON pointer token.
fn escape_json_pointer(value: &str) -> String {
    value.replace('~', "~0").replace('/', "~1")
}
