//! `/advisor`: toggle the advisor role — a second model reviews each turn (S10).
//! `/hub`: show the Agent Hub roster of subagent sessions (S10).

use crate::app::{App, Severity};

/// Toggle advisor mode. When on, a second model reviews each turn and injects
/// nit/concern/blocker notes. Session-scoped, never persisted.
pub fn advisor_command(app: &mut App, args: &str) {
    let arg = args.trim();
    let current = app.session.advisor_enabled;
    let enable = match arg {
        "on" => true,
        "off" => false,
        "" => {
            let status = if current { "on" } else { "off" };
            crate::ui::notice::show_sticky(
                app,
                Severity::Information,
                &format!(
                    "Advisor mode is {status} (session only). Usage: /advisor [on|off]. \
                     When on, a second model reviews each finished turn and posts notes."
                ),
            );
            return;
        }
        _ => {
            crate::ui::notice::show_sticky(app, Severity::Warning, "Usage: /advisor [on|off]");
            return;
        }
    };
    app.session.advisor_enabled = enable;
    let status = if enable { "on" } else { "off" };
    crate::ui::notice::show(
        app,
        Severity::Information,
        &format!("Advisor mode {status} (session only)."),
        4,
    );
}

/// Show the Agent Hub: a roster of all child subagent sessions with their
/// status, model, and token usage.
pub fn hub_command(app: &mut App) {
    if app.subagents.sessions.is_empty() {
        crate::ui::notice::show_sticky(
            app,
            Severity::Information,
            "Agent Hub: no active subagents.",
        );
        return;
    }
    let mut lines = vec![format!(
        "Agent Hub — {} subagent(s):",
        app.subagents.sessions.len()
    )];
    for child in &app.subagents.sessions {
        let tokens = &child.token_usage;
        lines.push(format!(
            "  {:?}  {}  ({})  tokens: {}/{}",
            child.status, child.name, child.agent_type, tokens.input_tokens, tokens.output_tokens,
        ));
    }
    crate::ui::notice::show_sticky(app, Severity::Information, &lines.join("\n"));
}
