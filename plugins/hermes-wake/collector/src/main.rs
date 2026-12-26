use std::fs;
use std::path::Path;
use wake_collector::collect;
use wake_collector::config::Config;
use wake_collector::json::Json;

fn usage() {
    println!("wake-collector - host-agnostic snapshot collector for the Hermes wake plugin (read-only)");
    println!();
    println!("Usage: wake-collector [--config <config.json>] [--out <snapshot.json>] [--summary]");
    println!("                      [--compare <previous.json>] [--now <unix>] [--quiet] [--help]");
    println!();
    println!("  --config   JSON config overriding paths (see examples/config.sample.json)");
    println!("  --out      write the snapshot JSON atomically to this path");
    println!("  --summary  print one-line-per-field summary instead of JSON on stdout");
    println!("  --compare  diff against a previous snapshot: UNCHANGED or CHANGED fields=a,b");
    println!("  --now      unix seconds override for reproducible runs/tests");
    println!("  --quiet    print nothing on stdout");
}

fn write_atomic(path: &str, data: &str) -> Result<(), String> {
    let p = Path::new(path);
    if let Some(parent) = p.parent() {
        if !parent.as_os_str().is_empty() {
            let _ = fs::create_dir_all(parent);
        }
    }
    let tmp = format!("{}.tmp-{}", path, std::process::id());
    fs::write(&tmp, data.as_bytes()).map_err(|e| format!("write tmp {}: {}", tmp, e))?;
    match fs::rename(&tmp, path) {
        Ok(_) => Ok(()),
        Err(_) => {
            // Windows fallback: replace existing target explicitly.
            let _ = fs::remove_file(path);
            fs::rename(&tmp, path).map_err(|e| {
                let _ = fs::remove_file(&tmp);
                format!("rename {} -> {}: {}", tmp, path, e)
            })
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut config_path: Option<String> = std::env::var("WAKE_COLLECTOR_CONFIG").ok().filter(|s| !s.is_empty());
    let mut out_path: Option<String> = None;
    let mut summary = false;
    let mut quiet = false;
    let mut compare_path: Option<String> = None;
    let mut now_override: Option<i64> = None;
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
    let snap = collect::collect(&cfg, now);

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
