//! `/review`: dispatch parallel reviewer subagents and rank findings P0–P3 (S11).

use std::sync::Arc;

use crate::app::App;
use crate::server::Client;

/// Run a review of the current working tree. With `branch` or `commit` args,
/// reviews that ref instead. Injects a structured review prompt that directs
/// the agent to spawn parallel reviewers and rank findings P0–P3.
pub fn command(app: &mut App, client: &Arc<Client>, args: &str) {
    let target = args.trim();
    let what = if target.is_empty() {
        "the uncommitted changes".to_owned()
    } else {
        target.to_owned()
    };
    let prompt = format!(
        "Perform a thorough code review of {what}. \
         Spawn parallel reviewer subagents using the task tool, each covering a \
         different dimension: (1) correctness and logic errors, (2) security \
         vulnerabilities, (3) performance issues, (4) test coverage gaps. \
         For each finding, report: severity P0 (critical) / P1 (major) / P2 (minor) / \
         P3 (nit), a confidence score 0.0-1.0, the file and line, and a suggested fix. \
         End with a ship/no-ship verdict and the reasoning behind it."
    );
    crate::message_queue::enqueue_prompt(app, client, prompt);
    crate::message_queue::resume(app, client);
}
