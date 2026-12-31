//! wise-spend: token-wise spending rules for a Hermes agent turn.
//!
//! Four rules, each one testable and each one cheap in tokens:
//!
//! 1. Trivia gets zero lookups (answer straight from model memory). Any other
//!    plain question gets at most ONE fast lookup round.
//! 2. Independent reads inside one lookup round are batched into one call
//!    (one wave). Reads that depend on another read wait for a later wave and
//!    are not run during a one-lookup turn.
//! 3. Status reads are cached. A fresh entry (default TTL 600 s) answers with
//!    zero lookups and carries the Pacific time stamp of when the value was
//!    actually read.
//! 4. Heavy checks (full test suite, deep diagnosis, long log dive) run only
//!    for a failure question AND a real failure signal (non-zero exit code,
//!    error line, missing path, failing test). A clean result never escalates.
//!
//! Staged prebuild: nothing here is installed, wired into a live Hermes or
//! changes any machine config.

pub mod batch;
pub mod cache;
pub mod estimate;

pub use batch::{plan_batches, BatchError, ReadRequest};
pub use cache::{CacheOutcome, StatusCache, StatusEntry, DEFAULT_TTL_SECS};
pub use estimate::{estimate, Estimate, Scenario, Turn, TurnResult};

/// What kind of question this is. The tier decides how much spending is allowed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Tier {
    /// Stable knowledge, no live state: zero lookups.
    Trivia,
    /// Anything that may need a fact from disk: one fast lookup round.
    Lookup,
    /// Question about current state (is it running, is it done): cached read.
    Status,
    /// Question about a failure: one lookup to confirm, heavy work only with a real failure signal.
    Heavy,
}

impl Tier {
    pub fn as_str(&self) -> &'static str {
        match self {
            Tier::Trivia => "trivia",
            Tier::Lookup => "lookup",
            Tier::Status => "status",
            Tier::Heavy => "heavy",
        }
    }
}

/// A result of classify(): the tier, the lookup rounds it allows, and why.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Classification {
    pub tier: Tier,
    pub max_lookups: u8,
    pub why: String,
}

/// A real signal from a check that already ran. Only `is_real_failure` escalates.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Signal {
    ExitCode(i32),
    ErrorLine(String),
    MissingPath,
    TestFailed { failed: u32 },
    Clean,
}

impl Signal {
    /// True only for a real failure. Zero exit, a clean run or zero failing
    /// tests are never failures.
    pub fn is_real_failure(&self) -> bool {
        match self {
            Signal::ExitCode(code) => *code != 0,
            Signal::ErrorLine(_) => true,
            Signal::MissingPath => true,
            Signal::TestFailed { failed } => *failed > 0,
            Signal::Clean => false,
        }
    }

    /// Parse the short form used in scenario files:
    /// exit:<n>, error_line, error:<text>, missing_path, test_failed:<n>, clean, ok.
    pub fn parse(s: &str) -> Option<Signal> {
        let t = s.trim();
        if let Some(rest) = t.strip_prefix("exit:") {
            return rest.trim().parse::<i32>().ok().map(Signal::ExitCode);
        }
        if let Some(rest) = t.strip_prefix("test_failed:") {
            return rest
                .trim()
                .parse::<u32>()
                .ok()
                .map(|failed| Signal::TestFailed { failed });
        }
        if t == "missing_path" {
            return Some(Signal::MissingPath);
        }
        if t == "clean" || t == "ok" {
            return Some(Signal::Clean);
        }
        if t == "error_line" {
            return Some(Signal::ErrorLine("error_line".to_string()));
        }
        if let Some(rest) = t.strip_prefix("error:") {
            return Some(Signal::ErrorLine(rest.to_string()));
        }
        None
    }
}

/// Heavy work is allowed only for a failure question that also has a real
/// failure signal. Everything else stays at one fast lookup or zero.
pub fn allow_heavy(tier: Tier, signals: &[Signal]) -> bool {
    tier == Tier::Heavy && signals.iter().any(Signal::is_real_failure)
}

fn normalize(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut last_space = true;
    for ch in text.chars() {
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

fn has_words(norm: &str, cue: &str) -> bool {
    norm.split(' ').any(|w| w == cue)
}

fn has_phrase(norm: &str, phrase: &str) -> bool {
    format!(" {} ", norm).contains(&format!(" {} ", phrase))
}

// Order matters: failure cues first, then status, then trivia, then the
// default one-lookup tier.
const HEAVY_WORDS: &[&str] = &[
    "failed", "fail", "failure", "error", "crash", "crashed", "broken", "debug", "diagnose",
    "exception", "traceback", "regression", "panic",
];
const HEAVY_PHRASES: &[&str] = &[
    "why did", "why does", "why is it", "why is the", "not working", "went wrong",
    "stopped working", "run all tests", "full test", "full suite", "root cause",
];
const STATUS_WORDS: &[&str] = &["status", "heartbeat", "health"];
const STATUS_PHRASES: &[&str] = &[
    "is it running", "is it up", "still up", "is it done", "did it finish", "did the job",
    "is the job", "is it present", "how many open", "how many prs", "pr state", "is the server",
    "is the task", "current state", "what is the state", "is the pr", "still running",
    "is it alive", "did it complete", "is it complete", "is the repo",
];
const TRIVIA_PHRASES: &[&str] = &[
    "what is", "what are", "what was", "what does", "who is", "who was", "who invented",
    "define", "definition of", "meaning of", "difference between", "how many days",
    "how many hours", "explain", "when was", "capital of", "translate", "spell", "how do you say",
];

/// Classify a question into a spending tier.
pub fn classify(question: &str) -> Classification {
    let norm = normalize(question);
    if norm.is_empty() {
        return Classification {
            tier: Tier::Trivia,
            max_lookups: 0,
            why: "empty question: nothing to spend".to_string(),
        };
    }
    if let Some(cue) = HEAVY_WORDS
        .iter()
        .find(|c| has_words(&norm, c))
        .or_else(|| HEAVY_PHRASES.iter().find(|c| has_phrase(&norm, c)))
    {
        return Classification {
            tier: Tier::Heavy,
            max_lookups: 1,
            why: format!("failure cue '{}': one fast lookup, heavy only with a real failure signal", cue),
        };
    }
    if let Some(cue) = STATUS_WORDS
        .iter()
        .find(|c| has_words(&norm, c))
        .or_else(|| STATUS_PHRASES.iter().find(|c| has_phrase(&norm, c)))
    {
        return Classification {
            tier: Tier::Status,
            max_lookups: 1,
            why: format!("state cue '{}': cached status read with a PT timestamp", cue),
        };
    }
    if let Some(cue) = TRIVIA_PHRASES.iter().find(|c| has_phrase(&norm, c)) {
        return Classification {
            tier: Tier::Trivia,
            max_lookups: 0,
            why: format!("knowledge cue '{}': answer from memory, zero lookups", cue),
        };
    }
    Classification {
        tier: Tier::Lookup,
        max_lookups: 1,
        why: "default: one fast lookup round at most".to_string(),
    }
}

/// The spending plan for one turn: what to run now, what to skip, what to cache.
#[derive(Debug, Clone, PartialEq)]
pub struct Decision {
    pub question: String,
    pub tier: String,
    /// Lookup rounds allowed for this turn (0 for trivia or a fresh cache hit).
    pub max_lookups: u8,
    /// Read ids to run now, batched into one call.
    pub lookups: Vec<String>,
    /// Lookup round trips the planned reads need (0 or 1).
    pub waves: usize,
    /// Read ids not run this turn (later-wave, or none needed).
    pub deferred: Vec<String>,
    pub heavy_allowed: bool,
    /// "hit", "miss", "stale" or "not-used".
    pub cache: String,
    /// PT timestamp of the value, or the PT time the read will be stamped with.
    pub checked_at_pt: Option<String>,
    pub cached_value: Option<String>,
    /// True when the read result should be written to the cache with `now`.
    pub store_after_read: bool,
    pub why: String,
}

impl Decision {
    /// Compact JSON-ready form.
    pub fn to_json(&self) -> wake_collector::json::Json {
        use wake_collector::json::Json;
        let mut j = Json::obj();
        j.insert("question", Json::str(&self.question));
        j.insert("tier", Json::str(&self.tier));
        j.insert("max_lookups", Json::Num(self.max_lookups as f64));
        j.insert(
            "lookups",
            Json::Arr(self.lookups.iter().map(|s| Json::str(s)).collect()),
        );
        j.insert("waves", Json::Num(self.waves as f64));
        j.insert(
            "deferred",
            Json::Arr(self.deferred.iter().map(|s| Json::str(s)).collect()),
        );
        j.insert("heavy_allowed", Json::Bool(self.heavy_allowed));
        j.insert("cache", Json::str(&self.cache));
        j.insert(
            "checked_at_pt",
            match &self.checked_at_pt {
                Some(t) => Json::str(t),
                None => Json::Null,
            },
        );
        j.insert(
            "cached_value",
            match &self.cached_value {
                Some(v) => Json::str(v),
                None => Json::Null,
            },
        );
        j.insert("store_after_read", Json::Bool(self.store_after_read));
        j.insert("why", Json::str(&self.why));
        j
    }
}

/// Target key for a status question: the sorted unique read ids it names.
pub fn target_of(reads: &[ReadRequest]) -> String {
    let mut ids: Vec<&str> = reads
        .iter()
        .map(|r| r.id.trim())
        .filter(|s| !s.is_empty())
        .collect();
    ids.sort_unstable();
    ids.dedup();
    ids.join(",")
}

/// Plan one turn.
///
/// `reads` are the reads this turn might want; `signals` are results of checks
/// that already ran; `now` is the current time in unix seconds (PT is derived
/// from it). A `CacheOutcome::Miss` or `Stale` on a status question plans one
/// read and asks the caller to store the value afterwards (`store_after_read`).
pub fn plan_turn(
    question: &str,
    now: i64,
    reads: &[ReadRequest],
    cache: &mut StatusCache,
    signals: &[Signal],
    ttl_secs: i64,
) -> Result<Decision, BatchError> {
    let cls = classify(question);
    let waves_all = plan_batches(reads)?;
    let wave0: Vec<String> = waves_all.first().cloned().unwrap_or_default();
    let later: Vec<String> = waves_all.iter().skip(1).flatten().cloned().collect();
    let all_ids: Vec<String> = reads.iter().map(|r| r.id.clone()).collect();

    let mut d = Decision {
        question: question.to_string(),
        tier: cls.tier.as_str().to_string(),
        max_lookups: cls.max_lookups,
        lookups: Vec::new(),
        waves: 0,
        deferred: Vec::new(),
        heavy_allowed: false,
        cache: "not-used".to_string(),
        checked_at_pt: None,
        cached_value: None,
        store_after_read: false,
        why: cls.why.clone(),
    };

    match cls.tier {
        Tier::Trivia => {
            // Zero lookups: everything the turn might have wanted is deferred.
            d.max_lookups = 0;
            d.deferred = all_ids;
        }
        Tier::Lookup => {
            if !wave0.is_empty() {
                d.lookups = wave0;
                d.waves = 1;
            }
            d.deferred = later;
        }
        Tier::Status => {
            let key = cache::normalize_key_for(question, &target_of(reads));
            match cache.check(&key, now) {
                CacheOutcome::Hit {
                    value,
                    checked_at_pt,
                    age_secs,
                } => {
                    d.max_lookups = 0;
                    d.cache = "hit".to_string();
                    d.checked_at_pt = Some(checked_at_pt.clone());
                    d.cached_value = Some(value);
                    d.deferred = all_ids;
                    d.why = format!(
                        "cached status from {} ({} s old, ttl {} s): zero lookups",
                        checked_at_pt, age_secs, ttl_secs
                    );
                }
                miss => {
                    d.cache = if matches!(miss, CacheOutcome::Stale { .. }) {
                        "stale".to_string()
                    } else {
                        "miss".to_string()
                    };
                    if !wave0.is_empty() {
                        d.lookups = wave0;
                    } else {
                        // No explicit read given: the status read itself is the one lookup.
                        d.lookups = vec!["status".to_string()];
                    }
                    d.waves = 1;
                    d.deferred = later;
                    d.store_after_read = true;
                    let stamp = wake_collector::timept::pt_datetime(now);
                    d.checked_at_pt = Some(stamp.clone());
                    d.why = format!("{}: cache {}, one read, stamped {}", cls.why, d.cache, stamp);
                }
            }
        }
        Tier::Heavy => {
            let allowed = allow_heavy(cls.tier, signals);
            d.heavy_allowed = allowed;
            if !wave0.is_empty() {
                d.lookups = wave0;
                d.waves = 1;
            }
            d.deferred = later;
            if allowed {
                d.why = format!("{}: real failure signal present, heavy check allowed", cls.why);
            } else {
                d.max_lookups = 1;
                d.why = format!(
                    "{}: no real failure signal, heavy check refused, one fast lookup only",
                    cls.why
                );
            }
        }
    }
    Ok(d)
}

/// Store a status value that was just read, stamped with the PT time of the read.
pub fn remember_status(
    cache: &mut StatusCache,
    question: &str,
    target: &str,
    value: &str,
    now: i64,
    ttl_secs: i64,
) {
    let key = cache::normalize_key_for(question, target);
    cache.store(&key, question, value, now, ttl_secs);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn trivia_gets_zero_lookups() {
        for q in [
            "what is a semicolon",
            "define idempotent",
            "difference between TCP and UDP",
            "who is Ada Lovelace",
            "explain a hash map",
        ] {
            let c = classify(q);
            assert_eq!(c.tier, Tier::Trivia, "{}", q);
            assert_eq!(c.max_lookups, 0, "{}", q);
        }
    }

    #[test]
    fn status_beats_trivia() {
        let c = classify("what is the status of the job");
        assert_eq!(c.tier, Tier::Status);
        assert_eq!(c.max_lookups, 1);
    }

    #[test]
    fn failure_question_is_heavy_with_one_lookup() {
        for q in [
            "why did the build fail",
            "the test suite is broken, diagnose it",
            "show the traceback from last run",
        ] {
            let c = classify(q);
            assert_eq!(c.tier, Tier::Heavy, "{}", q);
            assert_eq!(c.max_lookups, 1, "{}", q);
        }
    }

    #[test]
    fn plain_question_is_lookup_with_one_max() {
        let c = classify("list the files in the shared folder");
        assert_eq!(c.tier, Tier::Lookup);
        assert_eq!(c.max_lookups, 1);
        assert_eq!(c.why, "default: one fast lookup round at most");
    }

    #[test]
    fn only_real_failure_signals_allow_heavy() {
        assert!(!allow_heavy(Tier::Heavy, &[]));
        assert!(!allow_heavy(Tier::Heavy, &[Signal::Clean]));
        assert!(!allow_heavy(Tier::Heavy, &[Signal::ExitCode(0)]));
        assert!(!allow_heavy(Tier::Heavy, &[Signal::TestFailed { failed: 0 }]));
        assert!(allow_heavy(Tier::Heavy, &[Signal::ExitCode(1)]));
        assert!(allow_heavy(Tier::Heavy, &[Signal::ErrorLine("error: boom".into())]));
        assert!(allow_heavy(Tier::Heavy, &[Signal::MissingPath]));
        assert!(allow_heavy(Tier::Heavy, &[Signal::TestFailed { failed: 2 }]));
        // A real failure on a non-failure question never turns it heavy.
        assert!(!allow_heavy(Tier::Lookup, &[Signal::ExitCode(2)]));
        assert!(!allow_heavy(Tier::Trivia, &[Signal::MissingPath]));
    }

    #[test]
    fn signal_parse_forms() {
        assert_eq!(Signal::parse("exit:0"), Some(Signal::ExitCode(0)));
        assert_eq!(Signal::parse("exit:3"), Some(Signal::ExitCode(3)));
        assert_eq!(Signal::parse("missing_path"), Some(Signal::MissingPath));
        assert_eq!(Signal::parse("test_failed:0"), Some(Signal::TestFailed { failed: 0 }));
        assert_eq!(Signal::parse("test_failed:4"), Some(Signal::TestFailed { failed: 4 }));
        assert_eq!(Signal::parse("clean"), Some(Signal::Clean));
        assert_eq!(Signal::parse("ok"), Some(Signal::Clean));
        assert!(matches!(Signal::parse("error:kaboom"), Some(Signal::ErrorLine(_))));
        assert_eq!(Signal::parse("nonsense"), None);
    }

    #[test]
    fn empty_question_spends_nothing() {
        let c = classify("   ??  ");
        assert_eq!(c.tier, Tier::Trivia);
        assert_eq!(c.max_lookups, 0);
    }
}
