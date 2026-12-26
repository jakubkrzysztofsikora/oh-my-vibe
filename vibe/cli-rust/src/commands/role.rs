//! `/role <name>`: switch the active model to a named role from `model_roles` config.

use std::sync::Arc;

use crate::app::{App, Severity};
use crate::config_write::{self, Scope};
use crate::server::Client;

/// Switch the active model to the alias mapped to `role` in `model_roles`.
/// With no argument, lists the available roles.
pub fn command(app: &mut App, client: &Arc<Client>, args: &str) {
    let role = args.trim();
    if role.is_empty() {
        if app.session.model_roles.is_empty() {
            crate::ui::notice::show_sticky(
                app,
                Severity::Information,
                "No model roles configured. Set model_roles in config.toml.",
            );
        } else {
            let roles: Vec<String> = app
                .session
                .model_roles
                .iter()
                .map(|(name, alias)| format!("{name} → {alias}"))
                .collect();
            crate::ui::notice::show_sticky(
                app,
                Severity::Information,
                &format!("Model roles: {}", roles.join(", ")),
            );
        }
        return;
    }
    let Some(alias) = app.session.model_roles.get(role).cloned() else {
        crate::ui::notice::show_sticky(
            app,
            Severity::Warning,
            &format!("Unknown role '{role}'. Available: {}", {
                let mut names: Vec<&str> =
                    app.session.model_roles.keys().map(String::as_str).collect();
                names.sort();
                names.join(", ")
            }),
        );
        return;
    };
    let Some(session_id) = app.session.session_id.clone() else {
        return;
    };
    let ops = config_write::pick_ops("/active_model", &alias, Scope::Session);
    let client = client.clone();
    let role_name = role.to_owned();
    let alias_clone = alias.clone();
    crate::work::spawn(async move {
        match config_write::write(&client, &session_id, ops, "role switch").await {
            Ok(_) => tracing::info!(role = %role_name, alias = %alias_clone, "role switched"),
            Err(error) => tracing::warn!(role = %role_name, %error, "role switch failed"),
        }
    });
    crate::ui::notice::show(
        app,
        Severity::Information,
        &format!("Role '{role}' → model '{alias}' (session only)."),
        4,
    );
}
