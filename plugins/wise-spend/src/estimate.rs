//! Before/after token estimate for a session of turns.
//!
//! Model (deliberately simple and stated, so the numbers can be argued with):
//! every model call re-sends the whole context, so a call costs the context at
//! that moment. Context starts at `base_context_tokens` (system prompt, rules
//! card, memory) and grows by every tool output that lands in it plus the
//! answer of each turn.
//!
//! Baseline (what an unguarded agent does today): one separate call per read,
//! no batching, no cache, and a heavy check on every failure question even
//! when the signal was clean.
//!
//! Wise (this crate): trivia spends one answer call; a lookup batches its
//! independent reads into one call; a cached status read costs nothing; heavy
//! runs only with a real failure signal.

use crate::batch::{BatchError, ReadRequest};
use crate::{plan_turn, Signal, StatusCache, Tier};

#[derive(Debug, Clone, PartialEq)]
pub struct Turn {
    /// Unix seconds of the turn.
    pub at: i64,
    pub question: String,
    pub reads: Vec<ReadRequest>,
    pub signals: Vec<Signal>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Scenario {
    pub base_context_tokens: u64,
    pub answer_tokens: u64,
    pub heavy_tokens: u64,
    pub ttl_secs: i64,
    pub turns: Vec<Turn>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct TurnResult {
    pub turn: usize,
    pub question: String,
    pub tier: String,
    pub baseline_calls: u32,
    pub baseline_tokens: u64,
    pub wise_calls: u32,
    pub wise_tokens: u64,
    pub saved_tokens: i64,
    pub note: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Estimate {
    pub turns: usize,
    pub baseline_calls: u64,
    pub baseline_tokens: u64,
    pub wise_calls: u64,
    pub wise_tokens: u64,
    pub saved_calls: u64,
    pub saved_tokens: u64,
    pub saved_pct: f64,
    pub per_turn: Vec<TurnResult>,
}

impl Scenario {
    /// Parse the scenario JSON described in README.md.
    pub fn from_json(root: &wake_collector::json::Json) -> Result<Scenario, String> {
        use wake_collector::json::Json;
        use wake_collector::timept::parse_iso_offset;
        let num = |key: &str, default: u64| -> u64 {
            root.get(key).and_then(Json::as_i64).map(|v| v.max(0) as u64).unwrap_or(default)
        };
        let base_context_tokens = num("base_context_tokens", 6000);
        let answer_tokens = num("answer_tokens", 120);
        let heavy_tokens = num("heavy_tokens", 900);
        let ttl_secs = root.get("ttl_secs").and_then(Json::as_i64).unwrap_or(600);
        let turns_json = root
            .get("turns")
            .and_then(Json::as_arr)
            .ok_or_else(|| "scenario has no turns array".to_string())?;
        let mut turns = Vec::new();
        for (i, t) in turns_json.iter().enumerate() {
            let at_text = t
                .get("at")
                .and_then(Json::as_str)
                .ok_or_else(|| format!("turn {} has no at", i))?;
            let at = parse_iso_offset(at_text)
                .ok_or_else(|| format!("turn {} at '{}' is not an ISO time with offset", i, at_text))?;
            let question = t
                .get("question")
                .and_then(Json::as_str)
                .ok_or_else(|| format!("turn {} has no question", i))?
                .to_string();
            let mut reads = Vec::new();
            for r in t.get("reads").and_then(Json::as_arr).unwrap_or(&[]) {
                let id = r
                    .get("id")
                    .and_then(Json::as_str)
                    .ok_or_else(|| format!("turn {} read without id", i))?
                    .to_string();
                let after = r.get("after").and_then(Json::as_str).map(|s| s.to_string());
                let tokens = r.get("tokens").and_then(Json::as_i64).unwrap_or(0).max(0) as u32;
                reads.push(ReadRequest { id, after, tokens });
            }
            let mut signals = Vec::new();
            for s in t.get("signals").and_then(Json::as_arr).unwrap_or(&[]) {
                let text = s
                    .as_str()
                    .ok_or_else(|| format!("turn {} signal is not a string", i))?;
                signals.push(
                    Signal::parse(text).ok_or_else(|| format!("turn {} bad signal '{}'", i, text))?,
                );
            }
            turns.push(Turn { at, question, reads, signals });
        }
        Ok(Scenario { base_context_tokens, answer_tokens, heavy_tokens, ttl_secs, turns })
    }
}

fn plural(n: usize, word: &str) -> String {
    if n == 1 {
        format!("1 {}", word)
    } else {
        format!("{} {}s", n, word)
    }
}

fn read_tokens(reads: &[ReadRequest], id: &str) -> u64 {
    reads
        .iter()
        .find(|r| r.id == id)
        .map(|r| r.tokens as u64)
        .unwrap_or(0)
}

/// Run the baseline and the wise policy over the same scenario.
pub fn estimate(scenario: &Scenario) -> Result<Estimate, String> {
    let mut ctx_base = scenario.base_context_tokens;
    let mut ctx_wise = scenario.base_context_tokens;
    let mut cache = StatusCache::new();
    let mut per_turn = Vec::new();
    let (mut base_calls, mut base_tokens) = (0u64, 0u64);
    let (mut wise_calls, mut wise_tokens) = (0u64, 0u64);

    for (i, turn) in scenario.turns.iter().enumerate() {
        // Baseline: reads one by one, heavy on every failure question.
        let tier = crate::classify(&turn.question).tier;
        let mut b_calls: u32 = 1;
        let mut b_tokens: u64 = 0;
        for r in &turn.reads {
            b_tokens += ctx_base;
            ctx_base += r.tokens as u64;
            b_calls += 1;
        }
        if tier == Tier::Heavy {
            b_tokens += ctx_base;
            ctx_base += scenario.heavy_tokens;
            b_calls += 1;
        }
        b_tokens += ctx_base;
        ctx_base += scenario.answer_tokens;

        // Wise: follow the planner.
        let dec = plan_turn(
            &turn.question,
            turn.at,
            &turn.reads,
            &mut cache,
            &turn.signals,
            scenario.ttl_secs,
        )
        .map_err(|e: BatchError| format!("turn {}: {}", i, e))?;
        let mut w_calls: u32 = 1;
        let mut w_tokens: u64 = 0;
        let mut embedded_tokens: u64 = 0;
        if !dec.lookups.is_empty() {
            w_tokens += ctx_wise;
            let added: u64 = dec.lookups.iter().map(|id| read_tokens(&turn.reads, id)).sum();
            ctx_wise += added;
            w_calls += 1;
        } else if dec.cache == "hit" {
            // A cache hit puts the cached value inside the answer prompt: no
            // extra call, but the prompt carries the value's tokens once.
            embedded_tokens = dec
                .cached_value
                .as_deref()
                .map(|v| ((v.chars().count() as u64) + 3) / 4)
                .unwrap_or(0);
            w_tokens += embedded_tokens;
        }
        if dec.heavy_allowed {
            w_tokens += ctx_wise;
            ctx_wise += scenario.heavy_tokens;
            w_calls += 1;
        }
        w_tokens += ctx_wise;
        ctx_wise += scenario.answer_tokens;
        if dec.store_after_read {
            // The stored value is sized like the status read it came from, so a
            // later cache hit charges the right amount for the embedded value.
            let size = turn.reads.first().map(|r| r.tokens).unwrap_or(0) as usize;
            let value = "x".repeat(size * 4);
            let key = crate::cache::normalize_key_for(&turn.question, &crate::target_of(&turn.reads));
            cache.store(&key, &turn.question, &value, turn.at, scenario.ttl_secs);
        }

        let note = if dec.cache == "hit" {
            format!(
                "status cache hit ({}), 0 lookups, {} value tokens embedded",
                dec.checked_at_pt.clone().unwrap_or_default(),
                embedded_tokens
            )
        } else if dec.cache == "stale" {
            format!(
                "status cache stale: one re-read, stamped {}",
                dec.checked_at_pt.clone().unwrap_or_default()
            )
        } else if dec.cache == "miss" {
            format!(
                "status cache miss: one read, stamped {}",
                dec.checked_at_pt.clone().unwrap_or_default()
            )
        } else if dec.heavy_allowed {
            format!(
                "real failure signal: heavy check allowed, {} in {}",
                plural(dec.lookups.len(), "read"),
                plural(dec.waves, "wave")
            )
        } else if tier == Tier::Trivia {
            format!("trivia: 0 lookups, {} skipped", plural(turn.reads.len(), "read"))
        } else if tier == Tier::Heavy {
            format!(
                "no failure signal: heavy refused, {} in 1 wave",
                plural(dec.lookups.len(), "read")
            )
        } else {
            format!(
                "{} batched into {}, {} deferred",
                plural(dec.lookups.len(), "read"),
                plural(dec.waves, "wave"),
                dec.deferred.len()
            )
        };

        base_calls += b_calls as u64;
        base_tokens += b_tokens;
        wise_calls += w_calls as u64;
        wise_tokens += w_tokens;
        per_turn.push(TurnResult {
            turn: i + 1,
            question: turn.question.clone(),
            tier: tier.as_str().to_string(),
            baseline_calls: b_calls,
            baseline_tokens: b_tokens,
            wise_calls: w_calls,
            wise_tokens: w_tokens,
            saved_tokens: b_tokens as i64 - w_tokens as i64,
            note,
        });
    }

    let saved_calls = base_calls.saturating_sub(wise_calls);
    let saved_tokens = base_tokens.saturating_sub(wise_tokens);
    let saved_pct = if base_tokens > 0 {
        ((saved_tokens as f64) * 1000.0 / (base_tokens as f64)).round() / 10.0
    } else {
        0.0
    };
    Ok(Estimate {
        turns: scenario.turns.len(),
        baseline_calls: base_calls,
        baseline_tokens: base_tokens,
        wise_calls,
        wise_tokens,
        saved_calls,
        saved_tokens,
        saved_pct,
        per_turn,
    })
}

impl Estimate {
    pub fn to_json(&self) -> wake_collector::json::Json {
        use wake_collector::json::Json;
        let mut root = Json::obj();
        root.insert("turns", Json::Num(self.turns as f64));
        root.insert("baseline_calls", Json::Num(self.baseline_calls as f64));
        root.insert("baseline_tokens", Json::Num(self.baseline_tokens as f64));
        root.insert("wise_calls", Json::Num(self.wise_calls as f64));
        root.insert("wise_tokens", Json::Num(self.wise_tokens as f64));
        root.insert("saved_calls", Json::Num(self.saved_calls as f64));
        root.insert("saved_tokens", Json::Num(self.saved_tokens as f64));
        root.insert("saved_pct", Json::Num(self.saved_pct));
        let rows: Vec<Json> = self
            .per_turn
            .iter()
            .map(|t| {
                let mut j = Json::obj();
                j.insert("turn", Json::Num(t.turn as f64));
                j.insert("question", Json::str(&t.question));
                j.insert("tier", Json::str(&t.tier));
                j.insert("baseline_calls", Json::Num(t.baseline_calls as f64));
                j.insert("baseline_tokens", Json::Num(t.baseline_tokens as f64));
                j.insert("wise_calls", Json::Num(t.wise_calls as f64));
                j.insert("wise_tokens", Json::Num(t.wise_tokens as f64));
                j.insert("saved_tokens", Json::Num(t.saved_tokens as f64));
                j.insert("note", Json::str(&t.note));
                j
            })
            .collect();
        root.insert("per_turn", Json::Arr(rows));
        root
    }

    /// Plain text table for README and terminal use.
    pub fn to_table(&self) -> String {
        let mut out = String::new();
        out.push_str("turn | tier   | note | base calls | base tokens | wise calls | wise tokens\n");
        for t in &self.per_turn {
            out.push_str(&format!(
                "{} | {} | {} | {} | {} | {} | {}\n",
                t.turn, t.tier, t.note, t.baseline_calls, t.baseline_tokens, t.wise_calls, t.wise_tokens
            ));
        }
        out.push_str(&format!(
            "TOTAL ({} turns): baseline {} calls / {} tokens, wise {} calls / {} tokens, saved {} calls / {} tokens ({}%)",
            self.turns,
            self.baseline_calls,
            self.baseline_tokens,
            self.wise_calls,
            self.wise_tokens,
            self.saved_calls,
            self.saved_tokens,
            self.saved_pct
        ));
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use wake_collector::timept::unix_from_utc;

    fn t0() -> i64 {
        unix_from_utc(2026, 12, 26, 10, 0, 0) // 02:00 PT
    }

    fn scenario() -> Scenario {
        Scenario {
            base_context_tokens: 1000,
            answer_tokens: 100,
            heavy_tokens: 500,
            ttl_secs: 600,
            turns: vec![
                Turn {
                    at: t0(),
                    question: "what is a semicolon".to_string(),
                    reads: vec![ReadRequest { id: "f".into(), after: None, tokens: 400 }],
                    signals: vec![],
                },
                Turn {
                    at: t0() + 60,
                    question: "is the job done".to_string(),
                    reads: vec![ReadRequest { id: "s".into(), after: None, tokens: 50 }],
                    signals: vec![],
                },
                Turn {
                    at: t0() + 120,
                    question: "is the job done".to_string(),
                    reads: vec![ReadRequest { id: "s".into(), after: None, tokens: 50 }],
                    signals: vec![],
                },
            ],
        }
    }

    #[test]
    fn wise_calls_never_exceed_baseline() {
        let e = estimate(&scenario()).unwrap();
        assert!(e.wise_calls <= e.baseline_calls);
        assert!(e.wise_tokens < e.baseline_tokens);
        assert!(e.saved_pct > 0.0);
    }

    #[test]
    fn trivia_turn_costs_one_call_in_wise() {
        let e = estimate(&scenario()).unwrap();
        assert_eq!(e.per_turn[0].wise_calls, 1);
        assert_eq!(e.per_turn[0].tier, "trivia");
    }

    #[test]
    fn second_status_turn_is_a_cache_hit() {
        let e = estimate(&scenario()).unwrap();
        assert_eq!(e.per_turn[1].wise_calls, 2); // read + answer
        assert_eq!(e.per_turn[2].wise_calls, 1); // answer only
        assert!(e.per_turn[2].note.contains("cache hit"));
    }

    #[test]
    fn percentages_match_totals() {
        let e = estimate(&scenario()).unwrap();
        let calc = ((e.saved_tokens as f64) * 1000.0 / (e.baseline_tokens as f64)).round() / 10.0;
        assert_eq!(e.saved_pct, calc);
        assert_eq!(e.saved_tokens, e.baseline_tokens - e.wise_tokens);
    }
}
