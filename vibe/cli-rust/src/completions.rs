//! Shell completions generated from the live command registry (S19).

/// All slash commands with their aliases, from the command registry.
fn slash_commands() -> Vec<String> {
    crate::commands::builtin(|_| true)
        .into_iter()
        .flat_map(|(labels, _)| {
            labels
                .split(", ")
                .map(|l| l.trim().trim_matches('`').to_owned())
                .collect::<Vec<_>>()
        })
        .filter(|a| a.starts_with('/'))
        .collect()
}

/// Generate a bash completion script.
pub fn bash() -> String {
    let commands = slash_commands();
    let cmd_list = commands.join(" ");
    format!(
        r#"_omv_completions() {{
    local cur prev
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    if [[ "$cur" == /* ]]; then
        COMPREPLY=($(compgen -W "{cmd_list}" -- "$cur"))
        return 0
    fi
    COMPREPLY=($(compgen -W "--help --version --setup --continue --resume --workdir --prompt --output --completions" -- "$cur"))
}}
complete -F _omv_completions omv
"#
    )
}

/// Generate a zsh completion script.
pub fn zsh() -> String {
    let commands = slash_commands();
    let cmd_list = commands.join(" ");
    format!(
        r#"#compdef omv
_omv() {{
    local -a commands
    commands=({cmd_list})
    if [[ "$words[CURRENT]" == /* ]]; then
        _describe 'command' commands
    else
        _arguments '--help[Show help]' '--version[Show version]' '--setup[Setup API key]' '--continue[Continue last session]' '--resume[Resume session]' '--workdir[Change directory]' '--prompt[Headless mode]' '--output[Output format]' '--completions[Print completions]'
    fi
}}
_omv "$@"
"#
    )
}

/// Generate a fish completion script.
pub fn fish() -> String {
    let mut out = String::from(
        "complete -c omv -f\n\
         complete -c omv -l help -d 'Show help'\n\
         complete -c omv -l version -d 'Show version'\n\
         complete -c omv -l setup -d 'Setup API key'\n\
         complete -c omv -l continue -d 'Continue last session'\n\
         complete -c omv -l resume -d 'Resume session'\n\
         complete -c omv -l workdir -d 'Change directory' -r\n\
         complete -c omv -l prompt -d 'Headless mode' -r\n\
         complete -c omv -l output -d 'Output format' -r\n\
         complete -c omv -l completions -d 'Print completions' -r\n",
    );
    for cmd in slash_commands() {
        out.push_str(&format!("complete -c omv -a '{cmd}' -d 'Slash command'\n"));
    }
    out
}

/// Generate the completion script for `shell`.
pub fn generate(shell: &str) -> Option<String> {
    match shell {
        "bash" => Some(bash()),
        "zsh" => Some(zsh()),
        "fish" => Some(fish()),
        _ => None,
    }
}
