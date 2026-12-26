//! `/tree`: show the current session and its child sessions as a tree (S20).

use crate::app::{App, Severity};

/// Show the session tree: the current session and its child subagent sessions.
pub fn command(app: &mut App) {
    let mut lines = Vec::new();
    let current = app.session.session_id.as_deref().unwrap_or("(no session)");
    let cwd = app.session.cwd.as_deref().unwrap_or("-");
    lines.push(format!("▸ {current}  ({cwd})"));
    for child in &app.subagents.sessions {
        lines.push(format!(
            "  └─ {}  [{:?}]  {}",
            child.id, child.status, child.name
        ));
    }
    if app.subagents.sessions.is_empty() {
        lines.push("  (no child sessions)".to_owned());
    }
    crate::ui::notice::show_sticky(app, Severity::Information, &lines.join("\n"));
}
