use std::cell::RefCell;
use std::rc::Rc;

use review_sendback::{
    drive, Action, Chain, Event, MergeOutcome, Reviewer, SendBackReason, Stage,
};

fn fail_deepseek(chain: &mut Chain, sha: &str) -> Action {
    chain.on_event(Event::DeepSeek {
        sha: sha.to_string(),
        passed: false,
    })
}

fn pass_deepseek(chain: &mut Chain, sha: &str) -> Action {
    chain.on_event(Event::DeepSeek {
        sha: sha.to_string(),
        passed: true,
    })
}

fn pass_sonnet(chain: &mut Chain, sha: &str) -> Action {
    chain.on_event(Event::Sonnet {
        sha: sha.to_string(),
        passed: true,
    })
}

fn fail_sonnet(chain: &mut Chain, sha: &str) -> Action {
    chain.on_event(Event::Sonnet {
        sha: sha.to_string(),
        passed: false,
    })
}

/// DeepSeek FAIL sends the piece back to Fix, then a new fix re-enters at DeepSeek.
#[test]
fn deepseek_fail_sends_back_to_fix_and_reenters_chain() {
    let mut chain = Chain::new();
    assert_eq!(
        chain.on_event(Event::FixPushed { sha: "a1".into() }),
        Action::WaitForReview(Reviewer::DeepSeek1214, "a1".into())
    );

    let action = fail_deepseek(&mut chain, "a1");
    match &action {
        Action::SentBack(sb) => {
            assert_eq!(sb.reason, SendBackReason::ReviewFail(Reviewer::DeepSeek1214));
            assert_eq!(sb.sha, "a1");
            assert_eq!(sb.round, 1);
        }
        other => panic!("expected SentBack, got {:?}", other),
    }
    assert_eq!(chain.stage(), Stage::Fix);
    assert_eq!(chain.round(), 1);

    // New fix re-enters at DeepSeek, not at Sonnet.
    assert_eq!(
        chain.on_event(Event::FixPushed { sha: "b2".into() }),
        Action::WaitForReview(Reviewer::DeepSeek1214, "b2".into())
    );
    // Sonnet cannot run before DeepSeek passes on the new SHA.
    assert_eq!(
        pass_sonnet(&mut chain, "b2"),
        Action::Ignored("Sonnet result outside Sonnet review stage".into())
    );
    assert_eq!(
        pass_deepseek(&mut chain, "b2"),
        Action::WaitForReview(Reviewer::Sonnet56, "b2".into())
    );
    assert_eq!(pass_sonnet(&mut chain, "b2"), Action::WaitForMerge("b2".into()));
}

/// Sonnet FAIL sends the piece back to Fix and it must pass DeepSeek again.
#[test]
fn sonnet_fail_sends_back_to_fix_and_reenters_chain() {
    let mut chain = Chain::new();
    chain.on_event(Event::FixPushed { sha: "a1".into() });
    assert_eq!(
        pass_deepseek(&mut chain, "a1"),
        Action::WaitForReview(Reviewer::Sonnet56, "a1".into())
    );

    let action = fail_sonnet(&mut chain, "a1");
    match &action {
        Action::SentBack(sb) => {
            assert_eq!(sb.reason, SendBackReason::ReviewFail(Reviewer::Sonnet56));
            assert_eq!(sb.sha, "a1");
            assert_eq!(sb.round, 1);
        }
        other => panic!("expected SentBack, got {:?}", other),
    }
    assert_eq!(chain.stage(), Stage::Fix);

    // Re-enter at DeepSeek with a fresh SHA.
    assert_eq!(
        chain.on_event(Event::FixPushed { sha: "b2".into() }),
        Action::WaitForReview(Reviewer::DeepSeek1214, "b2".into())
    );
    assert_eq!(
        pass_deepseek(&mut chain, "b2"),
        Action::WaitForReview(Reviewer::Sonnet56, "b2".into())
    );
    assert_eq!(pass_sonnet(&mut chain, "b2"), Action::WaitForMerge("b2".into()));
}

/// A merge conflict never merges; it sends back to Fix and re-enters the chain.
#[test]
fn merge_conflict_never_merges_and_sends_back_to_fix() {
    let mut chain = Chain::new();
    chain.on_event(Event::FixPushed { sha: "a1".into() });
    pass_deepseek(&mut chain, "a1");
    pass_sonnet(&mut chain, "a1");
    assert_eq!(chain.stage(), Stage::Merge);

    let action = chain.on_event(Event::Merge {
        sha: "a1".into(),
        outcome: MergeOutcome::Conflict,
    });
    match &action {
        Action::SentBack(sb) => {
            assert_eq!(sb.reason, SendBackReason::MergeConflict);
            assert_eq!(sb.sha, "a1");
            assert_eq!(sb.round, 1);
        }
        other => panic!("expected SentBack, got {:?}", other),
    }
    assert_eq!(chain.stage(), Stage::Fix, "conflict must never leave stage Merged");

    // Re-enters at DeepSeek, needs both reviews again, then merges cleanly.
    assert_eq!(
        chain.on_event(Event::FixPushed { sha: "b2".into() }),
        Action::WaitForReview(Reviewer::DeepSeek1214, "b2".into())
    );
    assert_eq!(
        pass_deepseek(&mut chain, "b2"),
        Action::WaitForReview(Reviewer::Sonnet56, "b2".into())
    );
    assert_eq!(pass_sonnet(&mut chain, "b2"), Action::WaitForMerge("b2".into()));
    assert_eq!(
        chain.on_event(Event::Merge {
            sha: "b2".into(),
            outcome: MergeOutcome::Merged,
        }),
        Action::Merged("b2".into())
    );
    assert_eq!(chain.stage(), Stage::Merged);
}

/// Both reviews must pass on the same head SHA before Merge is allowed.
#[test]
fn merge_requires_both_reviews_on_same_sha() {
    let mut chain = Chain::new();
    chain.on_event(Event::FixPushed { sha: "a1".into() });
    pass_deepseek(&mut chain, "a1");
    pass_sonnet(&mut chain, "a1");

    // Merge result for a different SHA is ignored.
    let action = chain.on_event(Event::Merge {
        sha: "zz".into(),
        outcome: MergeOutcome::Merged,
    });
    assert!(matches!(action, Action::Ignored(_)));
    assert_eq!(chain.stage(), Stage::Merge);
    assert_eq!(chain.ignored_count(), 1);
}

/// Stale review results for an old SHA never affect the current head.
#[test]
fn stale_review_sha_is_ignored() {
    let mut chain = Chain::new();
    chain.on_event(Event::FixPushed { sha: "a1".into() });
    fail_deepseek(&mut chain, "a1");
    chain.on_event(Event::FixPushed { sha: "b2".into() });

    // Late PASS from DeepSeek for the old SHA must not advance b2.
    let action = pass_deepseek(&mut chain, "a1");
    assert!(matches!(action, Action::Ignored(_)));
    assert_eq!(chain.stage(), Stage::DeepSeekReview);
    assert_eq!(chain.head_sha(), Some("b2"));

    // Late FAIL for the old SHA must not send b2 back.
    let action = fail_deepseek(&mut chain, "a1");
    assert!(matches!(action, Action::Ignored(_)));
    assert_eq!(chain.stage(), Stage::DeepSeekReview);
    assert_eq!(chain.round(), 1);
}

/// Send-back record carries reviewer, SHA and increasing round number.
#[test]
fn sendback_record_carries_reviewer_sha_and_round() {
    let mut chain = Chain::new();
    chain.on_event(Event::FixPushed { sha: "a1".into() });
    let first = fail_deepseek(&mut chain, "a1");
    assert_eq!(
        first,
        Action::SentBack(review_sendback::SendBack {
            reason: SendBackReason::ReviewFail(Reviewer::DeepSeek1214),
            sha: "a1".into(),
            round: 1,
        })
    );

    chain.on_event(Event::FixPushed { sha: "b2".into() });
    pass_deepseek(&mut chain, "b2");
    let second = fail_sonnet(&mut chain, "b2");
    assert_eq!(
        second,
        Action::SentBack(review_sendback::SendBack {
            reason: SendBackReason::ReviewFail(Reviewer::Sonnet56),
            sha: "b2".into(),
            round: 2,
        })
    );

    chain.on_event(Event::FixPushed { sha: "c3".into() });
    pass_deepseek(&mut chain, "c3");
    pass_sonnet(&mut chain, "c3");
    let third = chain.on_event(Event::Merge {
        sha: "c3".into(),
        outcome: MergeOutcome::Conflict,
    });
    assert_eq!(
        third,
        Action::SentBack(review_sendback::SendBack {
            reason: SendBackReason::MergeConflict,
            sha: "c3".into(),
            round: 3,
        })
    );
    assert_eq!(chain.last_sendback().unwrap().round, 3);
}

/// Full automatic loop: DS FAIL, Sonnet FAIL, merge conflict, then clean merge.
/// No human step anywhere; the fixer sees every send-back reason in order.
#[test]
fn automatic_drive_handles_all_sendbacks_until_merged() {
    let shas = ["a1", "b2", "c3", "d4"];
    let log = Rc::new(RefCell::new(Vec::<String>::new()));
    let idx = Rc::new(RefCell::new(0usize));
    let mut chain = Chain::new();

    let fix_log = log.clone();
    let d_log = log.clone();
    let s_log = log.clone();
    let m_log = log.clone();
    let idx_fix = idx.clone();

    let result = drive(
        &mut chain,
        64,
        move |feedback| {
            match feedback {
                Some(sb) => fix_log.borrow_mut().push(format!(
                    "fix after round {} sha {} reason {:?}",
                    sb.round, sb.sha, sb.reason
                )),
                None => fix_log.borrow_mut().push("fix initial".to_string()),
            }
            let mut i = idx_fix.borrow_mut();
            let sha = shas[*i].to_string();
            *i += 1;
            sha
        },
        move |sha| {
            d_log.borrow_mut().push(format!("deepseek {}", sha));
            sha != "a1" // fails a1
        },
        move |sha| {
            s_log.borrow_mut().push(format!("sonnet {}", sha));
            sha != "b2" // fails b2
        },
        move |sha| {
            m_log.borrow_mut().push(format!("merge {}", sha));
            if sha == "c3" {
                MergeOutcome::Conflict
            } else {
                MergeOutcome::Merged
            }
        },
    );

    assert_eq!(result.merged_sha.as_deref(), Some("d4"));
    assert_eq!(result.rounds, 3);
    assert_eq!(result.fix_calls, 4);
    assert_eq!(result.deepseek_calls, 4);
    assert_eq!(result.sonnet_calls, 3);
    assert_eq!(result.merge_calls, 2);
    assert_eq!(chain.stage(), Stage::Merged);

    let reasons: Vec<SendBackReason> = result.send_backs.iter().map(|s| s.reason).collect();
    assert_eq!(
        reasons,
        vec![
            SendBackReason::ReviewFail(Reviewer::DeepSeek1214),
            SendBackReason::ReviewFail(Reviewer::Sonnet56),
            SendBackReason::MergeConflict,
        ]
    );
    let rounds: Vec<u32> = result.send_backs.iter().map(|s| s.round).collect();
    assert_eq!(rounds, vec![1, 2, 3]);

    let events = log.borrow();
    assert_eq!(events.len(), 13, "events: {:?}", *events);
    assert_eq!(events[0], "fix initial");
    assert_eq!(events[1], "deepseek a1");
    assert_eq!(
        events[2],
        "fix after round 1 sha a1 reason ReviewFail(DeepSeek1214)"
    );
    assert_eq!(events[3], "deepseek b2");
    assert_eq!(events[4], "sonnet b2");
    assert_eq!(
        events[5],
        "fix after round 2 sha b2 reason ReviewFail(Sonnet56)"
    );
    assert_eq!(events[6], "deepseek c3");
    assert_eq!(events[7], "sonnet c3");
    assert_eq!(events[8], "merge c3");
    assert_eq!(events[9], "fix after round 3 sha c3 reason MergeConflict");
    assert_eq!(events[10], "deepseek d4");
    assert_eq!(events[11], "sonnet d4");
    assert_eq!(events[12], "merge d4");
}

/// drive() stops at max_steps instead of hanging when reviews keep failing.
#[test]
fn drive_stops_at_max_steps_when_reviews_keep_failing() {
    let mut chain = Chain::new();
    let mut n = 0u32;
    let result = drive(
        &mut chain,
        10,
        |_| {
            n += 1;
            format!("sha{}", n)
        },
        |_| false, // DeepSeek always fails
        |_| true,
        |_| MergeOutcome::Merged,
    );
    assert_eq!(result.merged_sha, None);
    assert_eq!(chain.stage(), Stage::Fix);
    assert_eq!(result.fix_calls, 5);
    assert_eq!(result.deepseek_calls, 5);
    assert_eq!(result.rounds, 5);
    assert!(result.send_backs.iter().all(|sb| sb.reason
        == SendBackReason::ReviewFail(Reviewer::DeepSeek1214)));
}

/// A fix push while reviews are running is ignored, so no SHA can jump the queue.
#[test]
fn fix_push_outside_fix_stage_is_ignored() {
    let mut chain = Chain::new();
    chain.on_event(Event::FixPushed { sha: "a1".into() });
    let action = chain.on_event(Event::FixPushed { sha: "b2".into() });
    assert!(matches!(action, Action::Ignored(_)));
    assert_eq!(chain.head_sha(), Some("a1"));
    assert_eq!(chain.stage(), Stage::DeepSeekReview);
    // Merge while still in review stage is ignored even with Merged outcome.
    let action = chain.on_event(Event::Merge {
        sha: "a1".into(),
        outcome: MergeOutcome::Merged,
    });
    assert!(matches!(action, Action::Ignored(_)));
    assert_eq!(chain.stage(), Stage::DeepSeekReview);
}

/// A clean chain with no failures goes straight fix -> DS -> Sonnet -> merge.
#[test]
fn clean_chain_merges_without_sendbacks() {
    let mut chain = Chain::new();
    let mut fix_calls = 0;
    let result = drive(
        &mut chain,
        16,
        |_| {
            fix_calls += 1;
            "ok1".to_string()
        },
        |_| true,
        |_| true,
        |_| MergeOutcome::Merged,
    );
    assert_eq!(result.merged_sha.as_deref(), Some("ok1"));
    assert_eq!(result.rounds, 0);
    assert!(result.send_backs.is_empty());
    assert_eq!(fix_calls, 1);
    assert_eq!(result.deepseek_calls, 1);
    assert_eq!(result.sonnet_calls, 1);
    assert_eq!(result.merge_calls, 1);
    assert_eq!(chain.stage(), Stage::Merged);
}
