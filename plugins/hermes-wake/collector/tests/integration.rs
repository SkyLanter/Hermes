use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use wake_collector::collect::{self, canonical_json, changed_fields, summary_lines};
use wake_collector::config::Config;
use wake_collector::json::Json;
use wake_collector::timept::unix_from_utc;

// 2026-12-25 20:05:00 PT = 2026-12-26 04:05:00 UTC
fn fixture_now() -> i64 {
    unix_from_utc(2026, 12, 26, 4, 5, 0)
}

fn fixture_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests").join("fixtures").join("full")
}

fn fixture_cfg() -> Config {
    Config::load(fixture_dir().join("config.json").to_str().unwrap()).expect("fixture config")
}

fn temp_root(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("wake-collector-{}-{}", tag, std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn copy_dir(src: &Path, dst: &Path) {
    fs::create_dir_all(dst).unwrap();
    for ent in fs::read_dir(src).unwrap().flatten() {
        let p = ent.path();
        let target = dst.join(ent.file_name());
        if p.is_dir() {
            copy_dir(&p, &target);
        } else {
            fs::copy(&p, &target).unwrap();
        }
    }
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

fn fwd(p: &Path) -> String {
    p.to_string_lossy().replace('\\', "/")
}

fn write(path: &Path, content: &[u8]) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(path, content).unwrap();
}

#[test]
fn full_fixture_snapshot_covers_every_field() {
    let cfg = fixture_cfg();
    let snap = collect::collect(&cfg, fixture_now());
    assert_eq!(s(&snap, "schema"), "hermes-wake-snapshot/1");
    assert!(!s(&snap, "host").is_empty());
    assert_eq!(s(&snap, "stable_hash").len(), 64);
    assert_eq!(s(&snap, "collected_at_pt"), "2026-12-25 20:05:00 PT");

    // PRs sorted by repo then number
    assert!(b(&snap, "prs.present"));
    assert_eq!(i(&snap, "prs.count"), 2);
    let prs = g(&snap, "prs.items").unwrap().as_arr().unwrap();
    assert_eq!(prs[0].get("number").unwrap().as_i64().unwrap(), 17);
    assert_eq!(prs[0].get("is_draft").unwrap().as_bool().unwrap(), true);
    assert_eq!(prs[1].get("number").unwrap().as_i64().unwrap(), 42);
    assert_eq!(prs[1].get("is_draft").unwrap().as_bool().unwrap(), false);

    // TO file via second candidate path
    assert!(b(&snap, "to.present"));
    assert_eq!(i(&snap, "to.bytes"), 26);
    assert_eq!(i(&snap, "to.lines"), 2);
    assert_eq!(s(&snap, "to.last_line"), "latest work done");

    // devices
    assert!(b(&snap, "devices.present"));
    assert_eq!(i(&snap, "devices.count"), 4);
    assert_eq!(s(&snap, "devices.age_bucket"), "fresh");
    let devs = g(&snap, "devices.devices").unwrap().as_arr().unwrap();
    assert_eq!(devs[0].get("name").unwrap().as_str().unwrap(), "nuc");
    assert_eq!(devs[0].get("online").unwrap().as_bool().unwrap(), false);
    assert_eq!(devs[1].get("name").unwrap().as_str().unwrap(), "nuc2");
    assert_eq!(devs[1].get("ram_pct").unwrap().as_str().unwrap(), "66.8");
    assert_eq!(devs[3].get("name").unwrap().as_str().unwrap(), "scar");
    assert_eq!(devs[3].get("online").unwrap().as_bool().unwrap(), true);

    // router + heartbeats
    assert!(b(&snap, "router.present"));
    assert_eq!(i(&snap, "router.queued"), 1);
    assert_eq!(i(&snap, "router.queued_jobs_count"), 1);
    assert_eq!(i(&snap, "router.waiting_long"), 0);
    assert_eq!(s(&snap, "router.heartbeat.age_bucket"), "fresh");
    assert_eq!(s(&snap, "router.status_file.age_bucket"), "fresh");
    assert!(b(&snap, "router.heartbeat.present"));
    assert!(b(&snap, "router.router_running"));
    assert_eq!(g(&snap, "router.errors").unwrap().as_arr().unwrap().len(), 0);

    // cron
    assert!(b(&snap, "cron.present"));
    assert_eq!(i(&snap, "cron.count"), 2);
    assert_eq!(i(&snap, "cron.enabled_count"), 1);
    let cron = g(&snap, "cron.items").unwrap().as_arr().unwrap();
    assert_eq!(cron[0].get("id").unwrap().as_str().unwrap(), "aaa0001");
    assert_eq!(cron[1].get("id").unwrap().as_str().unwrap(), "bbb8c5b9cc47");
    assert_eq!(cron[1].get("deliver").unwrap().as_str().unwrap(), "local");

    // job board + flags
    assert!(b(&snap, "job_board.present"));
    assert_eq!(i(&snap, "job_board.rows_count"), 4);
    assert_eq!(i(&snap, "job_board.flags_count"), 5);
    let flags = g(&snap, "job_board.flags").unwrap().as_arr().unwrap();
    let mut got: Vec<String> = flags
        .iter()
        .map(|f| {
            format!(
                "{}:{}",
                f.get("row_id").unwrap().as_str().unwrap(),
                f.get("flag").unwrap().as_str().unwrap()
            )
        })
        .collect();
    got.sort();
    assert_eq!(
        got,
        vec![
            "J-2:check_due",
            "J-2:overdue",
            "J-2:stale",
            "J-3:blocked_without_next_step",
            "J-4:malformed_row"
        ]
    );
    let rows = g(&snap, "job_board.rows").unwrap().as_arr().unwrap();
    let j1 = rows.iter().find(|r| r.get("id").unwrap().as_str() == Some("J-1")).unwrap();
    assert_eq!(j1.get("closed").unwrap().as_bool().unwrap(), true);
    assert_eq!(j1.get("flags").unwrap().as_arr().unwrap().len(), 0);

    // goals
    assert!(b(&snap, "goals.present"));
    assert_eq!(i(&snap, "goals.items_count"), 3);
    assert!(i(&snap, "goals.bytes") > 0);

    // manager results + alias
    assert!(b(&snap, "orchestrator_results.present"));
    assert_eq!(i(&snap, "orchestrator_results.count"), 2);
    let mgr = g(&snap, "orchestrator_results.items").unwrap().as_arr().unwrap();
    assert_eq!(mgr[0].get("id").unwrap().as_str().unwrap(), "W-20261225-1");
    assert_eq!(mgr[0].get("verdict").unwrap().as_str().unwrap(), "PASS");
    assert_eq!(mgr[1].get("verdict").unwrap().as_str().unwrap(), "FAIL: broken test");
    assert_eq!(
        canonical_json(g(&snap, "orchestrator_results").unwrap()),
        canonical_json(g(&snap, "manager_results").unwrap())
    );

    // fleet refresh
    assert!(b(&snap, "fleet_refresh.present"));
    assert_eq!(s(&snap, "fleet_refresh.updated_text"), "2026-12-25 20:00 PT (auto, refreshed every 15 minutes by the proactive watch)");
    assert_eq!(s(&snap, "fleet_refresh.updated_age_bucket"), "fresh");
    assert_eq!(g(&snap, "fleet_refresh.bots").unwrap().as_arr().unwrap().len(), 2);
    assert_eq!(g(&snap, "fleet_refresh.schedules").unwrap().as_arr().unwrap().len(), 2);
    assert!(s(&snap, "fleet_refresh.router_line").contains("queued 1"));

    // latest results
    assert!(b(&snap, "latest_results.present"));
    assert_eq!(i(&snap, "latest_results.count_total"), 2);
    assert_eq!(g(&snap, "latest_results.items").unwrap().as_arr().unwrap().len(), 2);
    assert!(!s(&snap, "latest_results.newest_job").is_empty());

    // wake note
    assert!(b(&snap, "wake_note.present"));
    assert!(b(&snap, "wake_note.has_priorities"));
    assert!(b(&snap, "wake_note.has_tasks"));
    assert!(b(&snap, "wake_note.has_background_qol"));
    assert!(b(&snap, "wake_note.has_last_session_notes"));
    assert_eq!(i(&snap, "wake_note.checkbox_count"), 2);
    assert_eq!(i(&snap, "wake_note.tasks_bullet_count"), 1);
    assert!(!b(&snap, "wake_note.corrupt_utf8"));

    // limits
    assert!(b(&snap, "limits.claude.present"));
    assert_eq!(s(&snap, "limits.claude.five_hour_used"), "12.5");
    assert_eq!(s(&snap, "limits.claude.seven_day_used"), "25.4");
    assert_eq!(s(&snap, "limits.claude.source"), "live");
    assert!(b(&snap, "limits.opencode.present"));
    assert!(s(&snap, "limits.opencode.excerpt").contains("30%"));

    // nudges
    assert!(b(&snap, "nudges.inbox_present"));
    assert_eq!(i(&snap, "nudges.inbox_count"), 1);
    assert_eq!(s(&snap, "nudges.inbox_latest"), "handoff-1.json");

    // sources: 15 entries, all present in the full fixture
    let sources = g(&snap, "sources").unwrap().as_arr().unwrap();
    assert_eq!(sources.len(), 15);
    for src in sources {
        assert_eq!(
            src.get("present").unwrap().as_bool().unwrap(),
            true,
            "source not present in full fixture: {:?}",
            src.get("name")
        );
    }

    // summary lines
    let lines = summary_lines(&snap).join("\n");
    assert!(lines.contains("PRS 2 #17:OPEN:draft,#42:OPEN:ready"), "{}", lines);
    assert!(lines.contains("TO bytes=26 lines=2 present=true"), "{}", lines);
    assert!(lines.contains("ROUTER queued=1 heartbeat=fresh status=fresh running=true"), "{}", lines);
    assert!(lines.contains("CRON count=2 enabled=1"), "{}", lines);
    assert!(lines.contains("JOBS rows=4 flags=5"), "{}", lines);
    assert!(lines.contains("MGR entries=2"), "{}", lines);
    assert!(lines.contains("WAKE present=true sections=4"), "{}", lines);
    assert!(lines.contains("LIMITS claude_5h=12.5 opencode=true"), "{}", lines);
}

#[test]
fn deterministic_for_same_now_and_stable_across_seconds() {
    let cfg = fixture_cfg();
    let now = fixture_now();
    let a = collect::collect(&cfg, now);
    let b2 = collect::collect(&cfg, now);
    assert_eq!(a.to_pretty(), b2.to_pretty());
    let c = collect::collect(&cfg, now + 5);
    assert_eq!(s(&a, "stable_hash"), s(&c, "stable_hash"));
    assert_ne!(s(&a, "collected_at_pt"), s(&c, "collected_at_pt"));
    assert!(changed_fields(&a, &c).is_empty());
}

#[test]
fn change_detection_reports_only_changed_field() {
    let tmp = temp_root("change");
    let copy = tmp.join("fixture");
    copy_dir(&fixture_dir(), &copy);
    let cfg = Config::load(copy.join("config.json").to_str().unwrap()).unwrap();
    let now = fixture_now();
    let before = collect::collect(&cfg, now);
    let goals = copy.join("hermes_home").join("GOALS.md");
    let mut text = fs::read_to_string(&goals).unwrap();
    text.push_str("- Goal 4: new goal\n");
    fs::write(&goals, text).unwrap();
    let after = collect::collect(&cfg, now);
    assert_ne!(s(&before, "stable_hash"), s(&after, "stable_hash"));
    assert_eq!(changed_fields(&before, &after), vec!["goals".to_string()]);
    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn missing_sources_are_reported_not_fatal() {
    let tmp = temp_root("missing");
    let cfg_path = tmp.join("config.json");
    let body = format!(
        r#"{{
  "hermes_home": "{t}/hh",
  "vault": "{t}/vault",
  "device_status": "{t}/no-status.json",
  "router_heartbeat": "{t}/no-hb.json",
  "orchestrator_results": "{t}/no-results.md",
  "orchestrator_inbox": "{t}/no-inbox",
  "cron_jobs": "{t}/no-jobs.json",
  "fleet_md": "{t}/no-fleet.md",
  "results_dir": "{t}/no-results-dir",
  "to_file": "{t}/no-to.md",
  "goals_files": ["{t}/no-goals.md"],
  "limits_claude": ["{t}/no-limit.txt"],
  "limits_opencode": ["{t}/no-opencode.txt"],
  "pr_repos": [],
  "allow_network": false
}}"#,
        t = fwd(&tmp)
    );
    fs::write(&cfg_path, body).unwrap();
    let cfg = Config::load(cfg_path.to_str().unwrap()).unwrap();
    let snap = collect::collect(&cfg, fixture_now());
    assert_eq!(s(&snap, "schema"), "hermes-wake-snapshot/1");
    assert_eq!(s(&snap, "stable_hash").len(), 64);
    // prs has no repos configured -> succeeds with zero items
    assert!(b(&snap, "prs.present"));
    assert_eq!(i(&snap, "prs.count"), 0);
    for path in [
        "to.present",
        "devices.present",
        "router.present",
        "cron.present",
        "job_board.present",
        "goals.present",
        "orchestrator_results.present",
        "manager_results.present",
        "fleet_refresh.present",
        "latest_results.present",
        "wake_note.present",
        "limits.claude.present",
        "limits.opencode.present",
        "nudges.inbox_present",
    ] {
        assert_eq!(b(&snap, path), false, "expected missing {}", path);
    }
    // Every top-level field must still exist so the wake filter never sees a hole.
    for key in [
        "schema", "collected_at_pt", "collected_at_unix", "host", "stable_hash", "prs", "to",
        "devices", "router", "cron", "job_board", "goals", "orchestrator_results",
        "manager_results", "fleet_refresh", "latest_results", "wake_note", "limits", "nudges",
        "sources",
    ] {
        assert!(snap.get(key).is_some(), "missing top-level key {}", key);
    }
    let sources = g(&snap, "sources").unwrap().as_arr().unwrap();
    assert_eq!(sources.len(), 15);
    let present_count = sources
        .iter()
        .filter(|x| x.get("present").unwrap().as_bool().unwrap())
        .count();
    assert_eq!(present_count, 1); // only prs (empty repo list)
    // Serializes cleanly.
    assert!(Json::parse(&snap.to_pretty()).is_ok());
    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn corrupt_sources_and_notes_are_survived() {
    let tmp = temp_root("corrupt");
    write(&tmp.join("status.json"), b"{not json");
    write(&tmp.join("hb.json"), b"nope");
    write(&tmp.join("cron.json"), b"[[[");
    write(&tmp.join("JOBS.md"), b"| only | two |\n|---|---|\n");
    write(&tmp.join("FLEET.md"), &[0xff, 0xfe, 0x00, b'#']);
    write(&tmp.join("wake-note.md"), &[0xff, 0xfe, 0x00, 0x41, 0x80, 0x81]);
    write(&tmp.join("prs.json"), b"{broken");
    write(&tmp.join("results.md"), b"## orphan\nVerdict:\n");
    write(&tmp.join("results-dir").join("20261225-bad").join("result.md"), &[0xff, 0x00, b'V']);
    let cfg_path = tmp.join("config.json");
    let body = format!(
        r#"{{
  "hermes_home": "{t}/hh",
  "vault": "{t}/vault",
  "device_status": "{t}/status.json",
  "router_heartbeat": "{t}/hb.json",
  "orchestrator_results": "{t}/results.md",
  "orchestrator_inbox": "{t}/inbox",
  "cron_jobs": "{t}/cron.json",
  "fleet_md": "{t}/FLEET.md",
  "results_dir": "{t}/results-dir",
  "jobs_md": "{t}/JOBS.md",
  "wake_note": "{t}/wake-note.md",
  "to_file": "{t}/missing-to.md",
  "goals_files": ["{t}/missing-goals.md"],
  "limits_claude": ["{t}/missing-limit.txt"],
  "limits_opencode": ["{t}/missing-opencode.txt"],
  "pr_json_file": "{t}/prs.json",
  "allow_network": false
}}"#,
        t = fwd(&tmp)
    );
    fs::write(&cfg_path, body).unwrap();
    let cfg = Config::load(cfg_path.to_str().unwrap()).unwrap();
    let snap = collect::collect(&cfg, fixture_now());
    assert_eq!(s(&snap, "schema"), "hermes-wake-snapshot/1");

    assert!(!b(&snap, "prs.present"));
    assert_eq!(g(&snap, "prs.errors").unwrap().as_arr().unwrap().len(), 1);

    assert!(!b(&snap, "devices.present"));
    assert!(s(&snap, "devices.error").contains("corrupt json"));
    assert_eq!(i(&snap, "devices.count"), 0);

    assert!(!b(&snap, "router.present"));
    assert!(!b(&snap, "router.heartbeat.present"));
    assert!(s(&snap, "router.heartbeat.error").contains("corrupt json"));
    assert_eq!(g(&snap, "router.errors").unwrap().as_arr().unwrap().len(), 2);

    assert!(!b(&snap, "cron.present"));
    assert!(s(&snap, "cron.error").contains("corrupt json"));
    assert_eq!(i(&snap, "cron.count"), 0);

    // JOBS.md with a header but no usable rows is still parsed safely.
    assert!(b(&snap, "job_board.present"));
    assert_eq!(i(&snap, "job_board.rows_count"), 0);

    // FLEET.md lossy-decoded, no crash, no Updated line.
    assert!(b(&snap, "fleet_refresh.present"));
    assert_eq!(s(&snap, "fleet_refresh.updated_age_bucket"), "missing");

    // orchestrator results with an empty heading entry does not crash.
    assert!(b(&snap, "orchestrator_results.present"));
    assert_eq!(i(&snap, "orchestrator_results.total_entries"), 1);

    // latest results survive a binary result.md (verdict null).
    assert!(b(&snap, "latest_results.present"));
    assert_eq!(i(&snap, "latest_results.count_total"), 1);
    let lr = g(&snap, "latest_results.items").unwrap().as_arr().unwrap();
    assert!(lr[0].get("verdict").unwrap() == &Json::Null);

    // wake note present, lossy decoded, no section claimed.
    assert!(b(&snap, "wake_note.present"));
    assert!(b(&snap, "wake_note.corrupt_utf8"));
    assert!(!b(&snap, "wake_note.has_priorities"));
    assert!(!b(&snap, "wake_note.has_tasks"));
    assert!(!b(&snap, "wake_note.has_background_qol"));
    assert!(!b(&snap, "wake_note.has_last_session_notes"));

    assert!(Json::parse(&snap.to_pretty()).is_ok());
    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn quiet_noise_does_not_move_the_hash_but_real_changes_do() {
    let tmp = temp_root("noise");
    let copy = tmp.join("fixture");
    copy_dir(&fixture_dir(), &copy);
    let cfg = Config::load(copy.join("config.json").to_str().unwrap()).unwrap();
    let now = fixture_now();
    let base = collect::collect(&cfg, now);

    // 1. Heartbeat per-second numbers, RAM and job count change: not a real change.
    let hb = copy.join("router").join("heartbeat.json");
    fs::write(
        &hb,
        format!(
            "{{\"busy_app\": false, \"unreal_or_blender_running\": false, \"at\": {}.25, \"pid\": 1234, \"ram\": 55.5, \"running\": 7}}\n",
            1798257600 + 4
        ),
    )
    .unwrap();
    // 2. Device RAM/jobs detail changes and the status timestamp rolls: not a real change.
    let st = copy.join("router").join("device-router-status.json");
    let st_text = fs::read_to_string(&st).unwrap()
        .replace("64.7% RAM, 2 jobs", "71.1% RAM, 1 jobs")
        .replace("2026-12-25 20:00:00", "2026-12-25 20:04:00")
        .replace("\"queued\": 1", "\"queued\": 1");
    fs::write(&st, st_text).unwrap();
    // 3. Claude limit read timestamp rolls with the same used numbers.
    let lim = copy.join("vault").join("Hermes").join("Memory").join("live").join("claude-limit-nuc1.txt");
    let lim_text = fs::read_to_string(&lim).unwrap().replace("2026-12-25T20:00:00-08:00", "2026-12-25T20:04:00-08:00");
    fs::write(&lim, lim_text).unwrap();
    // 4. FLEET.md refresh rewrites only the Updated timestamp.
    let fleet = copy.join("hermes_home").join("memories").join("FLEET.md");
    let fleet_text = fs::read_to_string(&fleet).unwrap().replace("Updated: 2026-12-25 20:00 PT", "Updated: 2026-12-25 20:04 PT");
    fs::write(&fleet, fleet_text).unwrap();

    let noise = collect::collect(&cfg, now);
    assert_eq!(
        s(&base, "stable_hash"),
        s(&noise, "stable_hash"),
        "quiet noise moved the stable hash"
    );
    assert!(changed_fields(&base, &noise).is_empty());

    // 5. A device going offline IS a real change.
    let st2 = fs::read_to_string(&st).unwrap().replace("\"nuc\": \"offline\"", "\"nuc\": \"61.2% RAM, 0 jobs\"");
    // fixture already has nuc offline, so flip it the other way: make nuc2 offline
    let st2 = st2.replace("\"nuc2\": \"66.8% RAM, 3 jobs\"", "\"nuc2\": \"offline\"");
    fs::write(&st, st2).unwrap();
    let dev_changed = collect::collect(&cfg, now);
    assert_ne!(s(&base, "stable_hash"), s(&dev_changed, "stable_hash"));
    assert_eq!(changed_fields(&base, &dev_changed), vec!["devices".to_string()]);

    // 6. A real FLEET.md bot change IS a real change.
    let fleet2 = fs::read_to_string(&fleet).unwrap().replace("online, 76.2% RAM, 0 jobs", "offline, 0 jobs");
    fs::write(&fleet, fleet2).unwrap();
    let fleet_changed = collect::collect(&cfg, now);
    assert!(changed_fields(&dev_changed, &fleet_changed).contains(&"fleet_refresh".to_string()));
    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn cli_end_to_end_summary_out_and_compare() {
    let tmp = temp_root("cli");
    let out = tmp.join("snapshot.json");
    let bin = env!("CARGO_BIN_EXE_wake-collector");
    let cfg = fixture_dir().join("config.json");
    let output = Command::new(bin)
        .arg("--config")
        .arg(&cfg)
        .arg("--now")
        .arg(fixture_now().to_string())
        .arg("--out")
        .arg(&out)
        .arg("--summary")
        .output()
        .expect("run wake-collector");
    assert!(output.status.success(), "stderr: {}", String::from_utf8_lossy(&output.stderr));
    let stdout = String::from_utf8_lossy(&output.stdout).to_string();
    for needle in [
        "PRS 2 ",
        "TO bytes=26",
        "DEV nuc=off",
        "ROUTER queued=1",
        "CRON count=2 enabled=1",
        "JOBS rows=4 flags=5",
        "GOALS bytes=",
        "MGR entries=2",
        "FLEET updated=",
        "RESULTS count=2",
        "WAKE present=true sections=4",
        "LIMITS claude_5h=12.5 opencode=true",
        "HASH ",
    ] {
        assert!(stdout.contains(needle), "summary missing {} in:\n{}", needle, stdout);
    }
    let written = fs::read_to_string(&out).unwrap();
    let parsed = Json::parse(&written).unwrap();
    assert_eq!(s(&parsed, "schema"), "hermes-wake-snapshot/1");
    assert!(written.contains("\"stable_hash\""));

    // compare unchanged
    let cmp = Command::new(bin)
        .arg("--config")
        .arg(&cfg)
        .arg("--now")
        .arg(fixture_now().to_string())
        .arg("--compare")
        .arg(&out)
        .arg("--quiet")
        .output()
        .unwrap();
    assert!(cmp.status.success());
    let c_out = String::from_utf8_lossy(&cmp.stdout).to_string();
    assert!(c_out.starts_with("UNCHANGED"), "got: {}", c_out);

    // compare changed on a word that is part of the old collected_at timestamp
    let cmp2 = Command::new(bin)
        .arg("--config")
        .arg(&cfg)
        .arg("--now")
        .arg((fixture_now() + 30).to_string())
        .arg("--compare")
        .arg(&out)
        .arg("--quiet")
        .output()
        .unwrap();
    let c2 = String::from_utf8_lossy(&cmp2.stdout).to_string();
    assert!(c2.starts_with("UNCHANGED"), "seconds-only shift must stay unchanged: {}", c2);
    let _ = fs::remove_dir_all(&tmp);
}
