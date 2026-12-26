//! Parses coverage/checklist.tsv and renders CHECKLIST.md (single source of truth).

pub const REQUIRED_WATCHER_FIELDS: &[&str] = &[
    "PRs",
    "TO file",
    "devices",
    "router freshness",
    "cron list",
    "JOBS board flags",
    "GOALS",
    "manager results",
    "fleet refresh",
];

pub const REQUIRED_EXTRA_FIELDS: &[&str] = &[
    "wake note",
    "latest job results",
    "Claude limits",
    "OpenCode limits",
    "nudge inbox",
    "source presence",
];

pub const REQUIRED_TOP_LEVEL: &[&str] = &[
    "prs",
    "to",
    "devices",
    "router",
    "cron",
    "job_board",
    "goals",
    "orchestrator_results",
    "manager_results",
    "fleet_refresh",
    "latest_results",
    "wake_note",
    "limits",
    "nudges",
    "sources",
];

#[derive(Debug, Clone)]
pub struct Row {
    pub group: String,
    pub watcher_field: String,
    pub snapshot_path: String,
    pub collector_fn: String,
    pub source: String,
    pub notes: String,
}

pub fn parse_tsv(text: &str) -> Result<Vec<Row>, String> {
    let mut rows = Vec::new();
    for (i, line) in text.lines().enumerate() {
        let t = line.trim();
        if t.is_empty() || t.starts_with('#') {
            continue;
        }
        let parts: Vec<&str> = line.split('\t').map(|s| s.trim()).collect();
        if i == 0 && parts.first().map(|s| s.to_lowercase()) == Some("group".to_string()) {
            continue;
        }
        if parts.len() < 6 {
            return Err(format!("line {}: expected 6 tab-separated columns, got {}", i + 1, parts.len()));
        }
        rows.push(Row {
            group: parts[0].to_string(),
            watcher_field: parts[1].to_string(),
            snapshot_path: parts[2].to_string(),
            collector_fn: parts[3].to_string(),
            source: parts[4].to_string(),
            notes: parts[5].to_string(),
        });
    }
    Ok(rows)
}

pub fn render_markdown(rows: &[Row]) -> String {
    let mut out = String::new();
    out.push_str("# Wake collector coverage checklist\n\n");
    out.push_str("Machine-checked by `cargo test --offline --test checklist` (every snapshot path below must resolve in a real collected snapshot, every collector function must exist in `src/collect.rs`, and every required watcher field keyword must appear).\n\n");
    out.push_str("| Group | Watcher field | Snapshot path | Collector function | Source | Notes |\n");
    out.push_str("|---|---|---|---|---|---|\n");
    for r in rows {
        out.push_str(&format!(
            "| {} | {} | `{}` | `{}` | {} | {} |\n",
            r.group, r.watcher_field, r.snapshot_path, r.collector_fn, r.source, r.notes
        ));
    }
    out.push_str("\nRequired 15-min watcher fields: ");
    out.push_str(&REQUIRED_WATCHER_FIELDS.join(", "));
    out.push_str(".\n\nRequired extra wake fields: ");
    out.push_str(&REQUIRED_EXTRA_FIELDS.join(", "));
    out.push_str(".\n");
    out
}
