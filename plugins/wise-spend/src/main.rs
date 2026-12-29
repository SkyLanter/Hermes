//! wise-spend command line (staged prebuild, not installed).
//!
//!   wise-spend plan --question Q [--now T] [--reads FILE] [--signals a,b]
//!                   [--cache FILE] [--value V] [--ttl SECS]
//!   wise-spend batch --reads FILE
//!   wise-spend estimate --scenario FILE [--json]
//!   wise-spend --help
//!
//! Every command prints plain JSON (or a plain table for estimate) and exits 0
//! on success, 1 on a bad file or bad input, 2 on bad arguments.

use std::time::{SystemTime, UNIX_EPOCH};
use wake_collector::json::Json;
use wake_collector::timept::{parse_iso_offset, parse_pt_naive};
use wise_spend::{
    estimate, plan_batches, plan_turn, ReadRequest, Scenario, Signal, StatusCache, DEFAULT_TTL_SECS,
};

fn usage() -> String {
    [
        "wise-spend (staged prebuild, not installed)",
        "  plan --question Q [--now T] [--reads FILE] [--signals a,b] [--cache FILE] [--value V] [--ttl SECS]",
        "  batch --reads FILE",
        "  estimate --scenario FILE [--json]",
        "  --now accepts an ISO time with offset, 'YYYY-MM-DD HH:MM' PT, or 'now'.",
    ]
    .join("\n")
}

fn read_json(path: &str) -> Result<Json, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {}", path, e))?;
    Json::parse(&text).map_err(|e| format!("{}: {}", path, e))
}

fn parse_reads(text: &str) -> Result<Vec<ReadRequest>, String> {
    let root = Json::parse(text).map_err(|e| format!("reads: {}", e))?;
    let arr = match &root {
        Json::Arr(a) => a.as_slice(),
        _ => root
            .get("reads")
            .and_then(Json::as_arr)
            .ok_or_else(|| "reads: no reads array".to_string())?,
    };
    let mut reads = Vec::new();
    for r in arr {
        let id = r
            .get("id")
            .and_then(Json::as_str)
            .ok_or_else(|| "reads: entry without id".to_string())?
            .to_string();
        let after = r.get("after").and_then(Json::as_str).map(|s| s.to_string());
        let tokens = r.get("tokens").and_then(Json::as_i64).unwrap_or(0).max(0) as u32;
        reads.push(ReadRequest { id, after, tokens });
    }
    Ok(reads)
}

fn parse_now(text: &str) -> Result<i64, String> {
    if text == "now" {
        return SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs() as i64)
            .map_err(|e| e.to_string());
    }
    parse_iso_offset(text)
        .or_else(|| parse_pt_naive(text))
        .ok_or_else(|| format!("--now '{}' is not a time", text))
}

fn arg_value(args: &[String], name: &str) -> Option<String> {
    args.iter()
        .position(|a| a == name)
        .and_then(|i| args.get(i + 1))
        .cloned()
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let cmd = args.first().map(String::as_str).unwrap_or("");
    let rest: Vec<String> = args.iter().skip(1).cloned().collect();
    let code = match cmd {
        "plan" => run_plan(&rest),
        "batch" => run_batch(&rest),
        "estimate" => run_estimate(&rest),
        "" | "--help" | "-h" | "help" => {
            println!("{}", usage());
            0
        }
        other => {
            eprintln!("unknown command '{}'\n{}", other, usage());
            2
        }
    };
    std::process::exit(code);
}

fn run_plan(args: &[String]) -> i32 {
    let question = match arg_value(args, "--question") {
        Some(q) => q,
        None => {
            eprintln!("plan needs --question");
            return 2;
        }
    };
    let now = match arg_value(args, "--now") {
        Some(t) => match parse_now(&t) {
            Ok(v) => v,
            Err(e) => {
                eprintln!("{}", e);
                return 2;
            }
        },
        None => match parse_now("now") {
            Ok(v) => v,
            Err(_) => return 1,
        },
    };
    let ttl = arg_value(args, "--ttl")
        .and_then(|t| t.parse::<i64>().ok())
        .unwrap_or(DEFAULT_TTL_SECS);
    let reads = match arg_value(args, "--reads") {
        Some(path) => match read_json(&path).and_then(|j| parse_reads(&j.to_compact())) {
            Ok(r) => r,
            Err(e) => {
                eprintln!("{}", e);
                return 1;
            }
        },
        None => Vec::new(),
    };
    let signals: Vec<Signal> = match arg_value(args, "--signals") {
        Some(list) => {
            let mut out = Vec::new();
            for part in list.split(',').map(str::trim).filter(|s| !s.is_empty()) {
                match Signal::parse(part) {
                    Some(s) => out.push(s),
                    None => {
                        eprintln!("bad signal '{}'", part);
                        return 2;
                    }
                }
            }
            out
        }
        None => Vec::new(),
    };
    let cache_path = arg_value(args, "--cache");
    let mut cache = match &cache_path {
        Some(path) => match std::fs::read_to_string(path) {
            Ok(text) => match Json::parse(&text).and_then(|j| StatusCache::from_json(&j)) {
                Ok(c) => c,
                Err(e) => {
                    eprintln!("cache {}: {}", path, e);
                    return 1;
                }
            },
            Err(_) => StatusCache::new(),
        },
        None => StatusCache::new(),
    };
    let decision = match plan_turn(&question, now, &reads, &mut cache, &signals, ttl) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    if decision.store_after_read {
        if let Some(value) = arg_value(args, "--value") {
            wise_spend::remember_status(&mut cache, &question, &wise_spend::target_of(&reads), &value, now, ttl);
            if let Some(path) = &cache_path {
                if let Err(e) = std::fs::write(path, cache.to_json().to_pretty()) {
                    eprintln!("cache {}: {}", path, e);
                    return 1;
                }
            }
        }
    }
    println!("{}", decision.to_json().to_pretty());
    0
}

fn run_batch(args: &[String]) -> i32 {
    let path = match arg_value(args, "--reads") {
        Some(p) => p,
        None => {
            eprintln!("batch needs --reads");
            return 2;
        }
    };
    let reads = match std::fs::read_to_string(&path)
        .map_err(|e| format!("{}: {}", path, e))
        .and_then(|t| parse_reads(&t))
    {
        Ok(r) => r,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    match plan_batches(&reads) {
        Ok(waves) => {
            let mut root = Json::obj();
            root.insert(
                "waves",
                Json::Arr(
                    waves
                        .iter()
                        .map(|w| Json::Arr(w.iter().map(|s| Json::str(s)).collect()))
                        .collect(),
                ),
            );
            root.insert("wave_count", Json::Num(waves.len() as f64));
            println!("{}", root.to_pretty());
            0
        }
        Err(e) => {
            eprintln!("{}", e);
            1
        }
    }
}

fn run_estimate(args: &[String]) -> i32 {
    let path = match arg_value(args, "--scenario") {
        Some(p) => p,
        None => {
            eprintln!("estimate needs --scenario");
            return 2;
        }
    };
    let scenario = match read_json(&path).and_then(|j| Scenario::from_json(&j)) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    match estimate(&scenario) {
        Ok(e) => {
            if args.iter().any(|a| a == "--json") {
                println!("{}", e.to_json().to_pretty());
            } else {
                println!("{}", e.to_table());
            }
            0
        }
        Err(e) => {
            eprintln!("{}", e);
            1
        }
    }
}
