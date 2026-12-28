use std::cell::Cell;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use wake_collector::json::Json;
use wake_collector::status_cache::{
    self, annotate, evaluate, load_or_collect, load_or_collect_for, parse_doc, wrap_doc,
    write_cache, write_cache_with_id, CacheInfo, DEFAULT_MAX_AGE_SECS, SCHEMA,
};
use wake_collector::timept::{self, unix_from_utc};

// 2026-12-25 20:05:00 PT = 2026-12-26 04:05:00 UTC (PST, winter)
fn t0() -> i64 {
    unix_from_utc(2026, 12, 26, 4, 5, 0)
}

fn temp_root(tag: &str) -> PathBuf {
    let dir =
        std::env::temp_dir().join(format!("wake-status-cache-{}-{}", tag, std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn fixture_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join("full")
}

fn mock_snap(marker: &str, now: i64) -> Json {
    let mut s = Json::obj();
    s.insert("schema", Json::str("hermes-wake-snapshot/1"));
    s.insert("collected_at_pt", Json::str(&timept::pt_datetime(now)));
    s.insert("collected_at_unix", Json::Num(now as f64));
    s.insert("host", Json::str("test-host"));
    s.insert("marker", Json::str(marker));
    s
}

fn g<'a>(v: &'a Json, path: &str) -> Option<&'a Json> {
    let mut cur = v;
    for seg in path.split('.') {
        cur = cur.get(seg)?;
    }
    Some(cur)
}

fn s<'a>(v: &'a Json, path: &str) -> &'a str {
    g(v, path).and_then(|x| x.as_str()).unwrap_or("<missing>")
}

fn b(v: &Json, path: &str) -> bool {
    g(v, path).and_then(|x| x.as_bool()).unwrap_or(false)
}

fn i(v: &Json, path: &str) -> i64 {
    g(v, path).and_then(|x| x.as_i64()).unwrap_or(-1)
}

fn run_cli(args: &[&str]) -> (bool, String, String) {
    let out = Command::new(env!("CARGO_BIN_EXE_wake-collector"))
        .args(args)
        .output()
        .expect("run wake-collector");
    (
        out.status.success(),
        String::from_utf8_lossy(&out.stdout).to_string(),
        String::from_utf8_lossy(&out.stderr).to_string(),
    )
}

#[test]
fn cache_hit_under_30_minutes_skips_live_collect() {
    let tmp = temp_root("hit");
    let cache = tmp.join("fleet-status-cache.json");
    let now = t0();

    let live_calls = Cell::new(0);
    let (snap1, info1) = load_or_collect(Some(&cache), now, DEFAULT_MAX_AGE_SECS, |n| {
        live_calls.set(live_calls.get() + 1);
        mock_snap("live-1", n)
    });
    assert_eq!(live_calls.get(), 1);
    assert_eq!(info1.source, "live");
    assert!(!info1.hit);
    assert!(info1.fresh);
    assert_eq!(info1.age_secs, 0);
    assert_eq!(info1.max_age_secs, 1800);
    assert_eq!(info1.cached_at_pt, "2026-12-25 20:05:00 PT");
    assert_eq!(s(&snap1, "collected_at_pt"), "2026-12-25 20:05:00 PT");
    assert_eq!(s(&snap1, "cache.source"), "live");
    assert!(b(&snap1, "cache.fresh"));
    assert_eq!(s(&snap1, "status_as_of_pt"), "2026-12-25 20:05:00 PT");
    assert!(cache.exists(), "first live run must write the cache");

    // 29 minutes later: hit, same snapshot, no live collect.
    let hit_calls = Cell::new(0);
    let (snap2, info2) = load_or_collect(Some(&cache), now + 29 * 60, DEFAULT_MAX_AGE_SECS, |n| {
        hit_calls.set(hit_calls.get() + 1);
        mock_snap("live-2", n)
    });
    assert_eq!(
        hit_calls.get(),
        0,
        "cache hit under 30 min must not collect live"
    );
    assert_eq!(info2.source, "cache");
    assert!(info2.hit);
    assert!(info2.fresh);
    assert_eq!(info2.age_secs, 1740);
    assert_eq!(info2.cached_at_unix, now);
    assert_eq!(info2.cached_at_pt, "2026-12-25 20:05:00 PT");
    assert_eq!(info2.reason, "hit_under_max_age");
    assert_eq!(s(&snap2, "marker"), "live-1");
    assert_eq!(i(&snap2, "collected_at_unix"), now);
    assert_eq!(s(&snap2, "cache.source"), "cache");
    assert!(b(&snap2, "cache.hit"));
    assert!(b(&snap2, "cache.fresh"));
    assert_eq!(i(&snap2, "cache.age_secs"), 1740);
    assert_eq!(s(&snap2, "cache.cached_at_pt"), "2026-12-25 20:05:00 PT");

    // One second before the limit (1799 s) is still a hit.
    let edge_calls = Cell::new(0);
    let (_snap3, info3) = load_or_collect(Some(&cache), now + 1799, DEFAULT_MAX_AGE_SECS, |n| {
        edge_calls.set(edge_calls.get() + 1);
        mock_snap("live-3", n)
    });
    assert_eq!(edge_calls.get(), 0);
    assert_eq!(info3.source, "cache");
    assert!(info3.fresh);
    assert_eq!(info3.age_secs, 1799);

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn live_refresh_at_and_after_30_minutes() {
    let tmp = temp_root("refresh");
    let cache = tmp.join("fleet-status-cache.json");
    let now = t0();

    let first = Cell::new(0);
    let (_s1, info1) = load_or_collect(Some(&cache), now, DEFAULT_MAX_AGE_SECS, |n| {
        first.set(first.get() + 1);
        mock_snap("v1", n)
    });
    assert_eq!(first.get(), 1);
    assert_eq!(info1.source, "live");

    // Exactly 30 minutes old: stale, live collect runs, cache is rewritten.
    let second = Cell::new(0);
    let (snap2, info2) = load_or_collect(Some(&cache), now + 1800, DEFAULT_MAX_AGE_SECS, |n| {
        second.set(second.get() + 1);
        mock_snap("v2", n)
    });
    assert_eq!(second.get(), 1, "30 minute old cache must refresh live");
    assert_eq!(info2.source, "live");
    assert!(!info2.hit);
    assert!(info2.fresh);
    assert_eq!(info2.cached_at_unix, now + 1800);
    assert_eq!(info2.cached_at_pt, "2026-12-25 20:35:00 PT");
    assert_eq!(info2.reason, "refreshed_stale_age_secs=1800");
    assert_eq!(s(&snap2, "marker"), "v2");
    assert_eq!(s(&snap2, "cache.source"), "live");
    assert!(!b(&snap2, "cache.hit"));

    // Cache file now holds v2 with the new PT timestamp.
    let doc = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    assert_eq!(doc.schema, SCHEMA);
    assert_eq!(doc.cached_at_unix, now + 1800);
    assert_eq!(doc.cached_at_pt, "2026-12-25 20:35:00 PT");
    assert_eq!(s(&doc.snapshot, "marker"), "v2");
    assert_eq!(i(&doc.snapshot, "collected_at_unix"), now + 1800);

    // One minute later it is a cache hit again, serving v2.
    let third = Cell::new(0);
    let (snap3, info3) = load_or_collect(Some(&cache), now + 1860, DEFAULT_MAX_AGE_SECS, |n| {
        third.set(third.get() + 1);
        mock_snap("v3", n)
    });
    assert_eq!(third.get(), 0);
    assert_eq!(info3.source, "cache");
    assert!(info3.hit);
    assert_eq!(info3.age_secs, 60);
    assert_eq!(s(&snap3, "marker"), "v2");

    // 31 minutes after the last refresh: stale again, v3 collected live.
    let fourth = Cell::new(0);
    let (snap4, info4) = load_or_collect(
        Some(&cache),
        now + 1800 + 31 * 60,
        DEFAULT_MAX_AGE_SECS,
        |n| {
            fourth.set(fourth.get() + 1);
            mock_snap("v4", n)
        },
    );
    assert_eq!(fourth.get(), 1);
    assert_eq!(info4.source, "live");
    assert_eq!(info4.reason, "refreshed_stale_age_secs=1860");
    assert_eq!(s(&snap4, "marker"), "v4");

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn stale_cache_is_never_served_as_fresh() {
    // Pure freshness rule at the 30 minute boundary.
    let now = t0();
    assert!(evaluate(now, now, 1800).0);
    assert!(evaluate(now, now + 1799, 1800).0);
    assert!(!evaluate(now, now + 1800, 1800).0);
    assert!(!evaluate(now, now + 1860, 1800).0);
    let (fresh, age, reason) = evaluate(now, now + 1860, 1800);
    assert!(!fresh);
    assert_eq!(age, 1860);
    assert_eq!(reason, "stale_age_secs=1860");

    // Seed an old cache file (31 minutes before now) and ask for status at now.
    let tmp = temp_root("stale");
    let cache = tmp.join("fleet-status-cache.json");
    write_cache(&cache, &mock_snap("old-data", now - 1860), now - 1860, 1800).unwrap();
    let old_doc = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    assert_eq!(old_doc.cached_at_unix, now - 1860);

    let calls = Cell::new(0);
    let (snap, info) = load_or_collect(Some(&cache), now, DEFAULT_MAX_AGE_SECS, |n| {
        calls.set(calls.get() + 1);
        mock_snap("new-data", n)
    });
    assert_eq!(calls.get(), 1, "stale cache must trigger a live collect");
    assert_eq!(info.source, "live");
    assert!(!info.hit);
    assert!(info.fresh);
    assert_eq!(info.reason, "refreshed_stale_age_secs=1860");
    assert_eq!(s(&snap, "marker"), "new-data");
    assert_eq!(s(&snap, "cache.source"), "live");
    assert!(!b(&snap, "cache.hit"));
    assert!(b(&snap, "cache.fresh"));
    assert_eq!(s(&snap, "status_as_of_pt"), "2026-12-25 20:05:00 PT");
    // The stale payload never appears anywhere in the served snapshot.
    assert!(!snap.to_compact().to_string().contains("old-data"));

    // Annotating a stale info object must keep fresh=false, never upgrade it.
    let stale_info = CacheInfo {
        source: "cache",
        hit: true,
        fresh: false,
        cached_at_unix: now - 1860,
        cached_at_pt: timept::pt_datetime(now - 1860),
        age_secs: 1860,
        max_age_secs: 1800,
        reason: "stale_age_secs=1860".to_string(),
        write_error: None,
    };
    let shown = annotate(mock_snap("old-data", now - 1860), &stale_info);
    assert!(!b(&shown, "cache.fresh"));
    assert!(!b(&shown, "status_fresh"));
    assert_eq!(i(&shown, "cache.age_secs"), 1860);

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn missing_corrupt_and_bad_schema_cache_trigger_live_refresh() {
    let tmp = temp_root("bad");
    let cache = tmp.join("nested").join("dir").join("status-cache.json");
    let now = t0();

    // Missing file (and missing parent dirs) -> live collect, cache created.
    let c1 = Cell::new(0);
    let (snap1, info1) = load_or_collect(Some(&cache), now, DEFAULT_MAX_AGE_SECS, |n| {
        c1.set(c1.get() + 1);
        mock_snap("from-missing", n)
    });
    assert_eq!(c1.get(), 1);
    assert_eq!(info1.source, "live");
    assert_eq!(info1.reason, "refreshed_cache_missing");
    assert_eq!(s(&snap1, "marker"), "from-missing");
    assert!(cache.exists());
    assert_eq!(
        s(
            &parse_doc(&fs::read_to_string(&cache).unwrap())
                .unwrap()
                .snapshot,
            "marker"
        ),
        "from-missing"
    );

    // Corrupt JSON -> live collect, cache overwritten.
    fs::write(&cache, b"{ not json").unwrap();
    let c2 = Cell::new(0);
    let (snap2, info2) = load_or_collect(Some(&cache), now + 10, DEFAULT_MAX_AGE_SECS, |n| {
        c2.set(c2.get() + 1);
        mock_snap("from-corrupt", n)
    });
    assert_eq!(c2.get(), 1);
    assert_eq!(info2.source, "live");
    assert!(
        info2.reason.starts_with("refreshed_cache_corrupt"),
        "{}",
        info2.reason
    );
    assert_eq!(s(&snap2, "marker"), "from-corrupt");

    // Wrong schema -> live collect.
    fs::write(
        &cache,
        b"{\"schema\":\"other/1\",\"cached_at_unix\":1,\"cached_at_pt\":\"x\",\"snapshot\":{}}",
    )
    .unwrap();
    let c3 = Cell::new(0);
    let (snap3, info3) = load_or_collect(Some(&cache), now + 20, DEFAULT_MAX_AGE_SECS, |n| {
        c3.set(c3.get() + 1);
        mock_snap("from-schema", n)
    });
    assert_eq!(c3.get(), 1);
    assert_eq!(info3.source, "live");
    assert!(
        info3.reason.contains("cache_schema_mismatch"),
        "{}",
        info3.reason
    );
    assert_eq!(s(&snap3, "marker"), "from-schema");

    // PT timestamp that does not match the stored unix time -> live collect.
    let mut bad = wrap_doc(&mock_snap("bad-pt", now), now, 1800);
    bad.insert("cached_at_pt", Json::str("2000-01-01 00:00:00 PT"));
    fs::write(&cache, bad.to_pretty()).unwrap();
    let c4 = Cell::new(0);
    let (snap4, info4) = load_or_collect(Some(&cache), now + 30, DEFAULT_MAX_AGE_SECS, |n| {
        c4.set(c4.get() + 1);
        mock_snap("from-bad-pt", n)
    });
    assert_eq!(c4.get(), 1);
    assert_eq!(info4.source, "live");
    assert_eq!(info4.reason, "refreshed_cache_pt_mismatch");
    assert_eq!(s(&snap4, "marker"), "from-bad-pt");

    // Valid cache doc whose embedded snapshot has a different schema -> live collect.
    let mut bad_snap = mock_snap("bad-snap", now);
    bad_snap.insert("schema", Json::str("hermes-wake-snapshot/0"));
    fs::write(&cache, wrap_doc(&bad_snap, now, 1800).to_pretty()).unwrap();
    let c5 = Cell::new(0);
    let (snap5, info5) = load_or_collect(Some(&cache), now + 40, DEFAULT_MAX_AGE_SECS, |n| {
        c5.set(c5.get() + 1);
        mock_snap("from-bad-snap-schema", n)
    });
    assert_eq!(c5.get(), 1);
    assert_eq!(info5.source, "live");
    assert!(
        info5.reason.contains("cache_snapshot_schema_mismatch"),
        "{}",
        info5.reason
    );
    assert_eq!(s(&snap5, "marker"), "from-bad-snap-schema");

    // Present but non-positive/non-integer max_age_secs -> live collect.
    let mut bad_age = wrap_doc(&mock_snap("bad-age", now), now, 1800);
    bad_age.insert("max_age_secs", Json::str("soon"));
    fs::write(&cache, bad_age.to_pretty()).unwrap();
    let c6 = Cell::new(0);
    let (snap6, info6) = load_or_collect(Some(&cache), now + 50, DEFAULT_MAX_AGE_SECS, |n| {
        c6.set(c6.get() + 1);
        mock_snap("from-bad-age", n)
    });
    assert_eq!(c6.get(), 1);
    assert_eq!(info6.source, "live");
    assert!(info6.reason.contains("cache_corrupt"), "{}", info6.reason);
    assert_eq!(s(&snap6, "marker"), "from-bad-age");

    let mut zero_age = wrap_doc(&mock_snap("zero-age", now), now, 1800);
    zero_age.insert("max_age_secs", Json::Num(0.0));
    fs::write(&cache, zero_age.to_pretty()).unwrap();
    let c7 = Cell::new(0);
    let (snap7, info7) = load_or_collect(Some(&cache), now + 60, DEFAULT_MAX_AGE_SECS, |n| {
        c7.set(c7.get() + 1);
        mock_snap("from-zero-age", n)
    });
    assert_eq!(c7.get(), 1);
    assert_eq!(info7.source, "live");
    assert!(info7.reason.contains("cache_corrupt"), "{}", info7.reason);
    assert_eq!(s(&snap7, "marker"), "from-zero-age");

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn future_timestamp_is_treated_as_stale() {
    let tmp = temp_root("future");
    let cache = tmp.join("cache.json");
    let now = t0();
    write_cache(
        &cache,
        &mock_snap("future-data", now + 600),
        now + 600,
        1800,
    )
    .unwrap();

    let (fresh, age, reason) = evaluate(now + 600, now, 1800);
    assert!(!fresh);
    assert_eq!(age, -600);
    assert_eq!(reason, "future_timestamp");

    let calls = Cell::new(0);
    let (snap, info) = load_or_collect(Some(&cache), now, DEFAULT_MAX_AGE_SECS, |n| {
        calls.set(calls.get() + 1);
        mock_snap("fresh-data", n)
    });
    assert_eq!(calls.get(), 1);
    assert_eq!(info.source, "live");
    assert_eq!(info.reason, "refreshed_future_timestamp");
    assert_eq!(s(&snap, "marker"), "fresh-data");
    let doc = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    assert_eq!(doc.cached_at_unix, now);

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn cache_document_carries_the_pt_timestamp() {
    let tmp = temp_root("pt");
    let winter = unix_from_utc(2026, 12, 26, 10, 0, 0); // 02:00 PST
    let summer = unix_from_utc(2026, 7, 4, 19, 0, 0); // 12:00 PDT

    let winter_path = tmp.join("winter.json");
    write_cache(&winter_path, &mock_snap("w", winter), winter, 1800).unwrap();
    let wdoc = parse_doc(&fs::read_to_string(&winter_path).unwrap()).unwrap();
    assert_eq!(wdoc.cached_at_pt, "2026-12-26 02:00:00 PT");
    assert_eq!(wdoc.max_age_secs, 1800);
    assert_eq!(
        s(&wdoc.snapshot, "collected_at_pt"),
        "2026-12-26 02:00:00 PT"
    );

    let summer_path = tmp.join("summer.json");
    write_cache(&summer_path, &mock_snap("s", summer), summer, 1800).unwrap();
    let sdoc = parse_doc(&fs::read_to_string(&summer_path).unwrap()).unwrap();
    assert_eq!(sdoc.cached_at_pt, "2026-07-04 12:00:00 PT");

    // Default max age is 30 minutes; a non-positive value falls back to it.
    assert_eq!(DEFAULT_MAX_AGE_SECS, 1800);
    assert_eq!(status_cache::effective_max_age(0), 1800);
    assert_eq!(status_cache::effective_max_age(-5), 1800);
    assert_eq!(status_cache::effective_max_age(600), 600);
    let (snap, info) = load_or_collect(None, winter, 0, |n| mock_snap("no-cache", n));
    assert_eq!(info.source, "live");
    assert_eq!(info.max_age_secs, 1800);
    assert_eq!(info.reason, "no_cache_path");
    assert!(b(&snap, "cache.fresh"));

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn cli_status_cache_hits_under_30_min_and_refreshes_after() {
    let tmp = temp_root("cli");
    let cfg = fixture_dir().join("config.json");
    let cache = tmp.join("shared").join("fleet-status-cache.json");
    let out1 = tmp.join("out1.json");
    let out2 = tmp.join("out2.json");
    let out3 = tmp.join("out3.json");
    let cfg_s = cfg.to_string_lossy().to_string();
    let cache_s = cache.to_string_lossy().to_string();
    let t = t0();

    // Run 1: no cache yet -> live collect, writes the cache with PT timestamp.
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_s,
        "--now",
        &t.to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out1.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "run1 stderr: {}", stderr);
    assert!(stdout.contains("CACHE source=live hit=false fresh=true age_secs=0 max_age_secs=1800 cached_at=\"2026-12-25 20:05:00 PT\" reason=refreshed_cache_missing"), "run1 stdout:\n{}", stdout);
    let snap1 = Json::parse(&fs::read_to_string(&out1).unwrap()).unwrap();
    assert_eq!(s(&snap1, "cache.source"), "live");
    assert!(b(&snap1, "cache.fresh"));
    assert_eq!(s(&snap1, "cache.cached_at_pt"), "2026-12-25 20:05:00 PT");
    assert_eq!(i(&snap1, "collected_at_unix"), t);
    let doc = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    assert_eq!(doc.cached_at_unix, t);
    assert_eq!(doc.cached_at_pt, "2026-12-25 20:05:00 PT");

    // Run 2: 10 minutes later -> cache hit, snapshot is the cached one, no live collect.
    let t2 = t + 600;
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_s,
        "--now",
        &t2.to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out2.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "run2 stderr: {}", stderr);
    assert!(stdout.contains("CACHE source=cache hit=true fresh=true age_secs=600 max_age_secs=1800 cached_at=\"2026-12-25 20:05:00 PT\" reason=hit_under_max_age"), "run2 stdout:\n{}", stdout);
    assert!(
        stdout.contains("PRS 2 "),
        "cached snapshot keeps snapshot data:\n{}",
        stdout
    );
    let snap2 = Json::parse(&fs::read_to_string(&out2).unwrap()).unwrap();
    assert_eq!(s(&snap2, "cache.source"), "cache");
    assert!(b(&snap2, "cache.hit"));
    assert!(b(&snap2, "cache.fresh"));
    assert_eq!(i(&snap2, "cache.age_secs"), 600);
    assert_eq!(
        i(&snap2, "collected_at_unix"),
        t,
        "cached snapshot keeps its own PT timestamp"
    );
    assert_eq!(s(&snap2, "collected_at_pt"), "2026-12-25 20:05:00 PT");
    assert_eq!(s(&snap2, "status_as_of_pt"), "2026-12-25 20:05:00 PT");

    // Comparing a cache hit against the earlier live snapshot stays UNCHANGED:
    // cache annotation fields do not move the stable hash.
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_s,
        "--now",
        &t2.to_string(),
        "--status-cache",
        &cache_s,
        "--compare",
        &out1.to_string_lossy(),
        "--quiet",
    ]);
    assert!(ok, "compare stderr: {}", stderr);
    assert!(
        stdout.starts_with("UNCHANGED"),
        "compare stdout: {}",
        stdout
    );

    // Run 3: 31 minutes after the first collect -> stale, live refresh, cache rewritten.
    let t3 = t + 31 * 60;
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_s,
        "--now",
        &t3.to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out3.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "run3 stderr: {}", stderr);
    assert!(stdout.contains("CACHE source=live hit=false fresh=true age_secs=0 max_age_secs=1800 cached_at=\"2026-12-25 20:36:00 PT\" reason=refreshed_stale_age_secs=1860"), "run3 stdout:\n{}", stdout);
    let snap3 = Json::parse(&fs::read_to_string(&out3).unwrap()).unwrap();
    assert_eq!(s(&snap3, "cache.source"), "live");
    assert!(!b(&snap3, "cache.hit"));
    assert_eq!(i(&snap3, "collected_at_unix"), t3);
    assert_eq!(s(&snap3, "collected_at_pt"), "2026-12-25 20:36:00 PT");
    let doc3 = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    assert_eq!(doc3.cached_at_unix, t3);
    assert_eq!(doc3.cached_at_pt, "2026-12-25 20:36:00 PT");
    assert_eq!(i(&doc3.snapshot, "collected_at_unix"), t3);

    // Custom max age: with --cache-max-age 60, run 4 one minute later refreshes.
    let t4 = t3 + 61;
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_s,
        "--now",
        &t4.to_string(),
        "--status-cache",
        &cache_s,
        "--cache-max-age",
        "60",
        "--summary",
    ]);
    assert!(ok, "run4 stderr: {}", stderr);
    assert!(
        stdout.contains("CACHE source=live hit=false fresh=true age_secs=0 max_age_secs=60"),
        "run4 stdout:\n{}",
        stdout
    );

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn cache_identity_mismatch_forces_live_and_refreshes() {
    let tmp = temp_root("config-id");
    let cache = tmp.join("cache.json");
    let now = t0();

    // First write stores the identity that produced the snapshot.
    let (_s1, info1) = load_or_collect_for(Some(&cache), now, 1800, Some("hostA:cfgA"), |n| {
        mock_snap("a", n)
    });
    assert_eq!(info1.source, "live");
    assert!(!info1.hit);

    // Same identity inside max age is a real cache hit.
    let (snap2, info2) =
        load_or_collect_for(Some(&cache), now + 10, 1800, Some("hostA:cfgA"), |n| {
            mock_snap("live-for-a", n)
        });
    assert!(info2.hit, "same config identity should hit");
    assert_eq!(s(&snap2, "marker"), "a");

    // Different config on the same cache path must not get the other config's data.
    let (snap3, info3) =
        load_or_collect_for(Some(&cache), now + 20, 1800, Some("hostA:cfgB"), |n| {
            mock_snap("b", n)
        });
    assert!(!info3.hit, "different config identity must miss");
    assert_eq!(info3.source, "live");
    assert_eq!(s(&snap3, "marker"), "b");
    assert!(
        info3.reason.contains("config_mismatch"),
        "reason: {}",
        info3.reason
    );

    // A legacy document with no config_id is not trusted by an identity caller.
    write_cache(&cache, &mock_snap("legacy", now + 30), now + 30, 1800).unwrap();
    let (snap4, info4) =
        load_or_collect_for(Some(&cache), now + 40, 1800, Some("hostA:cfgB"), |n| {
            mock_snap("c", n)
        });
    assert!(!info4.hit, "missing config identity must miss");
    assert_eq!(s(&snap4, "marker"), "c");
    assert!(
        info4.reason.contains("config_identity_missing"),
        "reason: {}",
        info4.reason
    );

    // Writing with an identity records it in the document and a matching reader hits.
    write_cache_with_id(
        &cache,
        &mock_snap("d", now + 50),
        now + 50,
        1800,
        Some("hostA:cfgB"),
    )
    .unwrap();
    let doc = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    assert_eq!(doc.config_id.as_deref(), Some("hostA:cfgB"));
    let (snap5, info5) =
        load_or_collect_for(Some(&cache), now + 60, 1800, Some("hostA:cfgB"), |n| {
            mock_snap("live-for-cfgB", n)
        });
    assert!(info5.hit);
    assert_eq!(s(&snap5, "marker"), "d");

    let _ = fs::remove_dir_all(&tmp);
}

fn write_config_with_latest_max(dir: &Path, name: &str, latest_max: usize) -> PathBuf {
    let fx = fixture_dir().to_string_lossy().replace('\\', "/");
    let body = format!(
        r#"{{
  "hermes_home": "{fx}/hermes_home",
  "vault": "{fx}/vault",
  "device_status": "{fx}/router/device-router-status.json",
  "router_heartbeat": "{fx}/router/heartbeat.json",
  "orchestrator_results": "{fx}/orchestrator-home/RESULTS-FOR-HERMES.md",
  "orchestrator_inbox": "{fx}/orchestrator-home/inbox",
  "results_dir": "{fx}/shared_jobs",
  "pr_json_file": "{fx}/prs.json",
  "pr_repos": ["acme/app"],
  "latest_results_max": {latest_max},
  "router_fresh_secs": 600,
  "router_aging_secs": 1800,
  "fleet_fresh_secs": 3600,
  "fleet_aging_secs": 21600,
  "limits_fresh_secs": 600,
  "limits_aging_secs": 3600,
  "allow_network": false
}}"#
    );
    let p = dir.join(name);
    fs::write(&p, body).unwrap();
    p
}

#[test]
fn cli_two_configs_same_cache_path_miss_then_matching_config_hits() {
    let tmp = temp_root("cli-config-id");
    let cfg_a = write_config_with_latest_max(&tmp, "config-a.json", 5);
    let cfg_b = write_config_with_latest_max(&tmp, "config-b.json", 2);
    let cache = tmp.join("shared").join("fleet-status-cache.json");
    let cache_s = cache.to_string_lossy().to_string();
    let cfg_a_s = cfg_a.to_string_lossy().to_string();
    let cfg_b_s = cfg_b.to_string_lossy().to_string();
    let t = t0();

    // Config A: no cache yet -> live collect, writes the cache with A's identity.
    let out_a1 = tmp.join("a1.json");
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_a_s,
        "--now",
        &t.to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out_a1.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "A run1 stderr: {}", stderr);
    assert!(
        stdout.contains("CACHE source=live hit=false fresh=true age_secs=0 max_age_secs=1800 cached_at=\"2026-12-25 20:05:00 PT\" reason=refreshed_cache_missing"),
        "A run1 stdout:\n{}",
        stdout
    );
    let doc_a = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    let id_a = doc_a
        .config_id
        .clone()
        .expect("cache written by CLI must carry a config identity");

    // Config A again 10 s later -> matching cache hit, no live refresh.
    let out_a2 = tmp.join("a2.json");
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_a_s,
        "--now",
        &(t + 10).to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out_a2.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "A run2 stderr: {}", stderr);
    assert!(
        stdout.contains("CACHE source=cache hit=true fresh=true age_secs=10 max_age_secs=1800 cached_at=\"2026-12-25 20:05:00 PT\" reason=hit_under_max_age"),
        "A run2 stdout:\n{}",
        stdout
    );
    let snap_a2 = Json::parse(&fs::read_to_string(&out_a2).unwrap()).unwrap();
    assert_eq!(s(&snap_a2, "cache.source"), "cache");
    assert!(b(&snap_a2, "cache.hit"));

    // Config B on the same cache path -> must NOT get A's snapshot; live refresh.
    let out_b1 = tmp.join("b1.json");
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_b_s,
        "--now",
        &(t + 20).to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out_b1.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "B run1 stderr: {}", stderr);
    assert!(
        stdout.contains("CACHE source=live hit=false fresh=true age_secs=0 max_age_secs=1800 cached_at=\"2026-12-25 20:05:20 PT\" reason=refreshed_config_mismatch"),
        "B run1 stdout:\n{}",
        stdout
    );
    let snap_b1 = Json::parse(&fs::read_to_string(&out_b1).unwrap()).unwrap();
    assert_eq!(s(&snap_b1, "cache.source"), "live");
    assert!(!b(&snap_b1, "cache.hit"));
    assert_eq!(i(&snap_b1, "collected_at_unix"), t + 20);
    let doc_b = parse_doc(&fs::read_to_string(&cache).unwrap()).unwrap();
    let id_b = doc_b
        .config_id
        .clone()
        .expect("cache rewritten by CLI must carry B's config identity");
    assert_ne!(
        id_a, id_b,
        "distinct effective configs must produce distinct cache identities"
    );

    // Config B again 10 s later -> matching cache hit for B.
    let out_b2 = tmp.join("b2.json");
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_b_s,
        "--now",
        &(t + 30).to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out_b2.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "B run2 stderr: {}", stderr);
    assert!(
        stdout.contains("CACHE source=cache hit=true fresh=true age_secs=10 max_age_secs=1800 cached_at=\"2026-12-25 20:05:20 PT\" reason=hit_under_max_age"),
        "B run2 stdout:\n{}",
        stdout
    );
    let snap_b2 = Json::parse(&fs::read_to_string(&out_b2).unwrap()).unwrap();
    assert_eq!(s(&snap_b2, "cache.source"), "cache");
    assert!(b(&snap_b2, "cache.hit"));
    assert_eq!(i(&snap_b2, "collected_at_unix"), t + 20);

    // Config A again -> cache now holds B's identity, so A must miss and refresh.
    let out_a3 = tmp.join("a3.json");
    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_a_s,
        "--now",
        &(t + 40).to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out_a3.to_string_lossy(),
        "--summary",
    ]);
    assert!(ok, "A run3 stderr: {}", stderr);
    assert!(
        stdout.contains("CACHE source=live hit=false fresh=true age_secs=0 max_age_secs=1800 cached_at=\"2026-12-25 20:05:40 PT\" reason=refreshed_config_mismatch"),
        "A run3 stdout:\n{}",
        stdout
    );
    let snap_a3 = Json::parse(&fs::read_to_string(&out_a3).unwrap()).unwrap();
    assert_eq!(s(&snap_a3, "cache.source"), "live");
    assert!(!b(&snap_a3, "cache.hit"));

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn cli_unwritable_cache_reports_write_error_and_serves_live_snapshot() {
    let tmp = temp_root("cli-unwritable");
    let cfg = fixture_dir().join("config.json");
    let cfg_s = cfg.to_string_lossy().to_string();
    // A directory at the cache path makes the atomic rename fail on every OS.
    let cache = tmp.join("cache-is-a-directory");
    fs::create_dir_all(&cache).unwrap();
    let cache_s = cache.to_string_lossy().to_string();
    let out = tmp.join("out.json");
    let t = t0();

    let (ok, stdout, stderr) = run_cli(&[
        "--config",
        &cfg_s,
        "--now",
        &t.to_string(),
        "--status-cache",
        &cache_s,
        "--out",
        &out.to_string_lossy(),
        "--summary",
    ]);
    assert!(
        ok,
        "unwritable cache must not fail the run; stderr: {}",
        stderr
    );
    assert!(
        stderr.contains("status cache write error:"),
        "write-error diagnostic missing from stderr:\n{}",
        stderr
    );
    let diag = stderr
        .lines()
        .find(|l| l.contains("status cache write error:"))
        .unwrap();
    assert!(
        diag.len() > "status cache write error:".len() + 2,
        "diagnostic has no detail: {}",
        diag
    );
    // The live snapshot is still produced and served.
    assert!(
        stdout.contains("CACHE source=live hit=false fresh=true age_secs=0 max_age_secs=1800 cached_at=\"2026-12-25 20:05:00 PT\" reason=refreshed_cache_unreadable"),
        "live snapshot summary missing:\n{}",
        stdout
    );
    assert!(
        stdout.contains("PRS 2 "),
        "live snapshot data missing:\n{}",
        stdout
    );
    let snap = Json::parse(&fs::read_to_string(&out).unwrap()).unwrap();
    assert_eq!(s(&snap, "cache.source"), "live");
    assert!(!b(&snap, "cache.hit"));
    assert!(b(&snap, "cache.fresh"));
    assert_eq!(i(&snap, "collected_at_unix"), t);
    assert!(
        cache.is_dir(),
        "failed write must leave the destination untouched"
    );

    let _ = fs::remove_dir_all(&tmp);
}
