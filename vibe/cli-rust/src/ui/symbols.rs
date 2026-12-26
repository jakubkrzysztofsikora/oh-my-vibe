//! Symbol presets: unicode (default), nerd, or ascii glyphs for UI chrome.

use std::sync::atomic::{AtomicU8, Ordering};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Preset {
    Unicode = 0,
    Nerd = 1,
    Ascii = 2,
}

static PRESET: AtomicU8 = AtomicU8::new(0);

pub fn set_preset(name: &str) {
    let preset = match name {
        "nerd" => Preset::Nerd,
        "ascii" => Preset::Ascii,
        _ => Preset::Unicode,
    };
    PRESET.store(preset as u8, Ordering::Relaxed);
}

fn preset() -> Preset {
    match PRESET.load(Ordering::Relaxed) {
        1 => Preset::Nerd,
        2 => Preset::Ascii,
        _ => Preset::Unicode,
    }
}

/// Horizontal border line.
pub fn border_h() -> &'static str {
    match preset() {
        Preset::Ascii => "-",
        _ => "─",
    }
}

/// Vertical border line.
pub fn border_v() -> &'static str {
    match preset() {
        Preset::Ascii => "|",
        _ => "│",
    }
}

/// Top-left corner.
pub fn corner_tl() -> &'static str {
    match preset() {
        Preset::Ascii => "+",
        _ => "┌",
    }
}

/// Top-right corner.
pub fn corner_tr() -> &'static str {
    match preset() {
        Preset::Ascii => "+",
        _ => "┐",
    }
}

/// Bottom-left corner.
pub fn corner_bl() -> &'static str {
    match preset() {
        Preset::Ascii => "+",
        _ => "└",
    }
}

/// Bottom-right corner.
pub fn corner_br() -> &'static str {
    match preset() {
        Preset::Ascii => "+",
        _ => "┘",
    }
}

/// Filled circle (selected/on).
pub fn circle_filled() -> &'static str {
    match preset() {
        Preset::Ascii => "*",
        Preset::Nerd => "●",
        Preset::Unicode => "●",
    }
}

/// Empty circle (unselected/off).
pub fn circle_empty() -> &'static str {
    match preset() {
        Preset::Ascii => "o",
        Preset::Nerd => "○",
        Preset::Unicode => "○",
    }
}

/// Up arrow.
pub fn arrow_up() -> &'static str {
    match preset() {
        Preset::Ascii => "^",
        _ => "↑",
    }
}

/// Down arrow.
pub fn arrow_down() -> &'static str {
    match preset() {
        Preset::Ascii => "v",
        _ => "↓",
    }
}

/// Left arrow.
pub fn arrow_left() -> &'static str {
    match preset() {
        Preset::Ascii => "<",
        _ => "←",
    }
}

/// Right arrow.
pub fn arrow_right() -> &'static str {
    match preset() {
        Preset::Ascii => ">",
        _ => "→",
    }
}

/// Warning sign.
pub fn warning() -> &'static str {
    match preset() {
        Preset::Ascii => "!",
        _ => "⚠",
    }
}

/// Error/cross mark.
pub fn error() -> &'static str {
    match preset() {
        Preset::Ascii => "x",
        _ => "✗",
    }
}

/// Search icon.
pub fn search() -> &'static str {
    match preset() {
        Preset::Ascii => "?",
        Preset::Nerd => "⌕",
        Preset::Unicode => "⌕",
    }
}

/// Clock icon.
pub fn clock() -> &'static str {
    match preset() {
        Preset::Ascii => "@",
        Preset::Nerd => "◷",
        Preset::Unicode => "◷",
    }
}

/// Folded/collapsed marker.
pub fn folded() -> &'static str {
    match preset() {
        Preset::Ascii => ">",
        _ => "⏵",
    }
}

/// Unfolded/expanded marker.
pub fn unfolded() -> &'static str {
    match preset() {
        Preset::Ascii => "v",
        _ => "⏷",
    }
}

/// Full block (gauge fill).
pub fn block_full() -> &'static str {
    match preset() {
        Preset::Ascii => "#",
        _ => "█",
    }
}
