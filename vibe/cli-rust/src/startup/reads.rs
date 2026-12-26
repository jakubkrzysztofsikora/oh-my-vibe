//! The startup reads: one `config/read` and the `runtime/read` projections.

use std::sync::Arc;

use anyhow::{Context, Result};
use serde_json::{json, Value};

use crate::server::{method, AudioView, Client, ConfigView, RuntimeReadParams, RuntimeSnapshot};
use crate::voice::TranscriptionConfig;

/// What the UI needs from the one startup `config/read`.
pub struct ConfigRead {
    pub voice_mode_enabled: bool,
    pub transcription: Option<TranscriptionConfig>,
    pub log_level: Option<String>,
    pub crash_reports_enabled: bool,
    pub enable_update_checks: bool,
    pub enable_system_trust_store: bool,
}

impl Default for ConfigRead {
    fn default() -> Self {
        Self {
            voice_mode_enabled: false,
            transcription: None,
            log_level: None,
            // Absent on an older server: stay silent rather than assume consent.
            crash_reports_enabled: false,
            // Absent on an older server: keep checking, the config default.
            enable_update_checks: true,
            // Absent on an older server: the bundled roots, the config default.
            enable_system_trust_store: false,
        }
    }
}

/// Read voice mode, transcription and the startup flags once at startup.
pub(super) async fn read_config(client: &Arc<Client>, cwd: Option<String>) -> ConfigRead {
    let params = json!({ "cwd": cwd });
    let result = match client.request(method::CONFIG_READ, params).await {
        Ok(result) => result,
        Err(err) => {
            tracing::warn!(%err, "config/read failed; starting with defaults");
            return ConfigRead::default();
        }
    };
    let Some(config) = result
        .get("config")
        .map(crate::utils::json::read::<ConfigView>)
    else {
        tracing::warn!("config/read answered without a config; starting with defaults");
        return ConfigRead::default();
    };
    ConfigRead {
        voice_mode_enabled: config.voice_mode_enabled.unwrap_or(false),
        transcription: config.transcription.map(transcription),
        log_level: config.log_level,
        crash_reports_enabled: config.crash_reports_enabled,
        enable_update_checks: config.enable_update_checks,
        enable_system_trust_store: config.enable_system_trust_store,
    }
}

fn transcription(view: AudioView) -> TranscriptionConfig {
    TranscriptionConfig {
        name: view.model.name.unwrap_or_default(),
        sample_rate: view.model.sample_rate.unwrap_or(16000),
        encoding: view.model.encoding.unwrap_or_else(|| "pcm_s16le".into()),
        target_streaming_delay_ms: view.model.target_streaming_delay_ms.unwrap_or(500),
        api_base: view
            .provider
            .api_base
            .unwrap_or_else(|| "wss://api.mistral.ai".into()),
        api_key_env_var: view.provider.api_key_env_var,
    }
}

/// Read the runtime snapshot once at startup, returning the raw `runtime/read` result.
pub(super) async fn read_runtime(client: &Arc<Client>, session_id: &str) -> Result<Value> {
    let params = RuntimeReadParams {
        session_id: session_id.to_owned(),
    };
    let value = serde_json::to_value(&params)?;
    client
        .request(method::RUNTIME_READ, value)
        .await
        .context("runtime/read")
}

fn config(result: &Value) -> ConfigView {
    RuntimeSnapshot::config(result).unwrap_or_default()
}

/// Whether reasoning traces are shown, from a `runtime/read` result.
pub fn read_show_thinking_nodes(result: &Value) -> bool {
    config(result).show_thinking_nodes
}

/// Whether the subagent status list is shown (config `show_subagent_status_list`).
pub fn read_show_subagent_status_list(result: &Value) -> bool {
    config(result).show_subagent_status_list
}

/// Whether `/pr` is offered (config `enable_pr_monitoring`).
pub fn read_pr_monitoring(result: &Value) -> bool {
    config(result).enable_pr_monitoring
}

/// Whether the section's prompt pins over the transcript top (config `enable_sticky_prompt`).
pub fn read_enable_sticky_prompt(result: &Value) -> bool {
    config(result).enable_sticky_prompt
}

/// Whether user hints show while the agent works (config `enable_user_hints`).
pub fn read_enable_user_hints(result: &Value) -> bool {
    config(result).enable_user_hints
}

/// Whether a turn's details collapse into a `Worked for` group (config `collapse_turn_details`).
pub fn read_collapse_turn_details(result: &Value) -> bool {
    config(result).collapse_turn_details
}

/// Whether diff additions render blue instead of green (config `colorblind_mode`).
pub fn read_colorblind_mode(result: &Value) -> bool {
    config(result).colorblind_mode
}

/// Whether composer predictions are enabled (config `composer_predictions_enabled`).
pub fn read_composer_predictions_enabled(result: &Value) -> bool {
    config(result).composer_predictions_enabled
}

/// The symbol preset for UI glyphs (config `symbol_preset`).
pub fn read_symbol_preset(result: &Value) -> String {
    config(result).symbol_preset.clone()
}

/// Whether the reasoning-core sidecar is enabled (config `reasoning_core_enabled`).
pub fn read_reasoning_core_enabled(result: &Value) -> bool {
    config(result).reasoning_core_enabled
}

/// Whether reasoning-core copilot mode is on (config `reasoning_core_copilot_mode`).
pub fn read_reasoning_core_copilot_mode(result: &Value) -> bool {
    config(result).reasoning_core_copilot_mode
}

/// The reasoning-core sidecar port (config `reasoning_core_sidecar_port`).
pub fn read_reasoning_core_sidecar_port(result: &Value) -> u16 {
    config(result).reasoning_core_sidecar_port
}

/// The reasoning-core Mamba size (config `reasoning_core_mamba_size`).
pub fn read_reasoning_core_mamba_size(result: &Value) -> String {
    config(result).reasoning_core_mamba_size.clone()
}

/// The named model roles mapping (config `model_roles`).
pub fn read_model_roles(result: &Value) -> std::collections::HashMap<String, String> {
    config(result).model_roles.clone()
}

/// Whether Ctrl+D asks for a second press (config `ask_confirmation_on_exit`).
pub fn read_ask_confirmation_on_exit(result: &Value) -> bool {
    config(result).ask_confirmation_on_exit
}

/// Whether the composer has vim Normal and Insert modes (config `vim_keybindings`).
pub fn read_vim_keybindings(result: &Value) -> bool {
    config(result).vim_keybindings
}

pub fn read_tokens(result: &Value) -> (u64, u64) {
    let runtime = RuntimeSnapshot::read(result).unwrap_or_default();
    (runtime.stats.context_tokens, runtime.context_window)
}
