//! `/annotate`, `/prewalk`, `/director` and `/fresh`: the remaining parity
//! commands (S11, S26, S10, and omp's `/fresh`).

use crate::app::{App, Severity};

/// `/annotate <note>`: pin a note that the next `/review` carries.
///
/// With no argument, lists the notes pinned so far. Annotations are
/// session-scoped and cleared once a review has used them.
pub fn annotate_command(app: &mut App, args: &str) {
    let note = args.trim();
    if note.is_empty() {
        let pinned = &app.session.review_annotations;
        let body = if pinned.is_empty() {
            "No annotations pinned. Usage: /annotate <note>".to_owned()
        } else {
            let lines: Vec<String> = pinned.iter().map(|note| format!("  - {note}")).collect();
            format!("Pinned annotations:\n{}", lines.join("\n"))
        };
        crate::ui::notice::show_sticky(app, Severity::Information, &body);
        return;
    }
    app.session.review_annotations.push(note.to_owned());
    let count = app.session.review_annotations.len();
    crate::ui::notice::show(
        app,
        Severity::Information,
        &format!("Pinned annotation for the next /review ({count} pinned)."),
        4,
    );
}

/// `/prewalk [on|off]`: toggle the plan-then-hand-off flow (S26).
pub fn prewalk_command(app: &mut App, args: &str) {
    let arg = args.trim();
    let current = app.session.prewalk_enabled;
    let enable = match arg {
        "on" => true,
        "off" => false,
        "" => !current,
        _ => {
            crate::ui::notice::show_sticky(app, Severity::Warning, "Usage: /prewalk [on|off]");
            return;
        }
    };
    app.session.prewalk_enabled = enable;
    let status = if enable { "on" } else { "off" };
    crate::ui::notice::show(
        app,
        Severity::Information,
        &format!("Prewalk {status} (session only): plan on the strong model, hand off at the first edit."),
        4,
    );
}

/// `/director [on|off]`: omp's `/vibe` mode, named `/director` in Vibe (S10).
///
/// In director mode the session coordinates worker sessions with a read-only
/// toolset instead of editing the checkout itself.
pub fn director_command(app: &mut App, args: &str) {
    let arg = args.trim();
    let current = app.session.director_mode;
    let enable = match arg {
        "on" => true,
        "off" => false,
        "" => !current,
        _ => {
            crate::ui::notice::show_sticky(app, Severity::Warning, "Usage: /director [on|off]");
            return;
        }
    };
    app.session.director_mode = enable;
    let status = if enable { "on" } else { "off" };
    crate::ui::notice::show(
        app,
        Severity::Information,
        &format!("Director mode {status} (session only)."),
        4,
    );
}

/// `/fresh`: drop local stream and prediction state without touching the transcript.
pub fn fresh_command(app: &mut App) {
    app.ghost_text = None;
    crate::ui::notice::show(
        app,
        Severity::Information,
        "Fresh: cleared stream and composer prediction state; the transcript is untouched.",
        4,
    );
}
