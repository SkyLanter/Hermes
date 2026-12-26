//! Wake snapshot collector: host-agnostic, read-only, deterministic where it matters.
//! Strict superset of the 15-min watcher fields plus wake-note, latest results, limits and nudges.

use crate::config::Config;
use crate::json::Json;
use crate::sha256::sha256_hex;
use crate::timept as tp;
use std::fs;
use std::path::Path;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

pub const SCHEMA: &str = "hermes-wake-snapshot/1";

pub fn now_unix() -> i64 {
    match SystemTime::now().duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_secs() as i64,
        Err(_) => 0,
    }
}

fn js(s: &str) -> Json {
    Json::Str(s.to_string())
}
fn jn(i: i64) -> Json {
    Json::Num(i as f64)
}
fn jb(b: bool) -> Json {
    Json::Bool(b)
}
fn jopt_s(v: Option<&str>) -> Json {
    match v {
        Some(s) => js(s),
        None => Json::Null,
    }
}
fn jopt_i(v: Option<i64>) -> Json {
    match v {
        Some(i) => jn(i),
        None => Json::Null,
    }
}
fn jopt_b(v: Option<bool>) -> Json {
    match v {
        Some(b) => jb(b),
        None => Json::Null,
    }
}
fn obj() -> Json {
    Json::obj()
}
fn arr(items: Vec<Json>) -> Json {
    Json::Arr(items)
}

fn trunc(s: &str, max: usize) -> String {
    let t = s.trim();
    if t.chars().count() <= max {
        t.to_string()
    } else {
        let mut out: String = t.chars().take(max).collect();
        out.push_str("...");
        out
    }
}

fn first_line(s: &str) -> String {
    trunc(s.lines().next().unwrap_or("").trim(), 200)
}

pub fn age_bucket(now: i64, ts: i64, fresh: i64, aging: i64) -> &'static str {
    let age = now - ts;
    if age <= fresh {
        "fresh"
    } else if age <= aging {
        "aging"
    } else {
        "stale"
    }
}

struct FileData {
    bytes: Vec<u8>,
    mtime: i64,
    text: String,
    corrupt_utf8: bool,
}

fn read_file(path: &str) -> Result<FileData, String> {
    let meta = fs::metadata(path).map_err(|e| {
        if e.kind() == std::io::ErrorKind::NotFound {
            "missing".to_string()
        } else {
            format!("metadata_error: {}", e.kind())
        }
    })?;
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let bytes = fs::read(path).map_err(|e| format!("read_error: {}", e.kind()))?;
    let (text, corrupt_utf8) = match std::str::from_utf8(&bytes) {
        Ok(s) => (s.to_string(), false),
        Err(_) => (String::from_utf8_lossy(&bytes).to_string(), true),
    };
    Ok(FileData {
        bytes,
        mtime,
        text,
        corrupt_utf8,
    })
}

fn first_existing(cands: &[String]) -> Option<String> {
    cands.iter().find(|p| Path::new(p.as_str()).exists()).cloned()
}

fn stamp_fields(j: &mut Json, path: &str, bytes: usize, sha: &str, mtime: i64) {
    j.insert("path", js(path));
    j.insert("bytes", jn(bytes as i64));
    j.insert("sha256", js(sha));
    j.insert("mtime_unix", jn(mtime));
    j.insert("mtime_pt", js(&tp::pt_datetime(mtime)));
}

fn hash_bytes(b: &[u8]) -> String {
    sha256_hex(b)
}

// ---------------------------------------------------------------- PRs

fn pr_from_json(repo: &str, v: &Json) -> Option<Json> {
    if v.as_obj().is_none() {
        return None;
    }
    let number = v.get("number").and_then(|x| x.as_i64())?;
    let mut o = obj();
    o.insert("repo", js(repo));
    o.insert("number", jn(number));
    o.insert("title", jopt_s(v.get("title").and_then(|x| x.as_str())));
    let draft = v
        .get("isDraft")
        .and_then(|x| x.as_bool())
        .or_else(|| v.get("is_draft").and_then(|x| x.as_bool()))
        .unwrap_or(false);
    o.insert("is_draft", jb(draft));
    o.insert("state", jopt_s(v.get("state").and_then(|x| x.as_str())));
    o.insert(
        "merge_state_status",
        jopt_s(v.get("mergeStateStatus").and_then(|x| x.as_str())),
    );
    o.insert("url", jopt_s(v.get("url").and_then(|x| x.as_str())));
    Some(o)
}

pub fn collect_prs(cfg: &Config) -> Json {
    let mut items: Vec<Json> = Vec::new();
    let mut errors: Vec<Json> = Vec::new();
    let mut all_ok = true;
    if let Some(path) = &cfg.pr_json_file {
        match read_file(path) {
            Ok(fd) => match Json::parse(&fd.text) {
                Ok(v) => {
                    let list = v
                        .as_arr()
                        .map(|a| a.to_vec())
                        .or_else(|| v.get("items").and_then(|x| x.as_arr()).map(|a| a.to_vec()))
                        .unwrap_or_default();
                    for pr in list {
                        let repo = pr
                            .get("repo")
                            .and_then(|x| x.as_str())
                            .map(|s| s.to_string())
                            .unwrap_or_else(|| cfg.pr_repos.first().cloned().unwrap_or_default());
                        if let Some(o) = pr_from_json(&repo, &pr) {
                            items.push(o);
                        }
                    }
                }
                Err(e) => {
                    all_ok = false;
                    let mut er = obj();
                    er.insert("repo", js(&path));
                    er.insert("error", js(&format!("corrupt pr json: {}", trunc(&e, 160))));
                    errors.push(er);
                }
            },
            Err(e) => {
                all_ok = false;
                let mut er = obj();
                er.insert("repo", js(&path));
                er.insert("error", js(&format!("pr_json_file {}", e)));
                errors.push(er);
            }
        }
    } else if !cfg.pr_repos.is_empty() {
        if !cfg.allow_network {
            all_ok = false;
            let mut er = obj();
            er.insert("repo", Json::Null);
            er.insert("error", js("network disabled by config"));
            errors.push(er);
        } else {
            let mut repos = cfg.pr_repos.clone();
            repos.sort();
            for repo in repos {
                let out = Command::new(&cfg.gh_bin)
                    .args([
                        "pr",
                        "list",
                        "-R",
                        &repo,
                        "--state",
                        "open",
                        "--json",
                        "number,title,isDraft,state,mergeStateStatus,url",
                        "--limit",
                        "50",
                    ])
                    .output();
                match out {
                    Ok(o) if o.status.success() => {
                        let stdout = String::from_utf8_lossy(&o.stdout).to_string();
                        match Json::parse(&stdout) {
                            Ok(Json::Arr(list)) => {
                                for pr in list {
                                    if let Some(x) = pr_from_json(&repo, &pr) {
                                        items.push(x);
                                    }
                                }
                            }
                            Ok(_) => {
                                all_ok = false;
                                let mut er = obj();
                                er.insert("repo", js(&repo));
                                er.insert("error", js("gh returned non-array json"));
                                errors.push(er);
                            }
                            Err(e) => {
                                all_ok = false;
                                let mut er = obj();
                                er.insert("repo", js(&repo));
                                er.insert("error", js(&format!("gh json parse: {}", trunc(&e, 160))));
                                errors.push(er);
                            }
                        }
                    }
                    Ok(o) => {
                        all_ok = false;
                        let msg = String::from_utf8_lossy(&o.stderr).to_string();
                        let mut er = obj();
                        er.insert("repo", js(&repo));
                        er.insert(
                            "error",
                            js(&format!("gh exit {}: {}", o.status.code().unwrap_or(-1), first_line(&msg))),
                        );
                        errors.push(er);
                    }
                    Err(e) => {
                        all_ok = false;
                        let mut er = obj();
                        er.insert("repo", js(&repo));
                        er.insert("error", js(&format!("gh not runnable: {}", e.kind())));
                        errors.push(er);
                    }
                }
            }
        }
    }
    items.sort_by(|a, b| {
        let ra = a.get("repo").and_then(|x| x.as_str()).unwrap_or("");
        let rb = b.get("repo").and_then(|x| x.as_str()).unwrap_or("");
        ra.cmp(rb).then(
            a.get("number")
                .and_then(|x| x.as_i64())
                .unwrap_or(0)
                .cmp(&b.get("number").and_then(|x| x.as_i64()).unwrap_or(0)),
        )
    });
    let mut o = obj();
    o.insert("present", jb(all_ok));
    o.insert("source", js(if cfg.pr_json_file.is_some() { "pr_json_file" } else { "gh" }));
    o.insert("repos", arr(cfg.pr_repos.iter().map(|r| js(r)).collect()));
    o.insert("count", jn(items.len() as i64));
    o.insert("items", arr(items));
    o.insert("errors", arr(errors));
    o
}

// ---------------------------------------------------------------- TO file

pub fn collect_to(cfg: &Config) -> Json {
    let first = cfg.to_files.first().cloned().unwrap_or_default();
    let mut o = obj();
    let Some(path) = first_existing(&cfg.to_files) else {
        o.insert("present", jb(false));
        o.insert("path", js(&first));
        o.insert("bytes", jn(0));
        o.insert("lines", jn(0));
        o.insert("sha256", js(""));
        o.insert("last_line", js(""));
        o.insert("corrupt_utf8", jb(false));
        o.insert("error", js("missing"));
        return o;
    };
    match read_file(&path) {
        Ok(fd) => {
            let lines = fd.text.lines().count();
            let last = fd
                .text
                .lines()
                .rev()
                .find(|l| !l.trim().is_empty())
                .map(|l| trunc(l, 200))
                .unwrap_or_default();
            o.insert("present", jb(true));
            stamp_fields(&mut o, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
            o.insert("lines", jn(lines as i64));
            o.insert("last_line", js(&last));
            o.insert("corrupt_utf8", jb(fd.corrupt_utf8));
            o.insert("error", Json::Null);
        }
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("bytes", jn(0));
            o.insert("lines", jn(0));
            o.insert("sha256", js(""));
            o.insert("last_line", js(""));
            o.insert("corrupt_utf8", jb(false));
            o.insert("error", js(&e));
        }
    }
    o
}

// ---------------------------------------------------------------- devices + router

fn detail_is_offline(detail: &str) -> bool {
    let l = detail.to_lowercase();
    let tokens: Vec<&str> = l
        .split(|c: char| !c.is_alphanumeric())
        .filter(|t| !t.is_empty())
        .collect();
    tokens.iter().any(|t| *t == "offline" || *t == "down" || *t == "off")
}

fn parse_ram_pct(detail: &str) -> Option<String> {
    let first = detail.split(',').next().unwrap_or("").trim();
    let num = first.strip_suffix("RAM").unwrap_or(first).trim();
    let num = num.strip_suffix('%').unwrap_or(num).trim();
    num.parse::<f64>().ok().map(|v| format!("{:.1}", v))
}

struct RouterStatus {
    present: bool,
    path: String,
    at: Option<String>,
    at_unix: Option<i64>,
    age_bucket: String,
    age_source: String,
    enabled: Option<bool>,
    queued: Option<i64>,
    queued_jobs: Vec<Json>,
    waiting_long: Option<i64>,
    scar_busy_flag: Option<bool>,
    devices: Vec<Json>,
    error: Option<String>,
}

fn load_router_status(cfg: &Config, now: i64) -> RouterStatus {
    let path = cfg.device_status.clone();
    let mut st = RouterStatus {
        present: false,
        path: path.clone(),
        at: None,
        at_unix: None,
        age_bucket: "missing".to_string(),
        age_source: "missing".to_string(),
        enabled: None,
        queued: None,
        queued_jobs: Vec::new(),
        waiting_long: None,
        scar_busy_flag: None,
        devices: Vec::new(),
        error: None,
    };
    let fd = match read_file(&path) {
        Ok(f) => f,
        Err(e) => {
            st.error = Some(e);
            return st;
        }
    };
    let body = match Json::parse(&fd.text) {
        Ok(b) => b,
        Err(e) => {
            st.error = Some(format!("corrupt json: {}", trunc(&e, 160)));
            return st;
        }
    };
    st.present = true;
    if let Some(a) = body.get("at").and_then(|x| x.as_str()) {
        st.at = Some(a.to_string());
        st.at_unix = tp::parse_pt_naive(a);
    }
    if let Some(ts) = st.at_unix {
        st.age_bucket = age_bucket(now, ts, cfg.router_fresh_secs, cfg.router_aging_secs).to_string();
        st.age_source = "at".to_string();
    } else {
        st.age_bucket = age_bucket(now, fd.mtime, cfg.router_fresh_secs, cfg.router_aging_secs).to_string();
        st.age_source = "mtime".to_string();
    }
    st.enabled = body.get("enabled").and_then(|x| x.as_bool());
    st.queued = body.get("queued").and_then(|x| x.as_i64());
    st.waiting_long = body.get("waiting_long").and_then(|x| x.as_i64());
    st.scar_busy_flag = body.get("scar_busy_flag").and_then(|x| x.as_bool());
    if let Some(qj) = body.get("queued_jobs").and_then(|x| x.as_arr()) {
        st.queued_jobs = qj.to_vec();
    }
    if let Some(map) = body.get("devices").and_then(|x| x.as_obj()) {
        for (name, value) in map {
            let detail = match value {
                Json::Str(s) => s.clone(),
                other => other.to_compact(),
            };
            let online = !detail_is_offline(&detail);
            let mut d = obj();
            d.insert("name", js(name));
            d.insert("online", jb(online));
            d.insert("status", js(if online { "online" } else { "offline" }));
            d.insert("detail", js(&trunc(&detail, 200)));
            d.insert("ram_pct", jopt_s(parse_ram_pct(&detail).as_deref()));
            st.devices.push(d);
        }
        st.devices.sort_by(|a, b| {
            let na = a.get("name").and_then(|x| x.as_str()).unwrap_or("");
            let nb = b.get("name").and_then(|x| x.as_str()).unwrap_or("");
            na.cmp(nb)
        });
    }
    st
}

pub fn collect_devices(cfg: &Config, now: i64) -> Json {
    let st = load_router_status(cfg, now);
    let mut o = obj();
    o.insert("present", jb(st.present));
    o.insert("path", js(&st.path));
    o.insert("file_at", jopt_s(st.at.as_deref()));
    o.insert("age_bucket", js(&st.age_bucket));
    o.insert("age_source", js(&st.age_source));
    o.insert("enabled", jopt_b(st.enabled));
    o.insert("count", jn(st.devices.len() as i64));
    o.insert("devices", arr(st.devices.clone()));
    o.insert("error", jopt_s(st.error.as_deref()));
    o
}

fn load_heartbeat(cfg: &Config, now: i64) -> Json {
    let path = cfg.router_heartbeat.clone();
    let mut o = obj();
    let fd = match read_file(&path) {
        Ok(f) => f,
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("age_bucket", js("missing"));
            o.insert("error", js(&e));
            return o;
        }
    };
    let body = match Json::parse(&fd.text) {
        Ok(b) => b,
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("age_bucket", js("missing"));
            o.insert("error", js(&format!("corrupt json: {}", trunc(&e, 160))));
            return o;
        }
    };
    let at_f = body.get("at").and_then(|x| x.as_f64());
    let at_unix = at_f.map(|f| f as i64);
    let (ts, age_source) = match at_unix {
        Some(t) => (t, "at"),
        None => (fd.mtime, "mtime"),
    };
    let bucket = age_bucket(now, ts, cfg.router_fresh_secs, cfg.router_aging_secs);
    o.insert("present", jb(true));
    o.insert("path", js(&path));
    o.insert("at_unix", jopt_i(at_unix));
    o.insert("age_bucket", js(bucket));
    o.insert("age_source", js(age_source));
    o.insert("running", jopt_i(body.get("running").and_then(|x| x.as_i64())));
    o.insert(
        "ram_pct",
        jopt_s(body.get("ram").and_then(|x| x.as_f64()).map(|v| format!("{:.1}", v)).as_deref()),
    );
    o.insert("busy_app", jopt_b(body.get("busy_app").and_then(|x| x.as_bool())));
    o.insert(
        "unreal_or_blender_running",
        jopt_b(body.get("unreal_or_blender_running").and_then(|x| x.as_bool())),
    );
    o.insert("pid", jopt_i(body.get("pid").and_then(|x| x.as_i64())));
    o.insert("error", Json::Null);
    o
}

pub fn collect_router(cfg: &Config, now: i64) -> Json {
    let st = load_router_status(cfg, now);
    let hb = load_heartbeat(cfg, now);
    let mut sf = obj();
    sf.insert("present", jb(st.present));
    sf.insert("path", js(&st.path));
    sf.insert("at", jopt_s(st.at.as_deref()));
    sf.insert("age_bucket", js(&st.age_bucket));
    sf.insert("age_source", js(&st.age_source));
    sf.insert("enabled", jopt_b(st.enabled));
    sf.insert("error", jopt_s(st.error.as_deref()));

    let hb_present = hb.get("present").and_then(|x| x.as_bool()).unwrap_or(false);
    let hb_bucket = hb.get("age_bucket").and_then(|x| x.as_str()).unwrap_or("missing");
    let router_running = hb_present && (hb_bucket == "fresh" || hb_bucket == "aging");

    let mut errors: Vec<Json> = Vec::new();
    if let Some(e) = st.error.as_deref() {
        errors.push(js(&format!("status_file: {}", e)));
    }
    if let Some(e) = hb.get("error").and_then(|x| x.as_str()) {
        errors.push(js(&format!("heartbeat: {}", e)));
    }
    let mut o = obj();
    o.insert("present", jb(st.present || hb_present));
    o.insert("router_running", jb(router_running));
    o.insert("heartbeat", hb);
    o.insert("status_file", sf);
    o.insert("queued", jopt_i(st.queued));
    o.insert("queued_jobs", arr(st.queued_jobs.clone()));
    o.insert("queued_jobs_count", jn(st.queued_jobs.len() as i64));
    o.insert("waiting_long", jopt_i(st.waiting_long));
    o.insert("scar_busy_flag", jopt_b(st.scar_busy_flag));
    o.insert("enabled", jopt_b(st.enabled));
    o.insert("errors", arr(errors));
    o
}

// ---------------------------------------------------------------- cron

pub fn collect_cron(cfg: &Config) -> Json {
    let first = cfg.cron_jobs.first().cloned().unwrap_or_default();
    let mut o = obj();
    let Some(path) = first_existing(&cfg.cron_jobs) else {
        o.insert("present", jb(false));
        o.insert("path", js(&first));
        o.insert("count", jn(0));
        o.insert("enabled_count", jn(0));
        o.insert("items", arr(vec![]));
        o.insert("error", js("missing"));
        return o;
    };
    let fd = match read_file(&path) {
        Ok(f) => f,
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("count", jn(0));
            o.insert("enabled_count", jn(0));
            o.insert("items", arr(vec![]));
            o.insert("error", js(&e));
            return o;
        }
    };
    let body = match Json::parse(&fd.text) {
        Ok(b) => b,
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("count", jn(0));
            o.insert("enabled_count", jn(0));
            o.insert("items", arr(vec![]));
            o.insert("error", js(&format!("corrupt json: {}", trunc(&e, 160))));
            return o;
        }
    };
    let list: Vec<Json> = match &body {
        Json::Arr(a) => a.clone(),
        _ => body
            .get("jobs")
            .and_then(|x| x.as_arr())
            .map(|a| a.to_vec())
            .unwrap_or_default(),
    };
    let mut items: Vec<Json> = Vec::new();
    for job in list {
        if job.as_obj().is_none() {
            continue;
        }
        let id = job
            .get("id")
            .and_then(|x| x.as_str())
            .or_else(|| job.get("job_id").and_then(|x| x.as_str()))
            .unwrap_or("")
            .to_string();
        let name = job
            .get("name")
            .and_then(|x| x.as_str())
            .or_else(|| job.get("title").and_then(|x| x.as_str()))
            .unwrap_or("")
            .to_string();
        let schedule = match job.get("schedule") {
            Some(Json::Str(s)) => s.clone(),
            Some(other) => other.to_compact(),
            None => String::new(),
        };
        let enabled = job.get("enabled").and_then(|x| x.as_bool()).unwrap_or(true);
        let paused = job.get("paused").and_then(|x| x.as_bool()).unwrap_or(false);
        let deliver = job.get("deliver").and_then(|x| x.as_str()).unwrap_or("");
        let monitor = job.get("monitor").and_then(|x| x.as_str()).unwrap_or("");
        let last_status = job
            .get("last_status")
            .and_then(|x| x.as_str())
            .unwrap_or("");
        let mut it = obj();
        it.insert("id", js(&id));
        it.insert("name", js(&name));
        it.insert("schedule", js(&trunc(&schedule, 120)));
        it.insert("enabled", jb(enabled));
        it.insert("paused", jb(paused));
        it.insert("deliver", js(deliver));
        it.insert("monitor", js(monitor));
        it.insert("last_status", js(last_status));
        items.push(it);
    }
    items.sort_by(|a, b| {
        let ia = a.get("id").and_then(|x| x.as_str()).unwrap_or("");
        let ib = b.get("id").and_then(|x| x.as_str()).unwrap_or("");
        ia.cmp(ib)
    });
    let enabled_count = items
        .iter()
        .filter(|it| it.get("enabled").and_then(|x| x.as_bool()).unwrap_or(false))
        .count();
    o.insert("present", jb(true));
    o.insert("path", js(&path));
    o.insert("count", jn(items.len() as i64));
    o.insert("enabled_count", jn(enabled_count as i64));
    o.insert("items", arr(items));
    o.insert("error", Json::Null);
    o
}

// ---------------------------------------------------------------- JOBS board

fn split_row(line: &str) -> Vec<String> {
    let t = line.trim();
    let t = t.strip_prefix('|').unwrap_or(t);
    let t = t.strip_suffix('|').unwrap_or(t);
    t.split('|').map(|c| c.trim().to_string()).collect()
}

fn is_sep_row(cells: &[String]) -> bool {
    !cells.is_empty()
        && cells
            .iter()
            .all(|c| !c.is_empty() && c.chars().all(|ch| ch == '-' || ch == ':' || ch == ' '))
}

fn find_col(header: &[String], names: &[&str]) -> Option<usize> {
    let low: Vec<String> = header.iter().map(|h| h.to_lowercase()).collect();
    for n in names {
        if let Some(i) = low.iter().position(|h| h == n) {
            return Some(i);
        }
    }
    for n in names {
        if let Some(i) = low.iter().position(|h| h.contains(n)) {
            return Some(i);
        }
    }
    None
}

fn date_prefix(s: &str) -> Option<String> {
    let t = s.trim();
    let b = t.as_bytes();
    if b.len() >= 10
        && b[4] == b'-'
        && b[7] == b'-'
        && b[..4].iter().all(|c| c.is_ascii_digit())
        && b[5..7].iter().all(|c| c.is_ascii_digit())
        && b[8..10].iter().all(|c| c.is_ascii_digit())
    {
        Some(t[..10].to_string())
    } else {
        None
    }
}

fn status_is_closed(status: &str) -> bool {
    let l = status.trim().to_lowercase();
    l.starts_with("done")
        || l.starts_with("closed")
        || l.starts_with("complete")
        || l.starts_with("cancelled")
        || l.starts_with("canceled")
}

pub fn collect_job_board(cfg: &Config, now: i64) -> Json {
    let path = cfg.jobs_md.clone();
    let today = tp::pt_date(now);
    let mut o = obj();
    o.insert("present", jb(false));
    o.insert("path", js(&path));
    o.insert("today_pt", js(&today));
    o.insert("bytes", jn(0));
    o.insert("sha256", js(""));
    o.insert("rows_count", jn(0));
    o.insert("rows", arr(vec![]));
    o.insert("flags_count", jn(0));
    o.insert("flags", arr(vec![]));
    o.insert("error", js("missing"));

    let fd = match read_file(&path) {
        Ok(f) => f,
        Err(e) => {
            o.insert("error", js(&e));
            return o;
        }
    };
    let mut header: Vec<String> = Vec::new();
    let mut raw_rows: Vec<Vec<String>> = Vec::new();
    for line in fd.text.lines() {
        let t = line.trim();
        if !t.starts_with('|') {
            continue;
        }
        let cells = split_row(t);
        if header.is_empty() {
            if is_sep_row(&cells) {
                continue;
            }
            header = cells;
            continue;
        }
        if is_sep_row(&cells) {
            continue;
        }
        if cells.iter().all(|c| c.is_empty()) {
            continue;
        }
        raw_rows.push(cells);
    }
    let c_id = find_col(&header, &["id"]);
    let c_goal = find_col(&header, &["goal"]);
    let c_owner = find_col(&header, &["owner"]);
    let c_status = find_col(&header, &["status"]);
    let c_updated = find_col(&header, &["updated"]);
    let c_due = find_col(&header, &["due"]);
    let c_next_check = find_col(&header, &["next check", "next_check"]);
    let c_needs_boss = find_col(&header, &["needs boss", "needs_boss"]);
    let c_next_step = find_col(&header, &["next step", "next_step"]);
    let c_proof = find_col(&header, &["proof"]);

    let getc = |cells: &Vec<String>, idx: Option<usize>| -> String {
        idx.and_then(|i| cells.get(i)).cloned().unwrap_or_default()
    };

    let mut rows: Vec<Json> = Vec::new();
    let mut flags: Vec<Json> = Vec::new();
    for cells in &raw_rows {
        let malformed = cells.len() != header.len();
        let id = getc(cells, c_id);
        let goal = getc(cells, c_goal);
        let owner = getc(cells, c_owner);
        let status = getc(cells, c_status);
        let updated = getc(cells, c_updated);
        let due = getc(cells, c_due);
        let next_check = getc(cells, c_next_check);
        let needs_boss = getc(cells, c_needs_boss);
        let next_step = getc(cells, c_next_step);
        let proof = getc(cells, c_proof);
        let closed = status_is_closed(&status);
        let mut row_flags: Vec<String> = Vec::new();
        let add_flag = |flag: &str, detail: &str, flags: &mut Vec<Json>, row_flags: &mut Vec<String>| {
            row_flags.push(flag.to_string());
            let mut f = obj();
            f.insert("row_id", js(&id));
            f.insert("flag", js(flag));
            f.insert("detail", js(&trunc(detail, 160)));
            flags.push(f);
        };
        if malformed {
            add_flag(
                "malformed_row",
                &format!("{} cells, header has {}", cells.len(), header.len()),
                &mut flags,
                &mut row_flags,
            );
        }
        if !closed {
            if let Some(up) = date_prefix(&updated) {
                if up.as_str() < today.as_str() {
                    add_flag("stale", &format!("updated {} is older than today {}", up, today), &mut flags, &mut row_flags);
                }
            }
            if let Some(d) = date_prefix(&due) {
                if d.as_str() < today.as_str() {
                    add_flag("overdue", &format!("due {} is before today {}", d, today), &mut flags, &mut row_flags);
                }
            }
            if let Some(nc) = date_prefix(&next_check) {
                if nc.as_str() <= today.as_str() {
                    add_flag("check_due", &format!("next check {} is due (today {})", nc, today), &mut flags, &mut row_flags);
                }
            }
            let sl = status.to_lowercase();
            let nsl = next_step.trim().to_lowercase();
            if sl.contains("blocked") && (nsl.is_empty() || nsl == "none" || nsl == "-" || nsl.starts_with("none")) {
                add_flag("blocked_without_next_step", "status says blocked and Next step is empty", &mut flags, &mut row_flags);
            }
        }
        let mut r = obj();
        r.insert("id", js(&id));
        r.insert("goal", js(&trunc(&goal, 200)));
        r.insert("owner", js(&trunc(&owner, 120)));
        r.insert("status", js(&trunc(&status, 200)));
        r.insert("updated", js(&updated));
        r.insert("due", js(&due));
        r.insert("next_check", js(&next_check));
        r.insert("needs_boss", js(&needs_boss));
        r.insert("next_step", js(&trunc(&next_step, 240)));
        r.insert("proof", js(&trunc(&proof, 240)));
        r.insert("malformed", jb(malformed));
        r.insert("closed", jb(closed));
        r.insert("flags", arr(row_flags.iter().map(|f| js(f)).collect()));
        rows.push(r);
    }
    rows.sort_by(|a, b| {
        let ia = a.get("id").and_then(|x| x.as_str()).unwrap_or("");
        let ib = b.get("id").and_then(|x| x.as_str()).unwrap_or("");
        ia.cmp(ib)
    });
    flags.sort_by(|a, b| {
        let ia = a.get("row_id").and_then(|x| x.as_str()).unwrap_or("");
        let ib = b.get("row_id").and_then(|x| x.as_str()).unwrap_or("");
        let fa = a.get("flag").and_then(|x| x.as_str()).unwrap_or("");
        let fb = b.get("flag").and_then(|x| x.as_str()).unwrap_or("");
        ia.cmp(ib).then(fa.cmp(fb))
    });

    o.insert("present", jb(true));
    stamp_fields(&mut o, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
    // stamp_fields inserted path/bytes/sha/mtime; insert remaining after
    o.insert("rows_count", jn(rows.len() as i64));
    o.insert("rows", arr(rows));
    o.insert("flags_count", jn(flags.len() as i64));
    o.insert("flags", arr(flags));
    o.insert("error", Json::Null);
    o
}

// ---------------------------------------------------------------- GOALS

pub fn collect_goals(cfg: &Config) -> Json {
    let first = cfg.goals_files.first().cloned().unwrap_or_default();
    let mut o = obj();
    let Some(path) = first_existing(&cfg.goals_files) else {
        o.insert("present", jb(false));
        o.insert("path", js(&first));
        o.insert("bytes", jn(0));
        o.insert("lines", jn(0));
        o.insert("sha256", js(""));
        o.insert("items_count", jn(0));
        o.insert("items", arr(vec![]));
        o.insert("error", js("missing"));
        return o;
    };
    match read_file(&path) {
        Ok(fd) => {
            let mut items: Vec<Json> = Vec::new();
            for line in fd.text.lines() {
                let t = line.trim();
                let text = if let Some(rest) = t.strip_prefix('#') {
                    Some(rest.trim_start_matches('#').trim().to_string())
                } else if let Some(rest) = t.strip_prefix("- ").or_else(|| t.strip_prefix("* ")) {
                    Some(rest.trim().to_string())
                } else {
                    None
                };
                if let Some(txt) = text {
                    if !txt.is_empty() && items.len() < 80 {
                        let mut it = obj();
                        it.insert("text", js(&trunc(&txt, 200)));
                        items.push(it);
                    }
                }
            }
            o.insert("present", jb(true));
            stamp_fields(&mut o, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
            o.insert("lines", jn(fd.text.lines().count() as i64));
            o.insert("items_count", jn(items.len() as i64));
            o.insert("items", arr(items));
            o.insert("error", Json::Null);
        }
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("bytes", jn(0));
            o.insert("lines", jn(0));
            o.insert("sha256", js(""));
            o.insert("items_count", jn(0));
            o.insert("items", arr(vec![]));
            o.insert("error", js(&e));
        }
    }
    o
}

// ---------------------------------------------------------------- orchestrator / manager results

pub fn collect_orchestrator_results(cfg: &Config) -> Json {
    let first = cfg.orchestrator_results.first().cloned().unwrap_or_default();
    let mut o = obj();
    let Some(path) = first_existing(&cfg.orchestrator_results) else {
        o.insert("present", jb(false));
        o.insert("path", js(&first));
        o.insert("bytes", jn(0));
        o.insert("sha256", js(""));
        o.insert("count", jn(0));
        o.insert("total_entries", jn(0));
        o.insert("items", arr(vec![]));
        o.insert("error", js("missing"));
        return o;
    };
    match read_file(&path) {
        Ok(fd) => {
            let mut entries: Vec<(String, String, Option<String>)> = Vec::new();
            for line in fd.text.lines() {
                let t = line.trim();
                if let Some(rest) = t.strip_prefix("## ") {
                    let rest = rest.trim();
                    let mut parts = rest.splitn(2, char::is_whitespace);
                    let id = parts.next().unwrap_or("").trim_end_matches(':').to_string();
                    let title = parts.next().unwrap_or("").trim().to_string();
                    entries.push((id, title, None));
                } else if let Some(last) = entries.last_mut() {
                    if last.2.is_none() {
                        let l = t.to_lowercase();
                        if l.starts_with("verdict:") {
                            let v = t.splitn(2, ':').nth(1).unwrap_or("").trim();
                            last.2 = Some(trunc(v, 120));
                        }
                    }
                }
            }
            let total = entries.len();
            if entries.len() > 10 {
                entries.drain(0..entries.len() - 10);
            }
            let mut items: Vec<Json> = Vec::new();
            for (id, title, verdict) in entries {
                let mut it = obj();
                it.insert("id", js(&id));
                it.insert("title", js(&trunc(&title, 160)));
                it.insert("verdict", jopt_s(verdict.as_deref()));
                items.push(it);
            }
            o.insert("present", jb(true));
            stamp_fields(&mut o, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
            o.insert("count", jn(items.len() as i64));
            o.insert("total_entries", jn(total as i64));
            o.insert("items", arr(items));
            o.insert("error", Json::Null);
        }
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("bytes", jn(0));
            o.insert("sha256", js(""));
            o.insert("count", jn(0));
            o.insert("total_entries", jn(0));
            o.insert("items", arr(vec![]));
            o.insert("error", js(&e));
        }
    }
    o
}

// ---------------------------------------------------------------- fleet refresh

pub fn collect_fleet(cfg: &Config, now: i64) -> Json {
    let first = cfg.fleet_md.first().cloned().unwrap_or_default();
    let mut o = obj();
    let Some(path) = first_existing(&cfg.fleet_md) else {
        o.insert("present", jb(false));
        o.insert("path", js(&first));
        o.insert("bytes", jn(0));
        o.insert("sha256", js(""));
        o.insert("updated_text", js(""));
        o.insert("updated_age_bucket", js("missing"));
        o.insert("active_recurring", js(""));
        o.insert("bots", arr(vec![]));
        o.insert("schedules", arr(vec![]));
        o.insert("router_line", js(""));
        o.insert("error", js("missing"));
        return o;
    };
    match read_file(&path) {
        Ok(fd) => {
            let mut updated_text = String::new();
            let mut updated_bucket = "missing".to_string();
            let mut active_recurring = String::new();
            let mut router_line = String::new();
            let mut bots: Vec<Json> = Vec::new();
            let mut schedules: Vec<Json> = Vec::new();
            for line in fd.text.lines() {
                let t = line.trim();
                if let Some(rest) = t.strip_prefix("Updated:") {
                    updated_text = trunc(rest.trim(), 120);
                    if let Some(ts) = tp::parse_pt_naive(&updated_text) {
                        updated_bucket = age_bucket(now, ts, cfg.fleet_fresh_secs, cfg.fleet_aging_secs).to_string();
                    }
                } else if t.starts_with("Active recurring jobs:") {
                    active_recurring = trunc(t, 120);
                } else if t.starts_with("* Router status at") {
                    router_line = trunc(t, 160);
                } else if let Some(rest) = t.strip_prefix("* ") {
                    if let Some((name, detail)) = rest.split_once(':') {
                        {
                            let mut it = obj();
                            it.insert("name", js(trunc(name, 80).as_str()));
                            it.insert("detail", js(&trunc(detail, 160)));
                            if detail.to_lowercase().contains("delivery") {
                                schedules.push(it);
                            } else {
                                bots.push(it);
                            }
                        }
                    }
                }
            }
            bots.sort_by(|a, b| {
                a.get("name").and_then(|x| x.as_str()).unwrap_or("").cmp(
                    b.get("name").and_then(|x| x.as_str()).unwrap_or(""),
                )
            });
            schedules.sort_by(|a, b| {
                a.get("name").and_then(|x| x.as_str()).unwrap_or("").cmp(
                    b.get("name").and_then(|x| x.as_str()).unwrap_or(""),
                )
            });
            o.insert("present", jb(true));
            stamp_fields(&mut o, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
            o.insert("updated_text", js(&updated_text));
            o.insert("updated_age_bucket", js(&updated_bucket));
            o.insert("active_recurring", js(&active_recurring));
            o.insert("bots", arr(bots));
            o.insert("schedules", arr(schedules));
            o.insert("router_line", js(&router_line));
            o.insert("error", Json::Null);
        }
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("bytes", jn(0));
            o.insert("sha256", js(""));
            o.insert("updated_text", js(""));
            o.insert("updated_age_bucket", js("missing"));
            o.insert("active_recurring", js(""));
            o.insert("bots", arr(vec![]));
            o.insert("schedules", arr(vec![]));
            o.insert("router_line", js(""));
            o.insert("error", js(&e));
        }
    }
    o
}

// ---------------------------------------------------------------- latest results

fn find_verdict(text: &str) -> Option<String> {
    for line in text.lines() {
        let t = line.trim();
        let l = t.to_lowercase();
        if l.starts_with("verdict:") {
            let v = t.splitn(2, ':').nth(1).unwrap_or("").trim();
            return Some(trunc(v, 120));
        }
    }
    None
}

pub fn collect_latest_results(cfg: &Config) -> Json {
    let dir = cfg.results_dir.clone();
    let mut o = obj();
    let mut items: Vec<Json> = Vec::new();
    let mut newest_job = String::new();
    let mut newest_mtime: Option<i64> = None;
    let rd = match fs::read_dir(&dir) {
        Ok(r) => r,
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("dir", js(&dir));
            o.insert("count_total", jn(0));
            o.insert("items", arr(vec![]));
            o.insert("newest_job", js(""));
            o.insert("newest_mtime_unix", Json::Null);
            o.insert("error", js(&format!("dir_error: {}", e.kind())));
            return o;
        }
    };
    let mut entries: Vec<(i64, String, u64, Option<String>)> = Vec::new();
    for ent in rd.flatten() {
        let path = ent.path();
        if !path.is_dir() {
            continue;
        }
        let job = ent.file_name().to_string_lossy().to_string();
        let rp = path.join("result.md");
        if !rp.exists() {
            continue;
        }
        if let Ok(meta) = fs::metadata(&rp) {
            let mtime = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_secs() as i64)
                .unwrap_or(0);
            let bytes = meta.len();
            let verdict = fs::read(&rp)
                .ok()
                .map(|b| String::from_utf8_lossy(&b).to_string())
                .and_then(|t| find_verdict(&t));
            entries.push((mtime, job, bytes, verdict));
        }
    }
    let total = entries.len();
    entries.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
    if let Some(first) = entries.first() {
        newest_job = first.1.clone();
        newest_mtime = Some(first.0);
    }
    for (mtime, job, bytes, verdict) in entries.into_iter().take(cfg.latest_results_max) {
        let mut it = obj();
        it.insert("job", js(&job));
        it.insert("path", js(&format!("{}/result.md", job)));
        it.insert("mtime_unix", jn(mtime));
        it.insert("mtime_pt", js(&tp::pt_datetime(mtime)));
        it.insert("bytes", jn(bytes as i64));
        it.insert("verdict", jopt_s(verdict.as_deref()));
        items.push(it);
    }
    o.insert("present", jb(true));
    o.insert("dir", js(&dir));
    o.insert("count_total", jn(total as i64));
    o.insert("items", arr(items));
    o.insert("newest_job", js(&newest_job));
    o.insert("newest_mtime_unix", jopt_i(newest_mtime));
    o.insert("error", Json::Null);
    o
}

// ---------------------------------------------------------------- wake note

pub fn collect_wake_note(cfg: &Config) -> Json {
    let path = cfg.wake_note.clone();
    let mut o = obj();
    let fd = match read_file(&path) {
        Ok(f) => f,
        Err(e) => {
            o.insert("present", jb(false));
            o.insert("path", js(&path));
            o.insert("bytes", jn(0));
            o.insert("sha256", js(""));
            o.insert("corrupt_utf8", jb(false));
            o.insert("has_priorities", jb(false));
            o.insert("has_tasks", jb(false));
            o.insert("has_background_qol", jb(false));
            o.insert("has_last_session_notes", jb(false));
            o.insert("checkbox_count", jn(0));
            o.insert("tasks_bullet_count", jn(0));
            o.insert("error", js(&e));
            return o;
        }
    };
    let mut has_pri = false;
    let mut has_tasks = false;
    let mut has_bg = false;
    let mut has_notes = false;
    let mut checkbox_count = 0i64;
    let mut tasks_bullet_count = 0i64;
    let mut section = 0u8; // 1 pri, 2 tasks, 3 bg, 4 notes
    for line in fd.text.lines() {
        let t = line.trim();
        if t.starts_with('#') {
            let l = t.trim_start_matches('#').trim().to_lowercase();
            if l.contains("priorit") {
                section = 1;
                has_pri = true;
            } else if l.contains("task") || l.contains("todo") || l.contains("to-do") {
                section = 2;
                has_tasks = true;
            } else if l.contains("background") || l.contains("quality") {
                section = 3;
                has_bg = true;
            } else if l.contains("last session") || l.contains("session notes") || l.contains("notes from last") {
                section = 4;
                has_notes = true;
            } else {
                section = 0;
            }
            continue;
        }
        if t.starts_with("- [ ]") || t.starts_with("- [x]") || t.starts_with("- [X]") {
            checkbox_count += 1;
        } else if t.starts_with("- ") || t.starts_with("* ") {
            if section == 2 {
                tasks_bullet_count += 1;
            }
        }
    }
    o.insert("present", jb(true));
    stamp_fields(&mut o, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
    o.insert("corrupt_utf8", jb(fd.corrupt_utf8));
    o.insert("has_priorities", jb(has_pri));
    o.insert("has_tasks", jb(has_tasks));
    o.insert("has_background_qol", jb(has_bg));
    o.insert("has_last_session_notes", jb(has_notes));
    o.insert("checkbox_count", jn(checkbox_count));
    o.insert("tasks_bullet_count", jn(tasks_bullet_count));
    o.insert("error", Json::Null);
    o
}

// ---------------------------------------------------------------- limits

fn parse_kv(text: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for line in text.lines() {
        if let Some((k, v)) = line.split_once('=') {
            out.push((k.trim().to_lowercase(), v.trim().to_string()));
        }
    }
    out
}

fn kv_get(kv: &[(String, String)], key: &str) -> Option<String> {
    kv.iter().find(|(k, _)| k == key).map(|(_, v)| v.clone())
}

pub fn collect_limits(cfg: &Config, now: i64) -> Json {
    let first_c = cfg.limits_claude.first().cloned().unwrap_or_default();
    let mut claude = obj();
    match first_existing(&cfg.limits_claude) {
        None => {
            claude.insert("present", jb(false));
            claude.insert("path", js(&first_c));
            claude.insert("age_bucket", js("missing"));
            claude.insert("error", js("missing"));
        }
        Some(path) => match read_file(&path) {
            Ok(fd) => {
                let kv = parse_kv(&fd.text);
                claude.insert("present", jb(true));
                stamp_fields(&mut claude, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
                claude.insert(
                    "age_bucket",
                    js(age_bucket(now, fd.mtime, cfg.limits_fresh_secs, cfg.limits_aging_secs)),
                );
                for key in [
                    "read_at_pt",
                    "source",
                    "five_hour_used",
                    "five_hour_resets_at_pt",
                    "seven_day_used",
                    "seven_day_resets_at_pt",
                    "note",
                ] {
                    claude.insert(key, jopt_s(kv_get(&kv, key).as_deref()));
                }
                claude.insert("corrupt_utf8", jb(fd.corrupt_utf8));
                claude.insert("error", Json::Null);
            }
            Err(e) => {
                claude.insert("present", jb(false));
                claude.insert("path", js(&path));
                claude.insert("age_bucket", js("missing"));
                claude.insert("error", js(&e));
            }
        },
    }

    let first_o = cfg.limits_opencode.first().cloned().unwrap_or_default();
    let mut opencode = obj();
    match first_existing(&cfg.limits_opencode) {
        None => {
            opencode.insert("present", jb(false));
            opencode.insert("path", js(&first_o));
            opencode.insert("age_bucket", js("missing"));
            opencode.insert("excerpt", js(""));
            opencode.insert("error", js("missing"));
        }
        Some(path) => match read_file(&path) {
            Ok(fd) => {
                opencode.insert("present", jb(true));
                stamp_fields(&mut opencode, &path, fd.bytes.len(), &hash_bytes(&fd.bytes), fd.mtime);
                opencode.insert(
                    "age_bucket",
                    js(age_bucket(now, fd.mtime, cfg.limits_fresh_secs, cfg.limits_aging_secs)),
                );
                opencode.insert("excerpt", js(&trunc(&fd.text, 300)));
                opencode.insert("error", Json::Null);
            }
            Err(e) => {
                opencode.insert("present", jb(false));
                opencode.insert("path", js(&path));
                opencode.insert("age_bucket", js("missing"));
                opencode.insert("excerpt", js(""));
                opencode.insert("error", js(&e));
            }
        },
    }
    let mut o = obj();
    o.insert("claude", claude);
    o.insert("opencode", opencode);
    o
}

// ---------------------------------------------------------------- nudges

pub fn collect_nudges(cfg: &Config, now: i64, latest_results: &Json) -> Json {
    let first = cfg.orchestrator_inbox.first().cloned().unwrap_or_default();
    let mut o = obj();
    let mut present = false;
    let mut count = 0usize;
    let mut latest = String::new();
    let mut latest_mtime: Option<i64> = None;
    let mut bucket = "missing".to_string();
    if let Some(dir) = first_existing(&cfg.orchestrator_inbox) {
        if let Ok(rd) = fs::read_dir(&dir) {
            present = true;
            let mut files: Vec<(i64, String)> = Vec::new();
            for ent in rd.flatten() {
                if ent.path().is_file() {
                    let name = ent.file_name().to_string_lossy().to_string();
                    let mtime = ent
                        .metadata()
                        .ok()
                        .and_then(|m| m.modified().ok())
                        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                        .map(|d| d.as_secs() as i64)
                        .unwrap_or(0);
                    files.push((mtime, name));
                }
            }
            count = files.len();
            files.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
            if let Some((m, n)) = files.first() {
                latest = n.clone();
                latest_mtime = Some(*m);
                bucket = age_bucket(now, *m, cfg.router_fresh_secs, cfg.router_aging_secs).to_string();
            }
        }
    }
    let res_job = latest_results
        .get("newest_job")
        .and_then(|x| x.as_str())
        .unwrap_or("")
        .to_string();
    let res_mtime = latest_results.get("newest_mtime_unix").and_then(|x| x.as_i64());
    o.insert("inbox_present", jb(present));
    o.insert("inbox_dir", js(&first));
    o.insert("inbox_count", jn(count as i64));
    o.insert("inbox_latest", js(&latest));
    o.insert("inbox_latest_mtime_unix", jopt_i(latest_mtime));
    o.insert("inbox_latest_age_bucket", js(&bucket));
    o.insert("results_latest_job", js(&res_job));
    o.insert("results_latest_mtime_unix", jopt_i(res_mtime));
    o
}

// ---------------------------------------------------------------- canonical hash, snapshot, diff

pub fn canonical_json(v: &Json) -> String {
    match v {
        Json::Obj(entries) => {
            let mut e: Vec<&(String, Json)> = entries.iter().collect();
            e.sort_by(|a, b| a.0.cmp(&b.0));
            let mut out = String::from("{");
            for (i, (k, val)) in e.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                out.push_str(&Json::Str((*k).clone()).to_compact());
                out.push(':');
                out.push_str(&canonical_json(val));
            }
            out.push('}');
            out
        }
        Json::Arr(a) => {
            let mut out = String::from("[");
            for (i, val) in a.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                out.push_str(&canonical_json(val));
            }
            out.push(']');
            out
        }
        other => other.to_compact(),
    }
}

const VOLATILE_KEYS: &[&str] = &[
    "collected_at_pt",
    "collected_at_unix",
    "stable_hash",
    "mtime_unix",
    "mtime_pt",
    "at_unix",
    "at",
    "file_at",
    "read_at_pt",
    "updated_text",
    "router_line",
    "today_pt",
    "cache",
    "status_fresh",
    "status_as_of_pt",
];

fn keep_keys(v: &Json, keys: &[&str]) -> Json {
    let mut o = obj();
    for k in keys {
        if let Some(x) = v.get(k) {
            o.insert(k, x.clone());
        }
    }
    o
}

fn strip_volatile(v: &Json) -> Json {
    match v {
        Json::Obj(entries) => {
            let mut o = obj();
            for (k, val) in entries {
                if VOLATILE_KEYS.contains(&k.as_str()) {
                    continue;
                }
                o.insert(k, strip_volatile(val));
            }
            o
        }
        Json::Arr(a) => Json::Arr(a.iter().map(strip_volatile).collect()),
        other => other.clone(),
    }
}

/// View used for stable_hash and change detection: drops clocks, raw mtimes,
/// per-second heartbeat numbers and device RAM/job text so a quiet tick hashes
/// the same. Meaningful state (online/offline, queued, rows, flags, verdicts,
/// freshness buckets, busy flags) stays in.
pub fn hash_view(snapshot: &Json) -> Json {
    let mut v = strip_volatile(snapshot);
    if let Some(dev_sec) = v.get("devices").cloned() {
        let mut dsec = dev_sec;
        if let Some(list) = dsec.get("devices").and_then(|x| x.as_arr()) {
            let compact: Vec<Json> = list
                .iter()
                .map(|d| keep_keys(d, &["name", "online", "status"]))
                .collect();
            dsec.insert("devices", arr(compact));
        }
        v.insert("devices", dsec);
    }
    // Fleet.md and the Claude limit file embed their own refresh timestamp in the
    // file bytes, so their content hash moves when only the clock rolls. Drop it
    // from the change hash; their parsed fields still carry real state.
    if let Some(fsec) = v.get("fleet_refresh").cloned() {
        let mut fs2 = obj();
        if let Some(entries) = fsec.as_obj() {
            for (k, val) in entries {
                if k != "sha256" {
                    fs2.insert(k, val.clone());
                }
            }
        }
        v.insert("fleet_refresh", fs2);
    }
    if let Some(lsec) = v.get("limits").cloned() {
        let mut l2 = lsec;
        if let Some(csec) = l2.get("claude").cloned() {
            let mut c2 = obj();
            if let Some(entries) = csec.as_obj() {
                for (k, val) in entries {
                    if k != "sha256" {
                        c2.insert(k, val.clone());
                    }
                }
            }
            l2.insert("claude", c2);
        }
        v.insert("limits", l2);
    }
    if let Some(rsec) = v.get("router").cloned() {
        let mut rs = rsec;
        if let Some(hb) = rs.get("heartbeat").cloned() {
            let mut hb2 = keep_keys(&hb, &["present", "path", "age_bucket", "age_source", "busy_app", "unreal_or_blender_running", "pid", "error"]);
            if hb2.as_obj().is_none() {
                hb2 = hb.clone();
            }
            rs.insert("heartbeat", hb2);
        }
        v.insert("router", rs);
    }
    v
}

pub fn changed_fields(prev: &Json, cur: &Json) -> Vec<String> {
    let ph = prev.get("stable_hash").and_then(|x| x.as_str());
    let ch = cur.get("stable_hash").and_then(|x| x.as_str());
    if ph.is_some() && ph == ch {
        return vec![];
    }
    let p = hash_view(prev);
    let c = hash_view(cur);
    let mut keys: Vec<String> = Vec::new();
    if let Some(e) = p.as_obj() {
        for (k, _) in e {
            keys.push(k.clone());
        }
    }
    if let Some(e) = c.as_obj() {
        for (k, _) in e {
            if !keys.contains(k) {
                keys.push(k.clone());
            }
        }
    }
    keys.sort();
    let mut out = Vec::new();
    for k in keys {
        let pv = p.get(&k);
        let cv = c.get(&k);
        let same = match (pv, cv) {
            (Some(a), Some(b)) => canonical_json(a) == canonical_json(b),
            (None, None) => true,
            _ => false,
        };
        if !same {
            out.push(k);
        }
    }
    out
}

pub fn build_sources(
    cfg: &Config,
    prs: &Json,
    to: &Json,
    devices: &Json,
    router: &Json,
    cron: &Json,
    job_board: &Json,
    goals: &Json,
    orch: &Json,
    fleet: &Json,
    latest: &Json,
    wake: &Json,
    limits: &Json,
    nudges: &Json,
) -> Json {
    let mut src: Vec<Json> = Vec::new();
    let err_of = |sec: &Json| sec.get("error").and_then(|x| x.as_str()).unwrap_or("").to_string();
    let path_of = |sec: &Json, k: &str| sec.get(k).and_then(|x| x.as_str()).unwrap_or("").to_string();
    let pres = |sec: &Json| sec.get("present").and_then(|x| x.as_bool()).unwrap_or(false);
    let add_src = |src: &mut Vec<Json>, name: &str, present: bool, path: &str, error: &str| {
        let mut s = obj();
        s.insert("name", js(name));
        s.insert("path", js(path));
        s.insert("present", jb(present));
        s.insert("error", js(error));
        src.push(s);
    };
    let pr_path = cfg
        .pr_json_file
        .clone()
        .unwrap_or_else(|| format!("gh pr list: {}", cfg.pr_repos.join(",")));
    add_src(&mut src, "prs", pres(&prs), &pr_path, "");
    add_src(&mut src, "to", pres(&to), &path_of(&to, "path"), &err_of(&to));
    add_src(&mut src, "device_status", pres(&devices), &path_of(&devices, "path"), &err_of(&devices));
    add_src(
        &mut src,
        "router_heartbeat",
        g(&router, &["heartbeat", "present"]).and_then(|x| x.as_bool()).unwrap_or(false),
        g(&router, &["heartbeat", "path"]).and_then(|x| x.as_str()).unwrap_or(""),
        g(&router, &["heartbeat", "error"]).and_then(|x| x.as_str()).unwrap_or(""),
    );
    add_src(
        &mut src,
        "router_status_file",
        g(&router, &["status_file", "present"]).and_then(|x| x.as_bool()).unwrap_or(false),
        g(&router, &["status_file", "path"]).and_then(|x| x.as_str()).unwrap_or(""),
        g(&router, &["status_file", "error"]).and_then(|x| x.as_str()).unwrap_or(""),
    );
    add_src(&mut src, "cron", pres(&cron), &path_of(&cron, "path"), &err_of(&cron));
    add_src(&mut src, "job_board", pres(&job_board), &path_of(&job_board, "path"), &err_of(&job_board));
    add_src(&mut src, "goals", pres(&goals), &path_of(&goals, "path"), &err_of(&goals));
    add_src(&mut src, "orchestrator_results", pres(&orch), &path_of(&orch, "path"), &err_of(&orch));
    add_src(&mut src, "fleet_refresh", pres(&fleet), &path_of(&fleet, "path"), &err_of(&fleet));
    add_src(&mut src, "latest_results", pres(&latest), &path_of(&latest, "dir"), &err_of(&latest));
    add_src(&mut src, "wake_note", pres(&wake), &path_of(&wake, "path"), &err_of(&wake));
    add_src(
        &mut src,
        "limits_claude",
        g(&limits, &["claude", "present"]).and_then(|x| x.as_bool()).unwrap_or(false),
        g(&limits, &["claude", "path"]).and_then(|x| x.as_str()).unwrap_or(""),
        g(&limits, &["claude", "error"]).and_then(|x| x.as_str()).unwrap_or(""),
    );
    add_src(
        &mut src,
        "limits_opencode",
        g(&limits, &["opencode", "present"]).and_then(|x| x.as_bool()).unwrap_or(false),
        g(&limits, &["opencode", "path"]).and_then(|x| x.as_str()).unwrap_or(""),
        g(&limits, &["opencode", "error"]).and_then(|x| x.as_str()).unwrap_or(""),
    );
    add_src(
        &mut src,
        "nudge_inbox",
        g(&nudges, &["inbox_present"]).and_then(|x| x.as_bool()).unwrap_or(false),
        g(&nudges, &["inbox_dir"]).and_then(|x| x.as_str()).unwrap_or(""),
        "",
    );
    arr(src)
}

fn fill_data(
    t: &mut Json,
    prs: &Json,
    to: &Json,
    devices: &Json,
    router: &Json,
    cron: &Json,
    job_board: &Json,
    goals: &Json,
    orch: &Json,
    fleet: &Json,
    latest: &Json,
    wake: &Json,
    limits: &Json,
    nudges: &Json,
    sources: &Json,
) {
    t.insert("prs", prs.clone());
    t.insert("to", to.clone());
    t.insert("devices", devices.clone());
    t.insert("router", router.clone());
    t.insert("cron", cron.clone());
    t.insert("job_board", job_board.clone());
    t.insert("goals", goals.clone());
    t.insert("orchestrator_results", orch.clone());
    t.insert("manager_results", orch.clone());
    t.insert("fleet_refresh", fleet.clone());
    t.insert("latest_results", latest.clone());
    t.insert("wake_note", wake.clone());
    t.insert("limits", limits.clone());
    t.insert("nudges", nudges.clone());
    t.insert("sources", sources.clone());
}

pub fn hostname() -> String {
    std::env::var("COMPUTERNAME")
        .ok()
        .filter(|s| !s.is_empty())
        .or_else(|| std::env::var("HOSTNAME").ok().filter(|s| !s.is_empty()))
        .unwrap_or_else(|| "unknown".to_string())
}

pub fn collect(cfg: &Config, now: i64) -> Json {
    let prs = collect_prs(cfg);
    let to = collect_to(cfg);
    let devices = collect_devices(cfg, now);
    let router = collect_router(cfg, now);
    let cron = collect_cron(cfg);
    let job_board = collect_job_board(cfg, now);
    let goals = collect_goals(cfg);
    let orch = collect_orchestrator_results(cfg);
    let fleet = collect_fleet(cfg, now);
    let latest = collect_latest_results(cfg);
    let wake = collect_wake_note(cfg);
    let limits = collect_limits(cfg, now);
    let nudges = collect_nudges(cfg, now, &latest);

    let sources = build_sources(
        cfg, &prs, &to, &devices, &router, &cron, &job_board, &goals, &orch, &fleet, &latest, &wake,
        &limits, &nudges,
    );

    let mut stable = obj();
    stable.insert("schema", js(SCHEMA));
    stable.insert("host", js(&hostname()));
    fill_data(
        &mut stable, &prs, &to, &devices, &router, &cron, &job_board, &goals, &orch, &fleet, &latest,
        &wake, &limits, &nudges, &sources,
    );
    let stable_hash = sha256_hex(canonical_json(&hash_view(&stable)).as_bytes());

    let mut snap = obj();
    snap.insert("schema", js(SCHEMA));
    snap.insert("collected_at_pt", js(&tp::pt_datetime(now)));
    snap.insert("collected_at_unix", jn(now));
    snap.insert("host", js(&hostname()));
    snap.insert("stable_hash", js(&stable_hash));
    fill_data(
        &mut snap, &prs, &to, &devices, &router, &cron, &job_board, &goals, &orch, &fleet, &latest,
        &wake, &limits, &nudges, &sources,
    );
    snap
}

// ---------------------------------------------------------------- summary lines

fn g<'a>(v: &'a Json, path: &[&str]) -> Option<&'a Json> {
    let mut cur = v;
    for k in path {
        cur = cur.get(k)?;
    }
    Some(cur)
}

pub fn summary_lines(snap: &Json) -> Vec<String> {
    let mut out = Vec::new();
    let prs = g(snap, &["prs", "items"]).and_then(|x| x.as_arr()).unwrap_or(&[]);
    let pr_bits: Vec<String> = prs
        .iter()
        .map(|p| {
            format!(
                "#{}:{}:{}",
                p.get("number").and_then(|x| x.as_i64()).unwrap_or(0),
                p.get("state").and_then(|x| x.as_str()).unwrap_or("?"),
                if p.get("is_draft").and_then(|x| x.as_bool()).unwrap_or(false) { "draft" } else { "ready" }
            )
        })
        .collect();
    out.push(format!(
        "PRS {} {}",
        g(snap, &["prs", "count"]).and_then(|x| x.as_i64()).unwrap_or(0),
        pr_bits.join(",")
    ));
    out.push(format!(
        "TO bytes={} lines={} present={}",
        g(snap, &["to", "bytes"]).and_then(|x| x.as_i64()).unwrap_or(0),
        g(snap, &["to", "lines"]).and_then(|x| x.as_i64()).unwrap_or(0),
        g(snap, &["to", "present"]).and_then(|x| x.as_bool()).unwrap_or(false)
    ));
    let devs = g(snap, &["devices", "devices"]).and_then(|x| x.as_arr()).unwrap_or(&[]);
    let dev_bits: Vec<String> = devs
        .iter()
        .map(|d| {
            format!(
                "{}={}",
                d.get("name").and_then(|x| x.as_str()).unwrap_or("?"),
                if d.get("online").and_then(|x| x.as_bool()).unwrap_or(false) { "on" } else { "off" }
            )
        })
        .collect();
    out.push(format!("DEV {}", dev_bits.join(" ")));
    out.push(format!(
        "ROUTER queued={} heartbeat={} status={} running={}",
        g(snap, &["router", "queued"]).and_then(|x| x.as_i64()).map(|n| n.to_string()).unwrap_or_else(|| "unknown".into()),
        g(snap, &["router", "heartbeat", "age_bucket"]).and_then(|x| x.as_str()).unwrap_or("missing"),
        g(snap, &["router", "status_file", "age_bucket"]).and_then(|x| x.as_str()).unwrap_or("missing"),
        g(snap, &["router", "router_running"]).and_then(|x| x.as_bool()).unwrap_or(false)
    ));
    out.push(format!(
        "CRON count={} enabled={}",
        g(snap, &["cron", "count"]).and_then(|x| x.as_i64()).unwrap_or(0),
        g(snap, &["cron", "enabled_count"]).and_then(|x| x.as_i64()).unwrap_or(0)
    ));
    let flags = g(snap, &["job_board", "flags"]).and_then(|x| x.as_arr()).unwrap_or(&[]);
    let flag_bits: Vec<String> = flags
        .iter()
        .take(12)
        .map(|f| {
            format!(
                "{}:{}",
                f.get("row_id").and_then(|x| x.as_str()).unwrap_or("?"),
                f.get("flag").and_then(|x| x.as_str()).unwrap_or("?")
            )
        })
        .collect();
    out.push(format!(
        "JOBS rows={} flags={} [{}]",
        g(snap, &["job_board", "rows_count"]).and_then(|x| x.as_i64()).unwrap_or(0),
        g(snap, &["job_board", "flags_count"]).and_then(|x| x.as_i64()).unwrap_or(0),
        flag_bits.join(",")
    ));
    out.push(format!(
        "GOALS bytes={} items={}",
        g(snap, &["goals", "bytes"]).and_then(|x| x.as_i64()).unwrap_or(0),
        g(snap, &["goals", "items_count"]).and_then(|x| x.as_i64()).unwrap_or(0)
    ));
    out.push(format!(
        "MGR entries={}",
        g(snap, &["orchestrator_results", "count"]).and_then(|x| x.as_i64()).unwrap_or(0)
    ));
    out.push(format!(
        "FLEET updated=\"{}\" bucket={}",
        g(snap, &["fleet_refresh", "updated_text"]).and_then(|x| x.as_str()).unwrap_or(""),
        g(snap, &["fleet_refresh", "updated_age_bucket"]).and_then(|x| x.as_str()).unwrap_or("missing")
    ));
    out.push(format!(
        "RESULTS count={} latest={}",
        g(snap, &["latest_results", "count_total"]).and_then(|x| x.as_i64()).unwrap_or(0),
        g(snap, &["latest_results", "newest_job"]).and_then(|x| x.as_str()).unwrap_or("")
    ));
    let wake = g(snap, &["wake_note"]).unwrap_or(snap);
    let sections = [
        wake.get("has_priorities").and_then(|x| x.as_bool()).unwrap_or(false),
        wake.get("has_tasks").and_then(|x| x.as_bool()).unwrap_or(false),
        wake.get("has_background_qol").and_then(|x| x.as_bool()).unwrap_or(false),
        wake.get("has_last_session_notes").and_then(|x| x.as_bool()).unwrap_or(false),
    ]
    .iter()
    .filter(|b| **b)
    .count();
    out.push(format!(
        "WAKE present={} sections={}",
        g(snap, &["wake_note", "present"]).and_then(|x| x.as_bool()).unwrap_or(false),
        sections
    ));
    out.push(format!(
        "LIMITS claude_5h={} opencode={}",
        g(snap, &["limits", "claude", "five_hour_used"]).and_then(|x| x.as_str()).unwrap_or("unknown"),
        g(snap, &["limits", "opencode", "present"]).and_then(|x| x.as_bool()).unwrap_or(false)
    ));
    if let Some(c) = snap.get("cache") {
        out.push(format!(
            "CACHE source={} hit={} fresh={} age_secs={} max_age_secs={} cached_at=\"{}\" reason={}",
            c.get("source").and_then(|x| x.as_str()).unwrap_or("?"),
            c.get("hit").and_then(|x| x.as_bool()).unwrap_or(false),
            c.get("fresh").and_then(|x| x.as_bool()).unwrap_or(false),
            c.get("age_secs").and_then(|x| x.as_i64()).unwrap_or(-1),
            c.get("max_age_secs").and_then(|x| x.as_i64()).unwrap_or(-1),
            c.get("cached_at_pt").and_then(|x| x.as_str()).unwrap_or(""),
            c.get("reason").and_then(|x| x.as_str()).unwrap_or("")
        ));
    }
    out.push(format!("HASH {}", g(snap, &["stable_hash"]).and_then(|x| x.as_str()).unwrap_or("")));
    out
}
