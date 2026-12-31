//! Status cache: repeated status reads are answered from cache with the
//! Pacific time stamp of when the value was actually read.

use wake_collector::json::Json;
use wake_collector::timept::pt_datetime;

/// Status values older than this are re-read (10 minutes).
pub const DEFAULT_TTL_SECS: i64 = 600;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StatusEntry {
    pub key: String,
    pub question: String,
    pub value: String,
    /// Unix seconds of the read.
    pub checked_at: i64,
    /// Pacific time of the read, e.g. "2026-12-26 02:40:12 PT".
    pub checked_at_pt: String,
    pub ttl_secs: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CacheOutcome {
    Hit {
        value: String,
        checked_at_pt: String,
        age_secs: i64,
    },
    Stale {
        checked_at_pt: String,
        age_secs: i64,
    },
    Miss,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct StatusCache {
    pub entries: Vec<StatusEntry>,
}

/// Cache key for a question about a specific target: the question key plus the
/// normalized target id, so the same question about another target never hits.
pub fn normalize_key_for(question: &str, target: &str) -> String {
    let q = normalize_key(question);
    let t = normalize_key(target);
    if t.is_empty() {
        q
    } else if q.is_empty() {
        format!("@{}", t)
    } else {
        format!("{} @{}", q, t)
    }
}

/// Cache key for a question: lowercase words joined by single spaces.
pub fn normalize_key(question: &str) -> String {
    let mut out = String::new();
    let mut last_space = true;
    for ch in question.chars() {
        if ch.is_alphanumeric() {
            for low in ch.to_lowercase() {
                out.push(low);
            }
            last_space = false;
        } else if !last_space {
            out.push(' ');
            last_space = true;
        }
    }
    out.trim().to_string()
}

impl StatusCache {
    pub fn new() -> StatusCache {
        StatusCache { entries: Vec::new() }
    }

    /// A negative age means the clock went backwards relative to the entry;
    /// the value is not trusted then and counts as stale.
    pub fn check(&self, key: &str, now: i64) -> CacheOutcome {
        let entry = match self.entries.iter().find(|e| e.key == key) {
            Some(e) => e,
            None => return CacheOutcome::Miss,
        };
        let age = now - entry.checked_at;
        if age < 0 || age > entry.ttl_secs {
            CacheOutcome::Stale {
                checked_at_pt: entry.checked_at_pt.clone(),
                age_secs: age,
            }
        } else {
            CacheOutcome::Hit {
                value: entry.value.clone(),
                checked_at_pt: entry.checked_at_pt.clone(),
                age_secs: age,
            }
        }
    }

    /// Write a freshly read value. Replaces an older entry for the same key.
    pub fn store(&mut self, key: &str, question: &str, value: &str, now: i64, ttl_secs: i64) {
        let entry = StatusEntry {
            key: key.to_string(),
            question: question.to_string(),
            value: value.to_string(),
            checked_at: now,
            checked_at_pt: pt_datetime(now),
            ttl_secs: ttl_secs.max(0),
        };
        match self.entries.iter_mut().find(|e| e.key == key) {
            Some(slot) => *slot = entry,
            None => self.entries.push(entry),
        }
    }

    pub fn to_json(&self) -> Json {
        let mut root = Json::obj();
        root.insert("version", Json::Num(1.0));
        let entries: Vec<Json> = self
            .entries
            .iter()
            .map(|e| {
                let mut j = Json::obj();
                j.insert("key", Json::str(&e.key));
                j.insert("question", Json::str(&e.question));
                j.insert("value", Json::str(&e.value));
                j.insert("checked_at", Json::Num(e.checked_at as f64));
                j.insert("checked_at_pt", Json::str(&e.checked_at_pt));
                j.insert("ttl_secs", Json::Num(e.ttl_secs as f64));
                j
            })
            .collect();
        root.insert("entries", Json::Arr(entries));
        root
    }

    pub fn from_json(root: &Json) -> Result<StatusCache, String> {
        let version = root.get("version").and_then(Json::as_i64).unwrap_or(1);
        if version != 1 {
            return Err(format!("unsupported cache version {}", version));
        }
        let mut cache = StatusCache::new();
        let entries = match root.get("entries").and_then(Json::as_arr) {
            Some(a) => a,
            None => return Err("cache has no entries array".to_string()),
        };
        for item in entries {
            let key = item
                .get("key")
                .and_then(Json::as_str)
                .ok_or_else(|| "cache entry without key".to_string())?;
            let question = item.get("question").and_then(Json::as_str).unwrap_or(key);
            let value = item
                .get("value")
                .and_then(Json::as_str)
                .ok_or_else(|| format!("cache entry '{}' without value", key))?;
            let checked_at = item
                .get("checked_at")
                .and_then(Json::as_i64)
                .ok_or_else(|| format!("cache entry '{}' without checked_at", key))?;
            let ttl_secs = item.get("ttl_secs").and_then(Json::as_i64).unwrap_or(DEFAULT_TTL_SECS);
            let checked_at_pt = item
                .get("checked_at_pt")
                .and_then(Json::as_str)
                .map(|s| s.to_string())
                .unwrap_or_else(|| pt_datetime(checked_at));
            cache.entries.push(StatusEntry {
                key: key.to_string(),
                question: question.to_string(),
                value: value.to_string(),
                checked_at,
                checked_at_pt,
                ttl_secs,
            });
        }
        Ok(cache)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use wake_collector::timept::unix_from_utc;

    fn t(h: i64, m: i64) -> i64 {
        unix_from_utc(2026, 12, 26, h, m, 0)
    }

    #[test]
    fn key_normalization() {
        assert_eq!(normalize_key("Is the job DONE?"), "is the job done");
        assert_eq!(normalize_key("  status   of  PR #4 "), "status of pr 4");
    }

    #[test]
    fn key_includes_target() {
        assert_ne!(
            normalize_key_for("is the job done", "job-1"),
            normalize_key_for("is the job done", "job-2")
        );
        assert_eq!(normalize_key_for("is the job done", ""), normalize_key("is the job done"));
        assert_eq!(normalize_key_for("Is the job DONE?", "Job-1"), "is the job done @job 1");
    }

    #[test]
    fn miss_then_hit_with_pt_stamp() {
        let mut c = StatusCache::new();
        assert_eq!(c.check("is it done", t(10, 0)), CacheOutcome::Miss);
        c.store("is it done", "is it done?", "yes, done", t(10, 0), DEFAULT_TTL_SECS);
        match c.check("is it done", t(10, 5)) {
            CacheOutcome::Hit {
                value,
                checked_at_pt,
                age_secs,
            } => {
                assert_eq!(value, "yes, done");
                assert_eq!(age_secs, 300);
                assert!(checked_at_pt.ends_with(" PT"), "{}", checked_at_pt);
                assert_eq!(checked_at_pt, "2026-12-26 02:00:00 PT");
            }
            other => panic!("expected hit, got {:?}", other),
        }
    }

    #[test]
    fn ttl_boundary_is_inclusive_then_stale() {
        let mut c = StatusCache::new();
        c.store("k", "k", "v", t(10, 0), 600);
        assert!(matches!(c.check("k", t(10, 10)), CacheOutcome::Hit { age_secs: 600, .. }));
        match c.check("k", t(10, 10) + 1) {
            CacheOutcome::Stale { age_secs, .. } => assert_eq!(age_secs, 601),
            other => panic!("expected stale, got {:?}", other),
        }
    }

    #[test]
    fn clock_backwards_is_stale_not_hit() {
        let mut c = StatusCache::new();
        c.store("k", "k", "v", t(10, 0), 600);
        assert!(matches!(c.check("k", t(9, 59)), CacheOutcome::Stale { .. }));
    }

    #[test]
    fn store_replaces_same_key() {
        let mut c = StatusCache::new();
        c.store("k", "k", "one", t(10, 0), 600);
        c.store("k", "k", "two", t(10, 1), 600);
        assert_eq!(c.entries.len(), 1);
        match c.check("k", t(10, 2)) {
            CacheOutcome::Hit { value, .. } => assert_eq!(value, "two"),
            other => panic!("expected hit, got {:?}", other),
        }
    }

    #[test]
    fn json_round_trip() {
        let mut c = StatusCache::new();
        c.store("is it done", "Is it done?", "yes", t(10, 0), 300);
        let text = c.to_json().to_compact();
        let back = StatusCache::from_json(&Json::parse(&text).unwrap()).unwrap();
        assert_eq!(back, c);
        assert!(back.entries[0].checked_at_pt.ends_with(" PT"));
    }

    #[test]
    fn bad_cache_json_is_an_error() {
        assert!(StatusCache::from_json(&Json::parse("{\"version\":2,\"entries\":[]}").unwrap()).is_err());
        assert!(StatusCache::from_json(&Json::parse("{\"version\":1}").unwrap()).is_err());
    }
}
