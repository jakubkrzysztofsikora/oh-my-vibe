//! S27 composer predictions: the ghost text the composer shows after a turn.
//!
//! The app server's `session/suggestPrompt` asks a small model for the message
//! the user is most likely to type next. This client asks for that suggestion
//! once a turn settles, keeps the answer as `app.ghost_text` while the composer
//! is empty, and `input.rs` accepts it on Alt+/ or drops it on any other key.

use std::sync::Arc;

use serde_json::{json, Value};

use crate::app::App;
use crate::commands::CommandEvent;
use crate::server::{method, Client};

/// Ask the app server for the next message the user is likely to type.
///
/// Does nothing unless composer predictions are enabled, the composer is empty
/// and the session is known: a suggestion while the user is typing would only
/// overwrite what they wrote.
pub fn request(app: &mut App, client: &Arc<Client>) {
    if !app.session.composer_predictions_enabled || !app.chat_input.input.is_empty() {
        return;
    }
    let (Some(session_id), Some(tx)) = (app.session.session_id.clone(), app.command_tx.clone())
    else {
        return;
    };
    let client = client.clone();
    crate::work::spawn(async move {
        let result = client
            .request(
                method::SESSION_SUGGEST_PROMPT,
                json!({"sessionId": session_id}),
            )
            .await;
        match &result {
            Ok(value) => tracing::debug!(%value, "suggestPrompt response"),
            Err(err) => tracing::debug!(%err, "suggestPrompt request failed"),
        }
        let text = result.ok().and_then(|value| suggested(&value));
        let _ = tx.try_send(CommandEvent::Prediction(text));
    });
}

fn suggested(value: &Value) -> Option<String> {
    value
        .get("text")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .map(str::to_owned)
}

/// Take an answered suggestion into the composer's ghost text.
///
/// Dropped when predictions are off or the composer has something in it: the
/// answer may have landed while the user was typing.
pub fn apply(app: &mut App, text: Option<String>) {
    if !app.session.composer_predictions_enabled || !app.chat_input.input.is_empty() {
        return;
    }
    app.ghost_text = text.filter(|text| !text.trim().is_empty());
}

#[cfg(test)]
mod tests {
    use super::suggested;

    #[test]
    fn a_suggestion_is_trimmed_text_or_none() {
        assert_eq!(
            suggested(&serde_json::json!({"text": "  run the tests  "})),
            Some("run the tests".to_owned())
        );
        assert_eq!(suggested(&serde_json::json!({"text": "   "})), None);
        assert_eq!(suggested(&serde_json::json!({"text": null})), None);
        assert_eq!(suggested(&serde_json::json!({})), None);
    }
}
