//! Session-local OpenAI Chat Completions bridge to a fresh OMV Flash worker.

mod omv;
mod proxy;

use anyhow::{bail, Result};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("worker") => omv::worker_main(&args[1..]).await,
        Some("serve") => proxy::serve_main(&args[1..]).await,
        Some(_) => proxy::serve_main(&args).await,
        None => proxy::serve_main(&[]).await,
    }
}

fn parse_flag_value(args: &[String], flag: &str) -> Result<Option<String>> {
    let mut index = 0;
    while index < args.len() {
        if args[index] == flag {
            let value = args
                .get(index + 1)
                .ok_or_else(|| anyhow::anyhow!("{flag} requires a value"))?;
            return Ok(Some(value.clone()));
        }
        index += 1;
    }
    Ok(None)
}

fn has_flag(args: &[String], flag: &str) -> bool {
    args.iter().any(|arg| arg == flag)
}

fn unknown_flags(args: &[String], value_flags: &[&str], bool_flags: &[&str]) -> Result<()> {
    let mut index = 0;
    while index < args.len() {
        let arg = &args[index];
        if bool_flags.contains(&arg.as_str()) {
            index += 1;
            continue;
        }
        if value_flags.contains(&arg.as_str()) {
            index += 2;
            continue;
        }
        bail!("unknown argument: {arg}");
    }
    Ok(())
}
