//! Integration tests for the wise-spend crate: the four rules end to end, the
//! shipped scenario estimate, and the CLI.

use std::process::Command;
use wake_collector::json::Json;
use wake_collector::timept::unix_from_utc;
use wise_spend::{
    classify, estimate, plan_batches, plan_turn, remember_status, target_of, BatchError, CacheOutcome,
    ReadRequest, Scenario, Signal, StatusCache, Tier, DEFAULT_TTL_SECS,
};

fn r(id: &str, after: Option<&str>, tokens: u32) -> ReadRequest {
    ReadRequest {
        id: id.to_string(),
        after: after.map(|s| s.to_string()),
        tokens,
    }
}

fn t(h: i64, m: i64) -> i64 {
    // 2026-12-26 10:00 UTC = 02:00 PT (PST)
    unix_from_utc(2026, 12, 26, h, m, 0)
}

fn scenario() -> Scenario {
    let text = include_str!("../scenarios/session.json");
    Scenario::from_json(&Json::parse(text).unwrap()).unwrap()
}

#[test]
fn rule1_trivia_spends_zero_lookups_end_to_end() {
    let mut cache = StatusCache::new();
    let reads = vec![r("docs", None, 800), r("notes", None, 400)];
    let d = plan_turn("what is a semicolon", t(10, 0), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(d.tier, "trivia");
    assert_eq!(d.max_lookups, 0);
    assert!(d.lookups.is_empty());
    assert_eq!(d.waves, 0);
    assert_eq!(d.deferred, vec!["docs".to_string(), "notes".to_string()]);
    assert!(!d.heavy_allowed);
    assert_eq!(d.cache, "not-used");
    assert!(!d.store_after_read);
}

#[test]
fn rule1_plain_question_gets_one_lookup_round() {
    let mut cache = StatusCache::new();
    let reads = vec![r("a", None, 10), r("b", None, 10)];
    let d = plan_turn("list the files in the shared folder", t(10, 0), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(d.tier, "lookup");
    assert_eq!(d.max_lookups, 1);
    assert_eq!(d.waves, 1);
}

#[test]
fn rule2_independent_reads_are_one_wave() {
    let reads = vec![r("a", None, 700), r("b", None, 500), r("c", None, 900)];
    let waves = plan_batches(&reads).unwrap();
    assert_eq!(waves.len(), 1);
    assert_eq!(waves[0], vec!["a".to_string(), "b".to_string(), "c".to_string()]);
    let mut cache = StatusCache::new();
    let d = plan_turn("list the files in the shared folder", t(10, 0), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(d.lookups.len(), 3);
    assert_eq!(d.waves, 1);
    assert!(d.deferred.is_empty());
}

#[test]
fn rule2_dependent_reads_are_deferred_past_the_first_wave() {
    let reads = vec![r("grep", None, 500), r("open", Some("grep"), 400), r("caller", Some("open"), 300), r("extra", None, 100)];
    let mut cache = StatusCache::new();
    let d = plan_turn("find which script writes the run marker file", t(10, 0), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(d.lookups, vec!["grep".to_string(), "extra".to_string()]);
    assert_eq!(d.deferred, vec!["open".to_string(), "caller".to_string()]);
    assert_eq!(d.waves, 1);
}

#[test]
fn rule3_status_miss_then_hit_with_pt_stamp() {
    let mut cache = StatusCache::new();
    let reads = vec![r("job-state", None, 150)];
    let q = "is the job done";

    let first = plan_turn(q, t(10, 0), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(first.tier, "status");
    assert_eq!(first.cache, "miss");
    assert_eq!(first.lookups, vec!["job-state".to_string()]);
    assert_eq!(first.waves, 1);
    assert!(first.store_after_read);
    let stamp = first.checked_at_pt.clone().unwrap();
    assert!(stamp.ends_with(" PT"), "{}", stamp);
    assert_eq!(stamp, "2026-12-26 02:00:00 PT");

    // The read ran: store the value with the same time.
    remember_status(&mut cache, q, &target_of(&reads), "done, job 731 finished", t(10, 0), DEFAULT_TTL_SECS);

    let second = plan_turn(q, t(10, 3), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(second.cache, "hit");
    assert_eq!(second.max_lookups, 0);
    assert!(second.lookups.is_empty());
    assert_eq!(second.waves, 0);
    assert!(!second.store_after_read);
    assert_eq!(second.checked_at_pt.as_deref(), Some("2026-12-26 02:00:00 PT"));
    assert_eq!(second.cached_value.as_deref(), Some("done, job 731 finished"));
    assert!(second.why.contains("zero lookups"), "{}", second.why);
}

#[test]
fn rule3_status_cache_expires_after_ttl() {
    let mut cache = StatusCache::new();
    let reads = vec![r("job-state", None, 150)];
    let q = "is the job done";
    remember_status(&mut cache, q, &target_of(&reads), "done", t(10, 0), DEFAULT_TTL_SECS);

    let fresh = plan_turn(q, t(10, 10), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(fresh.cache, "hit");
    let stale = plan_turn(q, t(10, 10) + 1, &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(stale.cache, "stale");
    assert_eq!(stale.lookups, vec!["job-state".to_string()]);
    assert!(stale.store_after_read);
    assert_eq!(stale.checked_at_pt.as_deref(), Some("2026-12-26 02:10:01 PT"));
}

#[test]
fn rule3_status_question_without_listed_read_still_does_one_status_read() {
    let mut cache = StatusCache::new();
    let d = plan_turn("is the server running", t(10, 0), &[], &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(d.tier, "status");
    assert_eq!(d.lookups, vec!["status".to_string()]);
    assert_eq!(d.waves, 1);
}

#[test]
fn rule3_cache_persists_through_json() {
    let mut cache = StatusCache::new();
    remember_status(&mut cache, "is the job done?", "job-state", "yes", t(10, 0), 600);
    let text = cache.to_json().to_pretty();
    let mut back = StatusCache::from_json(&Json::parse(&text).unwrap()).unwrap();
    let reads = vec![r("job-state", None, 150)];
    let d = plan_turn("is the job done", t(10, 2), &reads, &mut back, &[], 600).unwrap();
    assert_eq!(d.cache, "hit");
    assert_eq!(d.cached_value.as_deref(), Some("yes"));
    assert_eq!(d.checked_at_pt.as_deref(), Some("2026-12-26 02:00:00 PT"));
}

#[test]
fn rule4_heavy_refused_on_clean_signal() {
    let mut cache = StatusCache::new();
    let reads = vec![r("build-log", None, 1200)];
    let d = plan_turn(
        "why did the build fail",
        t(10, 0),
        &reads,
        &mut cache,
        &[Signal::ExitCode(0), Signal::Clean],
        DEFAULT_TTL_SECS,
    )
    .unwrap();
    assert_eq!(d.tier, "heavy");
    assert!(!d.heavy_allowed);
    assert_eq!(d.max_lookups, 1);
    assert_eq!(d.waves, 1);
    assert_eq!(d.lookups, vec!["build-log".to_string()]);
    assert!(d.why.contains("refused"), "{}", d.why);
}

#[test]
fn rule4_heavy_refused_with_no_signal_at_all() {
    let mut cache = StatusCache::new();
    let d = plan_turn("the test suite is broken", t(10, 0), &[], &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert!(!d.heavy_allowed);
    assert_eq!(d.max_lookups, 1);
}

#[test]
fn rule4_heavy_allowed_on_real_failure() {
    let mut cache = StatusCache::new();
    let reads = vec![r("test-log", None, 1500)];
    let d = plan_turn(
        "the test suite is broken, diagnose it",
        t(10, 0),
        &reads,
        &mut cache,
        &[Signal::ExitCode(1), Signal::ErrorLine("error: 2 tests failed".into())],
        DEFAULT_TTL_SECS,
    )
    .unwrap();
    assert!(d.heavy_allowed);
    assert_eq!(d.lookups, vec!["test-log".to_string()]);
    assert!(d.why.contains("allowed"), "{}", d.why);
}

#[test]
fn rule4_failing_test_count_escalates_only_when_above_zero() {
    let mut cache = StatusCache::new();
    let q = "why did the test fail";
    let zero = plan_turn(q, t(10, 0), &[], &mut cache, &[Signal::TestFailed { failed: 0 }], DEFAULT_TTL_SECS).unwrap();
    assert!(!zero.heavy_allowed);
    let one = plan_turn(q, t(10, 0), &[], &mut cache, &[Signal::TestFailed { failed: 1 }], DEFAULT_TTL_SECS).unwrap();
    assert!(one.heavy_allowed);
}

#[test]
fn every_non_heavy_tier_stays_at_one_lookup_round() {
    for q in [
        "what is a semicolon",
        "list the files in the shared folder",
        "status of the pull request 7",
        "is the server running",
        "show me the open pull requests",
    ] {
        let mut cache = StatusCache::new();
        let reads = vec![r("a", None, 10), r("b", Some("a"), 10), r("c", Some("b"), 10)];
        let d = plan_turn(q, t(10, 0), &reads, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
        assert!(d.waves <= 1, "{} waves for {}", d.waves, q);
        assert!(d.max_lookups <= 1, "{} lookups allowed for {}", d.max_lookups, q);
        assert!(!d.heavy_allowed, "heavy allowed for {}", q);
    }
}

#[test]
fn bad_read_graph_is_returned_as_an_error() {
    let mut cache = StatusCache::new();
    let reads = vec![r("a", Some("b"), 1), r("b", Some("a"), 1)];
    let got = plan_turn("list the files", t(10, 0), &reads, &mut cache, &[], DEFAULT_TTL_SECS);
    assert!(matches!(got, Err(BatchError::Cycle(_))));
}

#[test]
fn scenario_parses_all_sixteen_turns() {
    let s = scenario();
    assert_eq!(s.turns.len(), 16);
    assert_eq!(s.base_context_tokens, 6000);
    assert_eq!(s.ttl_secs, 600);
}

#[test]
fn scenario_estimate_saves_real_tokens() {
    let e = estimate(&scenario()).unwrap();
    assert_eq!(e.turns, 16);
    assert!(e.wise_calls < e.baseline_calls, "wise {} vs baseline {}", e.wise_calls, e.baseline_calls);
    assert!(e.wise_tokens < e.baseline_tokens);
    assert!(e.saved_tokens == e.baseline_tokens - e.wise_tokens);
    // The shipped scenario must show a clear saving, not a rounding win.
    assert!(e.saved_pct >= 25.0, "saved only {}%", e.saved_pct);
}

#[test]
fn scenario_no_turn_spends_more_under_the_wise_policy() {
    let e = estimate(&scenario()).unwrap();
    for turn in &e.per_turn {
        assert!(
            turn.wise_calls <= turn.baseline_calls,
            "turn {} spends more calls: wise {} baseline {}",
            turn.turn,
            turn.wise_calls,
            turn.baseline_calls
        );
        assert!(
            turn.wise_tokens <= turn.baseline_tokens,
            "turn {} spends more tokens: wise {} baseline {}",
            turn.turn,
            turn.wise_tokens,
            turn.baseline_tokens
        );
    }
}

#[test]
fn scenario_trivia_turns_cost_one_call() {
    let e = estimate(&scenario()).unwrap();
    for idx in [0usize, 5, 11, 15] {
        let turn = &e.per_turn[idx];
        assert_eq!(turn.tier, "trivia", "turn {}", idx + 1);
        assert_eq!(turn.wise_calls, 1, "turn {}", idx + 1);
    }
}

#[test]
fn scenario_repeated_status_turns_hit_the_cache() {
    let e = estimate(&scenario()).unwrap();
    // turns 3, 4, 14 are repeats inside the TTL; turn 5 crossed it.
    assert!(e.per_turn[2].note.contains("cache hit"), "{}", e.per_turn[2].note);
    assert!(e.per_turn[3].note.contains("cache hit"), "{}", e.per_turn[3].note);
    assert_eq!(e.per_turn[3].wise_calls, 1);
    assert_eq!(e.per_turn[4].tier, "status");
    assert_eq!(e.per_turn[4].wise_calls, 2, "stale status must re-read once");
    assert!(e.per_turn[13].note.contains("cache hit"), "{}", e.per_turn[13].note);
}

#[test]
fn scenario_independent_reads_batch_and_dependent_ones_defer() {
    let e = estimate(&scenario()).unwrap();
    // turn 7: four independent reads -> 1 read call + answer
    assert_eq!(e.per_turn[6].wise_calls, 2);
    assert_eq!(e.per_turn[6].baseline_calls, 5);
    // turn 9: grep -> open -> caller, only the first wave runs
    assert_eq!(e.per_turn[8].wise_calls, 2);
    assert!(e.per_turn[8].note.contains("2 deferred"), "{}", e.per_turn[8].note);
}

#[test]
fn scenario_heavy_clean_turn_refused_and_real_failure_allowed() {
    let e = estimate(&scenario()).unwrap();
    let clean = &e.per_turn[9];
    assert_eq!(clean.tier, "heavy");
    assert!(clean.note.contains("heavy refused"), "{}", clean.note);
    assert_eq!(clean.wise_calls, 2, "one read + answer, no heavy");
    assert_eq!(clean.baseline_calls, 3, "baseline read + heavy + answer");

    let real = &e.per_turn[10];
    assert!(real.note.contains("heavy check allowed"), "{}", real.note);
    assert_eq!(real.wise_calls, 3, "read + heavy + answer");
    assert_eq!(real.wise_calls, real.baseline_calls);
}

#[test]
fn estimate_is_deterministic() {
    let a = estimate(&scenario()).unwrap();
    let b = estimate(&scenario()).unwrap();
    assert_eq!(a, b);
}

#[test]
fn cli_plan_prints_json_and_writes_the_cache_file() {
    let bin = env!("CARGO_BIN_EXE_wise-spend");
    let dir = std::env::temp_dir().join(format!("wise-spend-cli-{}", std::process::id()));
    let _ = std::fs::create_dir_all(&dir);
    let cache = dir.join("status-cache.json");
    let _ = std::fs::remove_file(&cache);

    let first = Command::new(bin)
        .args([
            "plan",
            "--question",
            "is the job done",
            "--now",
            "2026-12-26T02:00:00-08:00",
            "--value",
            "done",
            "--cache",
            cache.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(first.status.success(), "{}", String::from_utf8_lossy(&first.stderr));
    let out1 = Json::parse(&String::from_utf8_lossy(&first.stdout)).unwrap();
    assert_eq!(out1.get("cache").and_then(Json::as_str), Some("miss"));
    assert_eq!(out1.get("store_after_read").and_then(Json::as_bool), Some(true));
    assert_eq!(out1.get("checked_at_pt").and_then(Json::as_str), Some("2026-12-26 02:00:00 PT"));
    let on_disk = std::fs::read_to_string(&cache).unwrap();
    assert!(on_disk.contains("2026-12-26 02:00:00 PT"), "{}", on_disk);

    let second = Command::new(bin)
        .args([
            "plan",
            "--question",
            "is the job done",
            "--now",
            "2026-12-26T02:04:00-08:00",
            "--cache",
            cache.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(second.status.success(), "{}", String::from_utf8_lossy(&second.stderr));
    let out2 = Json::parse(&String::from_utf8_lossy(&second.stdout)).unwrap();
    assert_eq!(out2.get("cache").and_then(Json::as_str), Some("hit"));
    assert_eq!(out2.get("cached_value").and_then(Json::as_str), Some("done"));
    assert_eq!(out2.get("checked_at_pt").and_then(Json::as_str), Some("2026-12-26 02:00:00 PT"));

    let _ = std::fs::remove_file(&cache);
}

#[test]
fn cli_batch_and_estimate_commands_work() {
    let bin = env!("CARGO_BIN_EXE_wise-spend");
    let out = Command::new(bin)
        .args(["estimate", "--scenario", concat!(env!("CARGO_MANIFEST_DIR"), "/scenarios/session.json"), "--json"])
        .output()
        .unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    let j = Json::parse(&String::from_utf8_lossy(&out.stdout)).unwrap();
    assert_eq!(j.get("turns").and_then(Json::as_i64), Some(16));
    assert!(j.get("saved_tokens").and_then(Json::as_i64).unwrap_or(0) > 0);

    let dir = std::env::temp_dir().join(format!("wise-spend-cli-{}", std::process::id()));
    let _ = std::fs::create_dir_all(&dir);
    let reads = dir.join("reads.json");
    std::fs::write(
        &reads,
        "{\"reads\":[{\"id\":\"a\",\"after\":null,\"tokens\":10},{\"id\":\"b\",\"after\":\"a\",\"tokens\":10},{\"id\":\"c\",\"after\":null,\"tokens\":10}]}",
    )
    .unwrap();
    let out = Command::new(bin).args(["batch", "--reads", reads.to_str().unwrap()]).output().unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    let j = Json::parse(&String::from_utf8_lossy(&out.stdout)).unwrap();
    assert_eq!(j.get("wave_count").and_then(Json::as_i64), Some(2));
    let _ = std::fs::remove_file(&reads);
}

#[test]
fn pt_stamp_appears_once_in_why_text() {
    let mut cache = StatusCache::new();
    let miss = plan_turn("is the job done", t(10, 0), &[], &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert!(!miss.why.contains("PT PT"), "{}", miss.why);
    assert!(miss.why.ends_with(" PT"), "{}", miss.why);
    assert_eq!(miss.checked_at_pt.as_deref(), Some("2026-12-26 02:00:00 PT"));
    assert!(miss.why.ends_with(miss.checked_at_pt.as_deref().unwrap()), "{}", miss.why);
    remember_status(&mut cache, "is the job done", "", "done", t(10, 0), DEFAULT_TTL_SECS);
    let hit = plan_turn("is the job done", t(10, 1), &[], &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert!(!hit.why.contains("PT PT"), "{}", hit.why);
}

#[test]
fn rule3_cache_key_includes_target() {
    let mut cache = StatusCache::new();
    let q = "is the job done";
    let reads_a = vec![r("job-a", None, 150)];
    let reads_b = vec![r("job-b", None, 150)];
    let first = plan_turn(q, t(10, 0), &reads_a, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(first.cache, "miss");
    remember_status(&mut cache, q, &target_of(&reads_a), "job a done", t(10, 0), DEFAULT_TTL_SECS);
    let hit_a = plan_turn(q, t(10, 3), &reads_a, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(hit_a.cache, "hit");
    assert_eq!(hit_a.cached_value.as_deref(), Some("job a done"));
    let miss_b = plan_turn(q, t(10, 3), &reads_b, &mut cache, &[], DEFAULT_TTL_SECS).unwrap();
    assert_eq!(miss_b.cache, "miss", "same question about another target must not hit");
    assert!(miss_b.cached_value.is_none());
}

#[test]
fn classification_table_matches_the_rules() {
    assert_eq!(classify("what is a semicolon").tier, Tier::Trivia);
    assert_eq!(classify("status of the pull request 7").tier, Tier::Status);
    assert_eq!(classify("why did the build fail").tier, Tier::Heavy);
    assert_eq!(classify("list the files in the shared folder").tier, Tier::Lookup);
    // A fresh CacheEntry is never returned for a question that was not cached.
    let cache = StatusCache::new();
    assert_eq!(cache.check("is the job done", t(10, 0)), CacheOutcome::Miss);
}
