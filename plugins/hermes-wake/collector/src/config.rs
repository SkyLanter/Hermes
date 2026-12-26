//! Host-agnostic collector config: sane defaults for the Hermes fleet, overridable
//! from a JSON file (--config) so the same binary runs on any host.

use crate::json::Json;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct Config {
    pub hermes_home: String,
    pub vault: String,
    pub jobs_md: String,
    pub to_files: Vec<String>,
    pub goals_files: Vec<String>,
    pub device_status: String,
    pub router_heartbeat: String,
    pub orchestrator_results: Vec<String>,
    pub orchestrator_inbox: Vec<String>,
    pub cron_jobs: Vec<String>,
    pub fleet_md: Vec<String>,
    pub wake_note: String,
    pub results_dir: String,
    pub limits_claude: Vec<String>,
    pub limits_opencode: Vec<String>,
    pub pr_repos: Vec<String>,
    pub pr_json_file: Option<String>,
    pub gh_bin: String,
    pub latest_results_max: usize,
    pub router_fresh_secs: i64,
    pub router_aging_secs: i64,
    pub fleet_fresh_secs: i64,
    pub fleet_aging_secs: i64,
    pub limits_fresh_secs: i64,
    pub limits_aging_secs: i64,
    pub allow_network: bool,
}

pub fn norm_path(p: &Path) -> String {
    let s = p.to_string_lossy().replace('\\', "/");
    s.strip_prefix("//?/").map(|x| x.to_string()).unwrap_or(s)
}

fn resolve(base: Option<&Path>, p: &str) -> String {
    let pb = PathBuf::from(p);
    let joined = if pb.is_absolute() {
        pb
    } else if let Some(b) = base {
        b.join(pb)
    } else {
        pb
    };
    let norm = norm_path(&joined);
    // Collapse a trailing "/." or "/./" produced by joining
    norm.trim_end_matches("/.").to_string()
}

fn strs_from(j: &Json) -> Option<Vec<String>> {
    match j {
        Json::Str(s) => Some(vec![s.clone()]),
        Json::Arr(a) => {
            let mut v = Vec::new();
            for item in a {
                if let Some(s) = item.as_str() {
                    v.push(s.to_string());
                }
            }
            Some(v)
        }
        _ => None,
    }
}

impl Config {
    pub fn defaults() -> Config {
        let hermes_home = std::env::var("HERMES_HOME")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| "C:/hermes/home".to_string())
            .replace('\\', "/");
        let vault = "C:/Users/skyla/Documents/HermesVault".to_string();
        let mut c = Config {
            hermes_home: hermes_home.clone(),
            vault: vault.clone(),
            jobs_md: format!("{}/Hermes/JOBS.md", vault),
            to_files: vec![],
            goals_files: vec![],
            device_status: "C:/AI/shared/jobs/device-router-status.json".to_string(),
            router_heartbeat: "C:/AI/device-router/heartbeat.json".to_string(),
            orchestrator_results: vec![],
            orchestrator_inbox: vec![],
            cron_jobs: vec![],
            fleet_md: vec![],
            wake_note: format!("{}/03-NOTES/HERMES-WAKE-NOTE.md", vault),
            results_dir: "C:/AI/shared/jobs".to_string(),
            limits_claude: vec![],
            limits_opencode: vec![],
            pr_repos: vec!["SkyLanter/slime-mold".to_string()],
            pr_json_file: None,
            gh_bin: "gh".to_string(),
            latest_results_max: 5,
            router_fresh_secs: 600,
            router_aging_secs: 1800,
            fleet_fresh_secs: 3600,
            fleet_aging_secs: 21600,
            limits_fresh_secs: 600,
            limits_aging_secs: 3600,
            allow_network: true,
        };
        c.rebuild_derived();
        c
    }

    fn rebuild_derived(&mut self) {
        let hh = self.hermes_home.clone();
        let vault = self.vault.clone();
        if self.to_files.is_empty() {
            self.to_files = vec![
                "C:/AI/slime-mold/mold-polish/TO-HERMES.md".to_string(),
                format!("{}/00-INBOX/TO-HERMES.md", vault),
            ];
        }
        if self.goals_files.is_empty() {
            self.goals_files = vec![
                format!("{}/GOALS.md", hh),
                "C:/hermes/home/GOALS.md".to_string(),
                format!("{}/GOALS.md", vault),
            ];
        }
        if self.orchestrator_results.is_empty() {
            self.orchestrator_results = vec![
                "C:/AI/orchestrator-home/orchestrator/RESULTS-FOR-HERMES.md".to_string(),
                "C:/AI/orchestrator/RESULTS-FOR-HERMES.md".to_string(),
            ];
        }
        if self.orchestrator_inbox.is_empty() {
            self.orchestrator_inbox = vec![
                "C:/AI/orchestrator-home/orchestrator/inbox".to_string(),
                "C:/AI/orchestrator/inbox".to_string(),
            ];
        }
        if self.cron_jobs.is_empty() {
            self.cron_jobs = vec![
                format!("{}/cron/jobs.json", hh),
                "C:/hermes/home/cron/jobs.json".to_string(),
            ];
        }
        if self.fleet_md.is_empty() {
            self.fleet_md = vec![
                format!("{}/memories/FLEET.md", hh),
                "C:/hermes/home/memories/FLEET.md".to_string(),
                format!("{}/Hermes/Memory/live/FLEET.md", vault),
            ];
        }
        if self.limits_claude.is_empty() {
            self.limits_claude = vec![
                format!("{}/Hermes/Memory/live/claude-limit-nuc1.txt", vault),
                format!("{}/cache/claude-limit-nuc1.txt", hh),
            ];
        }
        if self.limits_opencode.is_empty() {
            self.limits_opencode = vec![
                format!("{}/cache/opencode-limit.txt", hh),
                "C:/AI/shared/opencode-limit.txt".to_string(),
            ];
        }
    }

    pub fn load(path: &str) -> Result<Config, String> {
        let raw = std::fs::read(path).map_err(|e| format!("cannot read config {}: {}", path, e))?;
        let text = String::from_utf8_lossy(&raw).to_string();
        let j = Json::parse(&text).map_err(|e| format!("config is not valid JSON: {}", e))?;
        let base = Path::new(path).parent().map(|p| p.to_path_buf());
        let base = base.as_deref();
        let mut c = Config::defaults();
        // Base dirs first so derived lists use overrides.
        if let Some(s) = j.get("hermes_home").and_then(|v| v.as_str()) {
            c.hermes_home = resolve(base, s);
            c.to_files.clear();
            c.goals_files.clear();
            c.cron_jobs.clear();
            c.fleet_md.clear();
            c.limits_claude.clear();
            c.limits_opencode.clear();
        }
        if let Some(s) = j.get("vault").and_then(|v| v.as_str()) {
            c.vault = resolve(base, s);
            c.jobs_md = format!("{}/Hermes/JOBS.md", c.vault);
            c.wake_note = format!("{}/03-NOTES/HERMES-WAKE-NOTE.md", c.vault);
            c.to_files.clear();
            c.goals_files.clear();
            c.fleet_md.clear();
            c.limits_claude.clear();
        }
        c.rebuild_derived();
        if let Some(s) = j.get("jobs_md").and_then(|v| v.as_str()) {
            c.jobs_md = resolve(base, s);
        }
        if let Some(v) = j.get("to_file").or_else(|| j.get("to_files")) {
            if let Some(list) = strs_from(v) {
                c.to_files = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(v) = j.get("goals_files").or_else(|| j.get("goals_file")) {
            if let Some(list) = strs_from(v) {
                c.goals_files = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(s) = j.get("device_status").and_then(|v| v.as_str()) {
            c.device_status = resolve(base, s);
        }
        if let Some(s) = j.get("router_heartbeat").and_then(|v| v.as_str()) {
            c.router_heartbeat = resolve(base, s);
        }
        if let Some(v) = j.get("orchestrator_results").or_else(|| j.get("manager_results")) {
            if let Some(list) = strs_from(v) {
                c.orchestrator_results = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(v) = j.get("orchestrator_inbox") {
            if let Some(list) = strs_from(v) {
                c.orchestrator_inbox = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(v) = j.get("cron_jobs") {
            if let Some(list) = strs_from(v) {
                c.cron_jobs = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(v) = j.get("fleet_md").or_else(|| j.get("fleet_file")) {
            if let Some(list) = strs_from(v) {
                c.fleet_md = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(s) = j.get("wake_note").and_then(|v| v.as_str()) {
            c.wake_note = resolve(base, s);
        }
        if let Some(s) = j.get("results_dir").and_then(|v| v.as_str()) {
            c.results_dir = resolve(base, s);
        }
        if let Some(v) = j.get("limits_claude") {
            if let Some(list) = strs_from(v) {
                c.limits_claude = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(v) = j.get("limits_opencode") {
            if let Some(list) = strs_from(v) {
                c.limits_opencode = list.iter().map(|s| resolve(base, s)).collect();
            }
        }
        if let Some(v) = j.get("pr_repos") {
            if let Some(list) = strs_from(v) {
                c.pr_repos = list;
            }
        }
        if let Some(s) = j.get("pr_json_file").and_then(|v| v.as_str()) {
            c.pr_json_file = Some(resolve(base, s));
        }
        if let Some(s) = j.get("gh_bin").and_then(|v| v.as_str()) {
            c.gh_bin = s.to_string();
        }
        if let Some(n) = j.get("latest_results_max").and_then(|v| v.as_i64()) {
            c.latest_results_max = n.max(0) as usize;
        }
        if let Some(n) = j.get("router_fresh_secs").and_then(|v| v.as_i64()) {
            c.router_fresh_secs = n;
        }
        if let Some(n) = j.get("router_aging_secs").and_then(|v| v.as_i64()) {
            c.router_aging_secs = n;
        }
        if let Some(n) = j.get("fleet_fresh_secs").and_then(|v| v.as_i64()) {
            c.fleet_fresh_secs = n;
        }
        if let Some(n) = j.get("fleet_aging_secs").and_then(|v| v.as_i64()) {
            c.fleet_aging_secs = n;
        }
        if let Some(n) = j.get("limits_fresh_secs").and_then(|v| v.as_i64()) {
            c.limits_fresh_secs = n;
        }
        if let Some(n) = j.get("limits_aging_secs").and_then(|v| v.as_i64()) {
            c.limits_aging_secs = n;
        }
        if let Some(b) = j.get("allow_network").and_then(|v| v.as_bool()) {
            c.allow_network = b;
        }
        Ok(c)
    }
}
