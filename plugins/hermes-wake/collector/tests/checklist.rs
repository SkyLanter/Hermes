use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use wake_collector::collect::{self};
use wake_collector::config::Config;
use wake_collector::coverage::{self, REQUIRED_EXTRA_FIELDS, REQUIRED_TOP_LEVEL, REQUIRED_WATCHER_FIELDS};
use wake_collector::json::Json;
use wake_collector::timept::unix_from_utc;

fn stage_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).to_path_buf()
}

fn resolve<'a>(v: &'a Json, path: &str) -> Option<&'a Json> {
    let mut cur = v;
    for seg in path.split('.') {
        cur = cur.get(seg)?;
    }
    Some(cur)
}

#[test]
fn checklist_every_row_resolves_and_function_exists() {
    let dir = stage_dir();
    let tsv = fs::read_to_string(dir.join("coverage").join("checklist.tsv")).unwrap();
    let rows = coverage::parse_tsv(&tsv).unwrap();
    assert!(rows.len() >= 20, "expected at least 20 checklist rows, got {}", rows.len());
    let collect_src = fs::read_to_string(dir.join("src").join("collect.rs")).unwrap();

    // Run a real collection on the bundled fixture.
    let cfg = Config::load(
        dir.join("tests")
            .join("fixtures")
            .join("full")
            .join("config.json")
            .to_str()
            .unwrap(),
    )
    .unwrap();
    let now = unix_from_utc(2026, 12, 26, 4, 5, 0); // 2026-12-25 20:05 PT
    let snap = collect::collect(&cfg, now);

    // Every required watcher keyword appears somewhere in the checklist.
    let all_text = rows
        .iter()
        .map(|r| format!("{} {} {} {} {}", r.group, r.watcher_field, r.snapshot_path, r.source, r.notes))
        .collect::<Vec<_>>()
        .join("\n")
        .to_lowercase();
    for kw in REQUIRED_WATCHER_FIELDS.iter().chain(REQUIRED_EXTRA_FIELDS.iter()) {
        assert!(
            all_text.contains(&kw.to_lowercase()),
            "checklist has no row for required field keyword: {}",
            kw
        );
    }

    let mut top_seen: BTreeSet<String> = BTreeSet::new();
    for r in &rows {
        assert!(
            collect_src.contains(&format!("fn {}(", r.collector_fn)),
            "collector function {} not found in src/collect.rs (row {})",
            r.collector_fn,
            r.watcher_field
        );
        let top = r.snapshot_path.split('.').next().unwrap_or("").to_string();
        assert!(
            REQUIRED_TOP_LEVEL.contains(&top.as_str()),
            "snapshot path {} has unknown top-level key {}",
            r.snapshot_path,
            top
        );
        top_seen.insert(top);
        assert!(
            resolve(&snap, &r.snapshot_path).is_some(),
            "checklist path {} ({}) does not resolve in a real collected snapshot",
            r.snapshot_path,
            r.watcher_field
        );
        assert!(!r.source.trim().is_empty(), "row {} has no source", r.watcher_field);
    }
    for key in REQUIRED_TOP_LEVEL {
        assert!(top_seen.contains(*key), "no checklist row maps to top-level key {}", key);
        assert!(snap.get(key).is_some(), "snapshot is missing top-level key {}", key);
    }

    // CHECKLIST.md is generated from the TSV and must be in sync.
    let md_expected = coverage::render_markdown(&rows);
    let md_on_disk = fs::read_to_string(dir.join("CHECKLIST.md")).unwrap();
    assert_eq!(md_on_disk, md_expected, "CHECKLIST.md is stale; run cargo run --bin gen-checklist");
}
