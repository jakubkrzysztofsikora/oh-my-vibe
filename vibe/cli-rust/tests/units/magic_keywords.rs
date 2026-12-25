//! Magic keywords trigger only in prose, never in code spans, blocks, paths or identifiers.

use vibe_rs::magic_keywords::detect;

#[test]
fn ultrathink_in_prose_raises_to_max() {
    let kw = detect("please ultrathink about this problem").unwrap();
    assert_eq!(kw.keyword, "ultrathink");
    assert_eq!(kw.level, "max");
}

#[test]
fn chillax_in_prose_lowers_to_low() {
    let kw = detect("chillax, this is simple").unwrap();
    assert_eq!(kw.keyword, "chillax");
    assert_eq!(kw.level, "low");
}

#[test]
fn keyword_in_code_span_is_ignored() {
    assert!(detect("use `ultrathink` as a variable").is_none());
}

#[test]
fn keyword_in_code_block_is_ignored() {
    assert!(detect("```\nultrathink\n```").is_none());
}

#[test]
fn keyword_in_path_is_ignored() {
    assert!(detect("read /tmp/ultrathink/config").is_none());
    assert!(detect("see ./chillax.md").is_none());
}

#[test]
fn keyword_as_identifier_is_ignored() {
    assert!(detect("the ultrathink_mode flag").is_none());
    assert!(detect("call chillax() now").is_none());
}

#[test]
fn keyword_at_start_of_text() {
    assert!(detect("ultrathink").is_some());
    assert!(detect("chillax").is_some());
}

#[test]
fn keyword_at_end_of_text() {
    assert!(detect("please ultrathink").is_some());
}

#[test]
fn case_insensitive() {
    assert!(detect("UltraThink please").is_some());
    assert!(detect("CHILLAX").is_some());
}

#[test]
fn no_keyword_returns_none() {
    assert!(detect("just a normal message").is_none());
}

#[test]
fn first_keyword_wins() {
    let kw = detect("ultrathink then chillax").unwrap();
    assert_eq!(kw.keyword, "ultrathink");
}

#[test]
fn keyword_after_code_span_still_detected() {
    let kw = detect("use `foo` and ultrathink").unwrap();
    assert_eq!(kw.keyword, "ultrathink");
}
