//! Advisor mode (S10): a second model reviews each finished turn.
//!
//! When `/advisor` is on, the client asks the app server's
//! `session/advisorReview` once a turn settles and renders the notes it gets
//! back in the transcript, styled by severity. The footer shows an `advisor`
//! segment while the mode is on, so the current state is always visible.

use std::sync::Arc;

use serde::Deserialize;
use serde_json::json;

use crate::app::App;
use crate::commands::CommandEvent;
use crate::server::{method, Client};
use crate::transcript::local;

/// One review note from the advisor model.
#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AdvisorNote {
    pub severity: String,
    pub text: String,
}

/// Ask the app server to review the turn that just settled.
///
/// Does nothing unless advisor mode is on and the session is known.
pub fn request(app: &mut App, client: &Arc<Client>) {
    if !app.session.advisor_enabled {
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
                method::SESSION_ADVISOR_REVIEW,
                json!({"sessionId": session_id}),
            )
            .await;
        match &result {
            Ok(value) => tracing::debug!(%value, "advisor review response"),
            Err(err) => tracing::debug!(%err, "advisor review request failed"),
        }
        let notes = result
            .ok()
            .and_then(|value| value.get("notes").cloned())
            .and_then(|notes| serde_json::from_value::<Vec<AdvisorNote>>(notes).ok())
            .unwrap_or_default();
        let _ = tx.try_send(CommandEvent::AdvisorNotes(notes));
    });
}

/// Render the advisor's notes in the transcript, styled by severity.
pub fn apply(app: &mut App, notes: Vec<AdvisorNote>) {
    let revision = app.view.transcript.revision();
    for (index, note) in notes.iter().enumerate() {
        let id = format!("rs-advisor-{revision}-{index}");
        let text = format!("advisor · {}: {}", note.severity, note.text);
        match note.severity.as_str() {
            "blocker" => local::add_command_error(&mut app.view.transcript, &id, &text),
            "concern" => local::add_warning(&mut app.view.transcript, &id, &text),
            _ => local::add_command_status(&mut app.view.transcript, &id, &text),
        }
    }
}
