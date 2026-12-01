use crate::{bounded, invalid, Document, ResearchStore, Result};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;

#[derive(Clone, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LabelRef {
    pub qc_id: String,
    pub manifest_sha256: String,
    pub label: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum Decision {
    Equivalent,
    Distinct,
    Uncertain,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LabelReview {
    pub left: LabelRef,
    pub right: LabelRef,
    pub decision: Decision,
    pub evidence: String,
}

pub fn validate(reviews: &[LabelReview]) -> Result<()> {
    let mut pairs = HashSet::new();
    if reviews.len() > 256 {
        return Err(invalid("review_limit"));
    }
    for review in reviews {
        if review.left.qc_id >= review.right.qc_id
            || !bounded(&review.evidence, 1200)
            || !pairs.insert((&review.left, &review.right))
        {
            return Err(invalid("invalid_label_review"));
        }
        for side in [&review.left, &review.right] {
            if uuid::Uuid::parse_str(&side.qc_id)
                .ok()
                .map(|id| id.to_string())
                .as_ref()
                != Some(&side.qc_id)
                || side.manifest_sha256.len() != 64
                || !side
                    .manifest_sha256
                    .bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
                || !bounded(&side.label, 200)
            {
                return Err(invalid("invalid_label_review"));
            }
        }
    }
    Ok(())
}

impl ResearchStore {
    pub fn save_label_review(
        &mut self,
        mut review: LabelReview,
        revision: u64,
    ) -> Result<Document> {
        if revision != self.document.revision {
            return Err(invalid("dataset_changed"));
        }
        if review.left.qc_id > review.right.qc_id {
            std::mem::swap(&mut review.left, &mut review.right);
        }
        let mut doc = self.snapshot();
        match doc
            .cell_type_reviews
            .iter_mut()
            .find(|r| r.left == review.left && r.right == review.right)
        {
            Some(existing) => *existing = review,
            None => doc.cell_type_reviews.push(review),
        }
        validate(&doc.cell_type_reviews)?;
        self.commit(doc)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels_are_exact_and_invalid_edits_are_atomic() {
        let side = |n: u8| LabelRef {
            qc_id: uuid::Uuid::from_u128(n as u128).to_string(),
            manifest_sha256: format!("{n:064x}"),
            label: " T cells".into(),
        };
        let mut store = ResearchStore::in_memory().unwrap();
        let review = LabelReview {
            left: side(2),
            right: side(1),
            decision: Decision::Uncertain,
            evidence: "Inspect the original annotation keys.".into(),
        };
        let first = store
            .save_label_review(review.clone(), store.snapshot().revision)
            .unwrap();
        assert_eq!(first.cell_type_reviews[0].left.qc_id, side(1).qc_id);
        let mut exact = review.clone();
        exact.left.label = "T cells".into();
        let second = store.save_label_review(exact, first.revision).unwrap();
        assert_eq!(second.cell_type_reviews.len(), 2);
        let mut invalid = review.clone();
        invalid.evidence = "あ".repeat(401);
        assert!(store.save_label_review(invalid, second.revision).is_err());
        let mut same = review;
        same.left = same.right.clone();
        assert!(store.save_label_review(same, second.revision).is_err());
        assert_eq!(store.snapshot().revision, second.revision);
        let mut duplicate = second.cell_type_reviews.clone();
        duplicate.push(duplicate[0].clone());
        assert!(validate(&duplicate).is_err());
    }
}
