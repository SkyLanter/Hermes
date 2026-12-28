//! Shared fleet status cache.
//!
//! Bot, device RAM and schedule reads all repeat the same snapshot collection.
//! This module keeps one cached snapshot file that repeated callers can read
//! instead of re-running every source read. The cache document carries the PT
//! timestamp of the snapshot and a max age (default 30 minutes).
//!
//! Freshness rule: a cache entry is fresh only while its age is at or above 0
//! and strictly under `max_age_secs`. At 30 minutes or older (or with a clock
//! skew timestamp from the future) it is stale, a live collect runs, and the
//! cache is rewritten. A stale snapshot is never served as fresh; `fresh` and
//! `source` in the output are always computed from the cache timestamp and the
//! caller's current time.

use std::fs;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};

use crate::json::Json;
use crate::timept as tp;

pub const SCHEMA: &str = "hermes-status-cache/1";
pub const DEFAULT_MAX_AGE_SECS: i64 = 30 * 60;

/// Freshness and provenance of one served status snapshot.
#[derive(Debug, Clone, PartialEq)]
pub struct CacheInfo {
    /// "cache" when served from the cached file, "live" after a fresh collect.
    pub source: &'static str,
    /// True only when the cached snapshot was served without a live collect.
    pub hit: bool,
    /// True when the served snapshot is under the max age at the caller's time.
    pub fresh: bool,
    pub cached_at_unix: i64,
    pub cached_at_pt: String,
    pub age_secs: i64,
    pub max_age_secs: i64,
    pub reason: String,
    pub write_error: Option<String>,
}

/// Parsed cache document: the stored snapshot plus its PT timestamp.
#[derive(Debug, Clone)]
pub struct CacheDoc {
    pub schema: String,
    pub cached_at_unix: i64,
    pub cached_at_pt: String,
    pub max_age_secs: i64,
    /// Identity of the config and host that produced this snapshot.
    pub config_id: Option<String>,
    pub snapshot: Json,
}

/// Hash of the effective config and host, so a cache written under one
/// config/profile/host is never served to a caller with different settings.
pub fn config_fingerprint(cfg: &crate::config::Config, host: &str) -> String {
    crate::sha256::sha256_hex(format!("{}\n{:?}", host, cfg).as_bytes())
}

/// A non-positive or missing max age falls back to the 30 minute default.
pub fn effective_max_age(max_age_secs: i64) -> i64 {
    if max_age_secs <= 0 {
        DEFAULT_MAX_AGE_SECS
    } else {
        max_age_secs
    }
}

/// Decide freshness from the cache timestamp, the caller's now, and the max age.
/// Returns (fresh, age_secs, reason). Age 0..max_age is fresh; max_age itself is
/// stale ("older than" never means "shown as fresh"). A future timestamp is stale.
pub fn evaluate(cached_at_unix: i64, now: i64, max_age_secs: i64) -> (bool, i64, String) {
    let max = effective_max_age(max_age_secs);
    let age = now - cached_at_unix;
    if age < 0 {
        return (false, age, "future_timestamp".to_string());
    }
    if age >= max {
        return (false, age, format!("stale_age_secs={}", age));
    }
    (true, age, "hit_under_max_age".to_string())
}

fn num(n: i64) -> Json {
    Json::Num(n as f64)
}

/// Build the on-disk cache document wrapping a snapshot with its PT timestamp.
pub fn wrap_doc(snapshot: &Json, now: i64, max_age_secs: i64) -> Json {
    wrap_doc_with_id(snapshot, now, max_age_secs, None)
}

/// Same as `wrap_doc`, also recording the config/host identity that produced it.
pub fn wrap_doc_with_id(
    snapshot: &Json,
    now: i64,
    max_age_secs: i64,
    config_id: Option<&str>,
) -> Json {
    let mut doc = Json::obj();
    doc.insert("schema", Json::str(SCHEMA));
    doc.insert("cached_at_unix", num(now));
    doc.insert("cached_at_pt", Json::str(&tp::pt_datetime(now)));
    doc.insert("max_age_secs", num(effective_max_age(max_age_secs)));
    if let Some(id) = config_id {
        doc.insert("config_id", Json::str(id));
    }
    doc.insert("snapshot", snapshot.clone());
    doc
}

/// Parse a cache document. Missing/invalid required fields are errors so the
/// caller refreshes live instead of trusting a malformed cache.
pub fn parse_doc(text: &str) -> Result<CacheDoc, String> {
    let v = Json::parse(text).map_err(|e| format!("cache_corrupt: {}", e))?;
    let schema = v
        .get("schema")
        .and_then(|x| x.as_str())
        .ok_or_else(|| "cache_corrupt: missing schema".to_string())?;
    if schema != SCHEMA {
        return Err(format!("cache_schema_mismatch: {}", schema));
    }
    let cached_at_unix = v
        .get("cached_at_unix")
        .and_then(|x| x.as_i64())
        .ok_or_else(|| "cache_corrupt: missing cached_at_unix".to_string())?;
    let cached_at_pt = v
        .get("cached_at_pt")
        .and_then(|x| x.as_str())
        .ok_or_else(|| "cache_corrupt: missing cached_at_pt".to_string())?;
    let expect_pt = tp::pt_datetime(cached_at_unix);
    if cached_at_pt != expect_pt {
        return Err("cache_pt_mismatch".to_string());
    }
    // Stored writer max age is informational only; the reader's own
    // max_age_secs (default 30 minutes) decides freshness. Reject a present
    // value that is not a positive integer so a malformed doc refreshes live.
    let max_age_secs = match v.get("max_age_secs") {
        None => DEFAULT_MAX_AGE_SECS,
        Some(x) => match x.as_i64() {
            Some(n) if n > 0 => n,
            _ => return Err("cache_corrupt: bad max_age_secs".to_string()),
        },
    };
    let config_id = match v.get("config_id") {
        None => None,
        Some(x) => match x.as_str() {
            Some(s) if !s.is_empty() => Some(s.to_string()),
            _ => return Err("cache_corrupt: bad config_id".to_string()),
        },
    };
    let snapshot = v
        .get("snapshot")
        .filter(|s| s.as_obj().is_some())
        .cloned()
        .ok_or_else(|| "cache_corrupt: missing snapshot".to_string())?;
    let snap_schema = snapshot
        .get("schema")
        .and_then(|x| x.as_str())
        .unwrap_or("");
    if snap_schema != crate::collect::SCHEMA {
        return Err(format!("cache_snapshot_schema_mismatch: {}", snap_schema));
    }
    Ok(CacheDoc {
        schema: schema.to_string(),
        cached_at_unix,
        cached_at_pt: cached_at_pt.to_string(),
        max_age_secs,
        config_id,
        snapshot,
    })
}

/// Read and parse the cache file. A missing file is "cache_missing".
pub fn read_cache(path: &Path) -> Result<CacheDoc, String> {
    match fs::read_to_string(path) {
        Ok(text) => parse_doc(&text),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Err("cache_missing".to_string()),
        Err(e) => Err(format!("cache_unreadable: {}", e)),
    }
}

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);

fn tmp_path(path: &str) -> String {
    let seq = TMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{}.tmp-{}-{}-{}", path, std::process::id(), seq, nanos)
}

/// Write text atomically (tmp file then rename, with a Windows replace fallback).
/// The tmp name includes pid, a counter and nanos so concurrent writers in one
/// process never collide on the same tmp file.
pub fn write_atomic(path: &str, data: &str) -> Result<(), String> {
    let p = Path::new(path);
    if let Some(parent) = p.parent() {
        if !parent.as_os_str().is_empty() {
            let _ = fs::create_dir_all(parent);
        }
    }
    let tmp = tmp_path(path);
    fs::write(&tmp, data.as_bytes()).map_err(|e| format!("write tmp {}: {}", tmp, e))?;
    // Retry the plain rename a couple of times (a reader or scanner can hold
    // the target for a moment on Windows) before the remove-and-rename fallback.
    let mut last_err = None;
    for attempt in 0..3 {
        match fs::rename(&tmp, path) {
            Ok(_) => return Ok(()),
            Err(e) => {
                last_err = Some(e);
                if attempt < 2 {
                    std::thread::sleep(std::time::Duration::from_millis(20));
                }
            }
        }
    }
    let _ = fs::remove_file(path);
    fs::rename(&tmp, path).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        format!(
            "rename {} -> {}: {} (first error: {})",
            tmp,
            path,
            e,
            last_err.map(|x| x.to_string()).unwrap_or_default()
        )
    })
}

/// Write the snapshot to the shared cache file with its PT timestamp.
pub fn write_cache(
    path: &Path,
    snapshot: &Json,
    now: i64,
    max_age_secs: i64,
) -> Result<(), String> {
    write_cache_with_id(path, snapshot, now, max_age_secs, None)
}

/// Same as `write_cache`, also recording the config/host identity.
pub fn write_cache_with_id(
    path: &Path,
    snapshot: &Json,
    now: i64,
    max_age_secs: i64,
    config_id: Option<&str>,
) -> Result<(), String> {
    let doc = wrap_doc_with_id(snapshot, now, max_age_secs, config_id);
    let text = format!("{}\n", doc.to_pretty());
    write_atomic(&path.to_string_lossy(), &text)
}

/// Attach the cache freshness block to a snapshot. Output always shows where it
/// came from and its PT timestamp, so a stale snapshot cannot look fresh.
pub fn annotate(mut snapshot: Json, info: &CacheInfo) -> Json {
    let mut c = Json::obj();
    c.insert("source", Json::str(info.source));
    c.insert("hit", Json::Bool(info.hit));
    c.insert("fresh", Json::Bool(info.fresh));
    c.insert("cached_at_unix", num(info.cached_at_unix));
    c.insert("cached_at_pt", Json::str(&info.cached_at_pt));
    c.insert("age_secs", num(info.age_secs));
    c.insert("max_age_secs", num(info.max_age_secs));
    c.insert("reason", Json::str(&info.reason));
    if let Some(e) = &info.write_error {
        c.insert("write_error", Json::str(e));
    }
    snapshot.insert("cache", c);
    snapshot.insert("status_fresh", Json::Bool(info.fresh));
    snapshot.insert("status_as_of_pt", Json::str(&info.cached_at_pt));
    snapshot
}

/// Main entry point: serve the cached snapshot when it is fresh (under
/// `max_age_secs`), otherwise run `collect_live`, rewrite the cache, and return
/// the live snapshot. `collect_live` is only called on a miss or stale cache.
pub fn load_or_collect<F: FnOnce(i64) -> Json>(
    cache_path: Option<&Path>,
    now: i64,
    max_age_secs: i64,
    collect_live: F,
) -> (Json, CacheInfo) {
    load_or_collect_for(cache_path, now, max_age_secs, None, collect_live)
}

/// Like `load_or_collect`, and when `config_id` is given the cached document
/// must carry the same identity; a missing or different identity is a miss so
/// another config/profile/host never serves its snapshot to this caller.
pub fn load_or_collect_for<F: FnOnce(i64) -> Json>(
    cache_path: Option<&Path>,
    now: i64,
    max_age_secs: i64,
    config_id: Option<&str>,
    collect_live: F,
) -> (Json, CacheInfo) {
    let max = effective_max_age(max_age_secs);
    let mut prior_reason = String::from("no_cache_path");

    if let Some(path) = cache_path {
        match read_cache(path) {
            Ok(doc) => {
                let id_ok = match config_id {
                    None => true,
                    Some(want) => doc.config_id.as_deref() == Some(want),
                };
                let (fresh, age, reason) = evaluate(doc.cached_at_unix, now, max);
                if !id_ok {
                    prior_reason = if doc.config_id.is_none() {
                        "config_identity_missing".to_string()
                    } else {
                        "config_mismatch".to_string()
                    };
                } else if fresh {
                    let info = CacheInfo {
                        source: "cache",
                        hit: true,
                        fresh: true,
                        cached_at_unix: doc.cached_at_unix,
                        cached_at_pt: doc.cached_at_pt.clone(),
                        age_secs: age,
                        max_age_secs: max,
                        reason,
                        write_error: None,
                    };
                    let snap = annotate(doc.snapshot, &info);
                    return (snap, info);
                } else {
                    prior_reason = reason;
                }
            }
            Err(e) => prior_reason = e,
        }
    }

    let collected = collect_live(now);
    let mut write_error = None;
    if let Some(path) = cache_path {
        if let Err(e) = write_cache_with_id(path, &collected, now, max, config_id) {
            write_error = Some(e);
        }
    }
    let info = CacheInfo {
        source: "live",
        hit: false,
        fresh: true,
        cached_at_unix: now,
        cached_at_pt: tp::pt_datetime(now),
        age_secs: 0,
        max_age_secs: max,
        reason: if cache_path.is_some() {
            format!("refreshed_{}", prior_reason)
        } else {
            prior_reason
        },
        write_error,
    };
    let snap = annotate(collected, &info);
    (snap, info)
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::Config;

    #[test]
    fn config_fingerprint_stable_for_identical_config_and_host() {
        let a = Config::defaults();
        let b = Config::defaults();
        let fp = config_fingerprint(&a, "NUC2");
        assert_eq!(fp, config_fingerprint(&b, "NUC2"));
        assert_eq!(fp.len(), 64);
        assert!(fp.chars().all(|c| c.is_ascii_hexdigit()));
    }

    #[test]
    fn config_fingerprint_changes_with_host_or_config() {
        let base = Config::defaults();
        let fp = config_fingerprint(&base, "NUC2");
        assert_ne!(fp, config_fingerprint(&base, "NUC3"));
        let mut other = base.clone();
        other.router_fresh_secs += 1;
        assert_ne!(fp, config_fingerprint(&other, "NUC2"));
        let mut other = base.clone();
        other.vault = "C:/Users/skyla/Documents/OtherVault".to_string();
        assert_ne!(fp, config_fingerprint(&other, "NUC2"));
        let mut other = base.clone();
        other.allow_network = !base.allow_network;
        assert_ne!(fp, config_fingerprint(&other, "NUC2"));
    }
}
