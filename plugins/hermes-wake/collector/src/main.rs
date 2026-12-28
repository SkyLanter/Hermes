use std::fs;
use wake_collector::collect;
use wake_collector::config::Config;
use wake_collector::json::Json;
use wake_collector::status_cache;

fn usage() {
    println!("wake-collector - host-agnostic snapshot collector for the Hermes wake plugin (read-only)");
    println!();
    println!("Usage: wake-collector [--config <config.json>] [--out <snapshot.json>] [--summary]");
    println!("                      [--compare <previous.json>] [--now <unix>] [--quiet] [--help]");
    println!("                      [--status-cache <cache.json>] [--cache-max-age <secs>]");
    println!();
    println!("  --config         JSON config overriding paths (see examples/config.sample.json)");
    println!("  --out            write the snapshot JSON atomically to this path");
    println!("  --summary        print one-line-per-field summary instead of JSON on stdout");
    println!("  --compare        diff against a previous snapshot: UNCHANGED or CHANGED fields=a,b");
    println!("  --now            unix seconds override for reproducible runs/tests");
    println!("  --quiet          print nothing on stdout");
    println!("  --status-cache   shared snapshot cache file: serve it when under max age,");
    println!("                   otherwise collect live and rewrite it with its PT timestamp");
    println!("  --cache-max-age  cache max age in seconds (default 1800 = 30 minutes)");
}

fn write_atomic(path: &str, data: &str) -> Result<(), String> {
    status_cache::write_atomic(path, data)
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut config_path: Option<String> = std::env::var("WAKE_COLLECTOR_CONFIG").ok().filter(|s| !s.is_empty());
    let mut out_path: Option<String> = None;
    let mut summary = false;
    let mut quiet = false;
    let mut compare_path: Option<String> = None;
    let mut now_override: Option<i64> = None;
    let mut status_cache_path: Option<String> = None;
    let mut cache_max_age: i64 = status_cache::DEFAULT_MAX_AGE_SECS;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--help" | "-h" => {
                usage();
                return;
            }
            "--config" => {
                i += 1;
                if i < args.len() {
                    config_path = Some(args[i].clone());
                } else {
                    eprintln!("--config needs a path");
                    std::process::exit(2);
                }
            }
            "--out" => {
                i += 1;
                if i < args.len() {
                    out_path = Some(args[i].clone());
                } else {
                    eprintln!("--out needs a path");
                    std::process::exit(2);
                }
            }
            "--compare" => {
                i += 1;
                if i < args.len() {
                    compare_path = Some(args[i].clone());
                } else {
                    eprintln!("--compare needs a path");
                    std::process::exit(2);
                }
            }
            "--now" => {
                i += 1;
                if i < args.len() {
                    match args[i].parse::<i64>() {
                        Ok(n) => now_override = Some(n),
                        Err(_) => {
                            eprintln!("--now needs unix seconds");
                            std::process::exit(2);
                        }
                    }
                } else {
                    eprintln!("--now needs unix seconds");
                    std::process::exit(2);
                }
            }
            "--status-cache" => {
                i += 1;
                if i < args.len() {
                    status_cache_path = Some(args[i].clone());
                } else {
                    eprintln!("--status-cache needs a path");
                    std::process::exit(2);
                }
            }
            "--cache-max-age" => {
                i += 1;
                if i < args.len() {
                    match args[i].parse::<i64>() {
                        Ok(n) if n > 0 => cache_max_age = n,
                        _ => {
                            eprintln!("--cache-max-age needs positive seconds");
                            std::process::exit(2);
                        }
                    }
                } else {
                    eprintln!("--cache-max-age needs positive seconds");
                    std::process::exit(2);
                }
            }
            "--summary" => summary = true,
            "--quiet" => quiet = true,
            other => {
                eprintln!("unknown argument: {}", other);
                std::process::exit(2);
            }
        }
        i += 1;
    }

    let cfg = match &config_path {
        Some(p) => match Config::load(p) {
            Ok(c) => c,
            Err(e) => {
                eprintln!("config error: {}", e);
                std::process::exit(2);
            }
        },
        None => Config::defaults(),
    };
    let now = now_override.unwrap_or_else(collect::now_unix);
    let cache_path = status_cache_path.as_ref().map(std::path::PathBuf::from);
    let cache_config_id = format!(
        "{}:{}",
        collect::hostname(),
        status_cache::config_fingerprint(&cfg, &collect::hostname())
    );
    let (snap, cache_info) = status_cache::load_or_collect_for(
        cache_path.as_deref(),
        now,
        cache_max_age,
        Some(&cache_config_id),
        |n| collect::collect(&cfg, n),
    );
    if let Some(e) = &cache_info.write_error {
        eprintln!("status cache write error: {}", e);
    }

    if let Some(op) = &compare_path {
        match fs::read_to_string(op) {
            Ok(text) => match Json::parse(&text) {
                Ok(prev) => {
                    let changed = collect::changed_fields(&prev, &snap);
                    if changed.is_empty() {
                        println!("UNCHANGED stable_hash={}", snap.get("stable_hash").and_then(|x| x.as_str()).unwrap_or(""));
                    } else {
                        println!("CHANGED fields={}", changed.join(","));
                    }
                }
                Err(e) => println!("CHANGED fields=previous_unreadable({})", e),
            },
            Err(_) => println!("CHANGED fields=previous_missing"),
        }
    }

    let pretty = format!("{}\n", snap.to_pretty());
    if let Some(op) = &out_path {
        if let Err(e) = write_atomic(op, &pretty) {
            eprintln!("out error: {}", e);
            std::process::exit(1);
        }
    }
    if summary {
        for line in collect::summary_lines(&snap) {
            println!("{}", line);
        }
    } else if out_path.is_none() && !quiet {
        print!("{}", pretty);
    }
}
