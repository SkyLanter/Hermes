//! Batch planner: independent reads share one call (one wave); reads that
//! depend on another read wait for a later wave.

use std::fmt;

/// One read the agent wants to do. `after` names another read id this one
/// depends on (its result is needed first). `tokens` is the estimated size of
/// the read result, used by the token estimate.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReadRequest {
    pub id: String,
    pub after: Option<String>,
    pub tokens: u32,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BatchError {
    EmptyId,
    DuplicateId(String),
    UnknownAfter { id: String, after: String },
    Cycle(String),
}

impl fmt::Display for BatchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            BatchError::EmptyId => write!(f, "read with an empty id"),
            BatchError::DuplicateId(id) => write!(f, "duplicate read id '{}'", id),
            BatchError::UnknownAfter { id, after } => {
                write!(f, "read '{}' waits for unknown read '{}'", id, after)
            }
            BatchError::Cycle(id) => write!(f, "dependency cycle at read '{}'", id),
        }
    }
}

impl std::error::Error for BatchError {}

/// Group reads into waves. Wave 0 holds every read with no dependency; a read
/// with `after` lands one wave after the read it waits for. Every wave is one
/// call. Ids inside a wave keep their input order.
pub fn plan_batches(reads: &[ReadRequest]) -> Result<Vec<Vec<String>>, BatchError> {
    let n = reads.len();
    let mut wave: Vec<Option<usize>> = vec![None; n];
    // 0 = unvisited, 1 = visiting, 2 = done
    let mut state = vec![0u8; n];

    fn index_of(reads: &[ReadRequest], id: &str) -> Option<usize> {
        reads.iter().position(|r| r.id == id)
    }

    // First pass: validate ids and links.
    for (i, r) in reads.iter().enumerate() {
        if r.id.trim().is_empty() {
            return Err(BatchError::EmptyId);
        }
        if reads[..i].iter().any(|p| p.id == r.id) {
            return Err(BatchError::DuplicateId(r.id.clone()));
        }
        if let Some(after) = &r.after {
            if index_of(reads, after).is_none() {
                return Err(BatchError::UnknownAfter {
                    id: r.id.clone(),
                    after: after.clone(),
                });
            }
        }
    }

    fn resolve(
        i: usize,
        reads: &[ReadRequest],
        wave: &mut Vec<Option<usize>>,
        state: &mut Vec<u8>,
    ) -> Result<usize, BatchError> {
        if state[i] == 2 {
            return Ok(wave[i].unwrap_or(0));
        }
        if state[i] == 1 {
            return Err(BatchError::Cycle(reads[i].id.clone()));
        }
        state[i] = 1;
        let w = match &reads[i].after {
            None => 0,
            Some(after) => {
                let j = reads
                    .iter()
                    .position(|r| &r.id == after)
                    .ok_or_else(|| BatchError::UnknownAfter {
                        id: reads[i].id.clone(),
                        after: after.clone(),
                    })?;
                resolve(j, reads, wave, state)? + 1
            }
        };
        wave[i] = Some(w);
        state[i] = 2;
        Ok(w)
    }

    let mut max_wave = 0usize;
    for i in 0..n {
        let w = resolve(i, reads, &mut wave, &mut state)?;
        max_wave = max_wave.max(w);
    }
    if n == 0 {
        return Ok(Vec::new());
    }

    let mut waves: Vec<Vec<String>> = vec![Vec::new(); max_wave + 1];
    for (i, r) in reads.iter().enumerate() {
        waves[wave[i].unwrap_or(0)].push(r.id.clone());
    }
    waves.retain(|w| !w.is_empty());
    Ok(waves)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn r(id: &str, after: Option<&str>, tokens: u32) -> ReadRequest {
        ReadRequest {
            id: id.to_string(),
            after: after.map(|s| s.to_string()),
            tokens,
        }
    }

    #[test]
    fn independent_reads_are_one_wave() {
        let reads = vec![r("a", None, 10), r("b", None, 10), r("c", None, 10)];
        let waves = plan_batches(&reads).unwrap();
        assert_eq!(waves, vec![vec!["a".to_string(), "b".to_string(), "c".to_string()]]);
    }

    #[test]
    fn dependent_reads_split_into_waves() {
        let reads = vec![r("a", None, 10), r("b", Some("a"), 10), r("c", Some("a"), 10), r("d", None, 10)];
        let waves = plan_batches(&reads).unwrap();
        assert_eq!(waves.len(), 2);
        assert_eq!(waves[0], vec!["a".to_string(), "d".to_string()]);
        assert_eq!(waves[1], vec!["b".to_string(), "c".to_string()]);
    }

    #[test]
    fn chain_depth_sets_wave_count() {
        let reads = vec![r("a", None, 1), r("b", Some("a"), 1), r("c", Some("b"), 1)];
        let waves = plan_batches(&reads).unwrap();
        assert_eq!(waves, vec![vec!["a".to_string()], vec!["b".to_string()], vec!["c".to_string()]]);
    }

    #[test]
    fn forward_reference_works() {
        // b is listed before the read it waits for.
        let reads = vec![r("b", Some("a"), 1), r("a", None, 1)];
        let waves = plan_batches(&reads).unwrap();
        assert_eq!(waves[0], vec!["a".to_string()]);
        assert_eq!(waves[1], vec!["b".to_string()]);
    }

    #[test]
    fn cycle_is_refused() {
        let reads = vec![r("a", Some("b"), 1), r("b", Some("a"), 1)];
        assert!(matches!(plan_batches(&reads), Err(BatchError::Cycle(_))));
        let selfloop = vec![r("a", Some("a"), 1)];
        assert!(matches!(plan_batches(&selfloop), Err(BatchError::Cycle(_))));
    }

    #[test]
    fn bad_ids_are_refused() {
        assert_eq!(plan_batches(&[r(" ", None, 1)]), Err(BatchError::EmptyId));
        assert_eq!(
            plan_batches(&[r("a", None, 1), r("a", None, 1)]),
            Err(BatchError::DuplicateId("a".to_string()))
        );
        assert_eq!(
            plan_batches(&[r("a", Some("zz"), 1)]),
            Err(BatchError::UnknownAfter { id: "a".to_string(), after: "zz".to_string() })
        );
    }

    #[test]
    fn empty_input_is_no_waves() {
        assert_eq!(plan_batches(&[]).unwrap().len(), 0);
    }
}
