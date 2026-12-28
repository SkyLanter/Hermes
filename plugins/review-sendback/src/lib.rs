//! Automatic send-back loop for failed or conflicting reviews.
//!
//! The chain is Fix -> DeepSeek 1214 review -> Sonnet 5.6 review -> Merge.
//! A FAIL from either reviewer, or a merge conflict, moves the piece back to Fix
//! with a SendBack record. When the fixer pushes a new head SHA the piece
//! re-enters the chain at DeepSeek 1214. Nothing waits for a human.

use std::fmt;

/// Stage of a piece in the review chain.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stage {
    Fix,
    DeepSeekReview,
    SonnetReview,
    Merge,
    Merged,
}

/// The two reviewers, in order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reviewer {
    DeepSeek1214,
    Sonnet56,
}

impl fmt::Display for Reviewer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Reviewer::DeepSeek1214 => write!(f, "DeepSeek 1214"),
            Reviewer::Sonnet56 => write!(f, "Sonnet 5.6"),
        }
    }
}

/// Outcome of a merge attempt.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MergeOutcome {
    Merged,
    Conflict,
}

/// Why a piece was sent back to Fix.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SendBackReason {
    ReviewFail(Reviewer),
    MergeConflict,
}

/// Record handed to the fix stage.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SendBack {
    pub reason: SendBackReason,
    pub sha: String,
    /// 1-based count of send-backs for this chain.
    pub round: u32,
}

/// Events the chain can receive from outside.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Event {
    FixPushed { sha: String },
    DeepSeek { sha: String, passed: bool },
    Sonnet { sha: String, passed: bool },
    Merge { sha: String, outcome: MergeOutcome },
}

/// What the caller must do (or what the chain just decided) after an event.
/// A piece is in the Fix stage when and only when the last action was SentBack
/// (or the chain is new); see Chain::stage().
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    /// Waiting on the named reviewer for this head SHA.
    WaitForReview(Reviewer, String),
    /// Both reviews passed on this head SHA; a merge attempt may run.
    WaitForMerge(String),
    /// Piece moved back to Fix because of this send-back. Never a merge.
    SentBack(SendBack),
    /// Merge succeeded on this SHA.
    Merged(String),
    /// Stale SHA, wrong stage, or out-of-order event. No state change.
    Ignored(String),
}

/// The send-back state machine for one piece.
#[derive(Debug, Clone)]
pub struct Chain {
    stage: Stage,
    head_sha: Option<String>,
    deepseek_sha: Option<String>,
    sonnet_sha: Option<String>,
    round: u32,
    last_sendback: Option<SendBack>,
    ignored: u32,
}

impl Chain {
    /// A new chain starts at Fix with no head SHA.
    pub fn new() -> Self {
        Chain {
            stage: Stage::Fix,
            head_sha: None,
            deepseek_sha: None,
            sonnet_sha: None,
            round: 0,
            last_sendback: None,
            ignored: 0,
        }
    }

    pub fn stage(&self) -> Stage {
        self.stage
    }

    pub fn head_sha(&self) -> Option<&str> {
        self.head_sha.as_deref()
    }

    pub fn round(&self) -> u32 {
        self.round
    }

    pub fn last_sendback(&self) -> Option<&SendBack> {
        self.last_sendback.as_ref()
    }

    pub fn ignored_count(&self) -> u32 {
        self.ignored
    }

    fn ignore(&mut self, why: &str) -> Action {
        self.ignored += 1;
        Action::Ignored(why.to_string())
    }

    fn send_back(&mut self, reason: SendBackReason, sha: &str) -> Action {
        self.round += 1;
        self.stage = Stage::Fix;
        self.deepseek_sha = None;
        self.sonnet_sha = None;
        let record = SendBack {
            reason,
            sha: sha.to_string(),
            round: self.round,
        };
        self.last_sendback = Some(record.clone());
        Action::SentBack(record)
    }

    /// Apply one event and get the next action.
    pub fn on_event(&mut self, event: Event) -> Action {
        match event {
            Event::FixPushed { sha } => {
                if self.stage != Stage::Fix {
                    return self.ignore("fix pushed outside Fix stage");
                }
                self.head_sha = Some(sha.clone());
                self.deepseek_sha = None;
                self.sonnet_sha = None;
                self.stage = Stage::DeepSeekReview;
                Action::WaitForReview(Reviewer::DeepSeek1214, sha)
            }
            Event::DeepSeek { sha, passed } => {
                if self.stage != Stage::DeepSeekReview {
                    return self.ignore("DeepSeek result outside DeepSeek review stage");
                }
                if self.head_sha.as_deref() != Some(sha.as_str()) {
                    return self.ignore("DeepSeek result for stale SHA");
                }
                if passed {
                    self.deepseek_sha = Some(sha.clone());
                    self.stage = Stage::SonnetReview;
                    Action::WaitForReview(Reviewer::Sonnet56, sha)
                } else {
                    self.send_back(SendBackReason::ReviewFail(Reviewer::DeepSeek1214), &sha)
                }
            }
            Event::Sonnet { sha, passed } => {
                if self.stage != Stage::SonnetReview {
                    return self.ignore("Sonnet result outside Sonnet review stage");
                }
                if self.head_sha.as_deref() != Some(sha.as_str()) {
                    return self.ignore("Sonnet result for stale SHA");
                }
                if self.deepseek_sha.as_deref() != Some(sha.as_str()) {
                    return self.ignore("Sonnet result without DeepSeek pass on same SHA");
                }
                if passed {
                    self.sonnet_sha = Some(sha.clone());
                    self.stage = Stage::Merge;
                    Action::WaitForMerge(sha)
                } else {
                    self.send_back(SendBackReason::ReviewFail(Reviewer::Sonnet56), &sha)
                }
            }
            Event::Merge { sha, outcome } => {
                if self.stage != Stage::Merge {
                    return self.ignore("merge result outside Merge stage");
                }
                if self.head_sha.as_deref() != Some(sha.as_str())
                    || self.deepseek_sha.as_deref() != Some(sha.as_str())
                    || self.sonnet_sha.as_deref() != Some(sha.as_str())
                {
                    return self.ignore("merge result without both reviews passing on same SHA");
                }
                match outcome {
                    MergeOutcome::Merged => {
                        self.stage = Stage::Merged;
                        Action::Merged(sha)
                    }
                    MergeOutcome::Conflict => self.send_back(SendBackReason::MergeConflict, &sha),
                }
            }
        }
    }
}

impl Default for Chain {
    fn default() -> Self {
        Chain::new()
    }
}

/// Result of running the whole chain automatically.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DriveResult {
    /// SHA that merged, or None if max_steps ran out first.
    pub merged_sha: Option<String>,
    /// Number of send-backs that happened.
    pub rounds: u32,
    pub fix_calls: u32,
    pub deepseek_calls: u32,
    pub sonnet_calls: u32,
    pub merge_calls: u32,
    /// Every send-back in order.
    pub send_backs: Vec<SendBack>,
}

/// Run the chain automatically until Merged or max_steps is reached.
///
/// `fix` receives the last SendBack (None on the first pass) and returns the new head SHA.
/// `deepseek` and `sonnet` return true for PASS. `merge` returns the merge outcome.
/// No step ever waits for a human: a FAIL or conflict goes straight back to `fix`.
pub fn drive<F, D, S, M>(
    chain: &mut Chain,
    max_steps: u32,
    mut fix: F,
    mut deepseek: D,
    mut sonnet: S,
    mut merge: M,
) -> DriveResult
where
    F: FnMut(Option<&SendBack>) -> String,
    D: FnMut(&str) -> bool,
    S: FnMut(&str) -> bool,
    M: FnMut(&str) -> MergeOutcome,
{
    let mut result = DriveResult {
        merged_sha: None,
        rounds: 0,
        fix_calls: 0,
        deepseek_calls: 0,
        sonnet_calls: 0,
        merge_calls: 0,
        send_backs: Vec::new(),
    };
    let mut steps = 0;
    while chain.stage() != Stage::Merged && steps < max_steps {
        steps += 1;
        match chain.stage() {
            Stage::Fix => {
                result.fix_calls += 1;
                let feedback = chain.last_sendback().cloned();
                let sha = fix(feedback.as_ref());
                let _ = chain.on_event(Event::FixPushed { sha });
            }
            Stage::DeepSeekReview => {
                let sha = match chain.head_sha() {
                    Some(s) => s.to_string(),
                    None => break,
                };
                result.deepseek_calls += 1;
                let passed = deepseek(&sha);
                if let Action::SentBack(sb) =
                    chain.on_event(Event::DeepSeek { sha, passed })
                {
                    result.rounds += 1;
                    result.send_backs.push(sb);
                }
            }
            Stage::SonnetReview => {
                let sha = match chain.head_sha() {
                    Some(s) => s.to_string(),
                    None => break,
                };
                result.sonnet_calls += 1;
                let passed = sonnet(&sha);
                if let Action::SentBack(sb) =
                    chain.on_event(Event::Sonnet { sha, passed })
                {
                    result.rounds += 1;
                    result.send_backs.push(sb);
                }
            }
            Stage::Merge => {
                let sha = match chain.head_sha() {
                    Some(s) => s.to_string(),
                    None => break,
                };
                result.merge_calls += 1;
                let outcome = merge(&sha);
                match chain.on_event(Event::Merge { sha, outcome }) {
                    Action::Merged(s) => result.merged_sha = Some(s),
                    Action::SentBack(sb) => {
                        result.rounds += 1;
                        result.send_backs.push(sb);
                    }
                    _ => {}
                }
            }
            Stage::Merged => break,
        }
    }
    result
}
