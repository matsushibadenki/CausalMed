import type { EvaluationPlan } from './types';

export type ReviewChoice = { revision: number; checked: boolean };
export type ContextDigest = { revision: number; sha: string };

// The saved review belongs to the Rust input digest. A new, unsaved consent
// applies only to the document revision the researcher saw when checking it.
export function evaluationReview(
  plan: EvaluationPlan,
  draft: EvaluationPlan,
  revision: number,
  digest?: ContextDigest,
  choice?: ReviewChoice,
) {
  const signature = digest?.revision === revision ? digest.sha : undefined;
  const saved = !!signature && signature === plan.reviewedFor;
  const changed = draft.spec.featureId !== plan.spec.featureId ||
    draft.spec.featureColumn !== plan.spec.featureColumn ||
    draft.measurementEvidence !== plan.measurementEvidence;
  const reviewed = choice?.revision === revision ? choice.checked : saved && !changed;
  return { signature, reviewed, dirty: changed || reviewed !== saved };
}
