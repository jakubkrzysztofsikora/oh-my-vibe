//! Deterministic fingerprints for the app-server's optional Skuba advisor.
//!
//! This is a shared formatting primitive only: it owns no session state,
//! execution, policy, or I/O.  The Python compatibility path uses the same
//! domain separator and length-prefixed components.

const DOMAIN: &[u8] = b"mistral-vibe/skuba-advisor/v1\0";

pub(crate) fn advisor_fingerprint(components: &[String]) -> String {
    let mut input = DOMAIN.to_vec();
    for component in components {
        let bytes = component.as_bytes();
        let length = u64::try_from(bytes.len()).expect("fingerprint component fits in u64");
        input.extend_from_slice(&length.to_be_bytes());
        input.extend_from_slice(bytes);
    }
    sha256::digest(input)
}

#[cfg(test)]
mod tests {
    use super::advisor_fingerprint;

    fn components(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| (*value).to_owned()).collect()
    }

    #[test]
    fn matches_the_python_compatibility_vector() {
        assert_eq!(
            advisor_fingerprint(&components(&["x"])),
            "ef23787008965f7f067e68cf8fb163afe27401f9e9d222b03fa8c0bc52766674"
        );
    }

    #[test]
    fn component_boundaries_are_unambiguous() {
        assert_ne!(
            advisor_fingerprint(&components(&["ab", "c"])),
            advisor_fingerprint(&components(&["a", "bc"]))
        );
    }
}
