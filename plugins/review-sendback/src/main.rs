use review_sendback::{drive, Chain, MergeOutcome, SendBack, SendBackReason};

fn main() {
    // Demo: DeepSeek FAIL, then Sonnet FAIL, then merge conflict, then clean merge.
    let shas = ["a1", "b2", "c3", "d4"];
    let mut idx = 0usize;
    let mut fixes: Vec<String> = Vec::new();
    let mut sb_log: Vec<String> = Vec::new();
    let mut chain = Chain::new();
    let result = drive(
        &mut chain,
        64,
        |feedback: Option<&SendBack>| {
            if let Some(sb) = feedback {
                sb_log.push(format!(
                    "round {} {} {}",
                    sb.round,
                    sb.sha,
                    match sb.reason {
                        SendBackReason::ReviewFail(r) => format!("FAIL from {}", r),
                        SendBackReason::MergeConflict => "merge conflict".to_string(),
                    }
                ));
            }
            let sha = shas[idx].to_string();
            idx += 1;
            fixes.push(sha.clone());
            sha
        },
        |sha| sha != "a1",  // DeepSeek fails a1
        |sha| sha != "b2",  // Sonnet fails b2
        |sha| if sha == "c3" { MergeOutcome::Conflict } else { MergeOutcome::Merged },
    );
    println!("fix pushes: {:?}", fixes);
    println!("send-backs: {:?}", sb_log);
    println!("merged at: {:?}", result.merged_sha);
    println!("rounds: {}", result.rounds);
}
