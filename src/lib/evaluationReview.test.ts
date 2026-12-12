import { expect, it } from 'vitest';
import { evaluationReview } from './evaluationReview';

const plan = {
  spec: { featureId: 'QA', featureColumn: '_index' },
  measurementEvidence: 'Synthetic test only',
  reviewedFor: 'previous',
};
const previous = { revision: 1, sha: 'previous' };

it('never carries a saved review to changed inputs or an unresolved revision', () => {
  expect(evaluationReview(plan, plan, 1, previous)).toMatchObject({ reviewed: true, dirty: false });
  for (const digest of [undefined, previous, { revision: 2, sha: 'changed' }]) {
    expect(evaluationReview(plan, plan, 2, digest)).toMatchObject({ reviewed: false, dirty: false });
  }
  const digest = { revision: 2, sha: 'changed' };
  expect(evaluationReview(plan, plan, 2, digest, { revision: 2, checked: true }))
    .toMatchObject({ reviewed: true, dirty: true });
  expect(evaluationReview(plan, plan, 2, digest, { revision: 1, checked: true }).reviewed).toBe(false);
});

it('requires a new decision on changed evidence or feature and permits explicit withdrawal', () => {
  for (const draft of [
    { ...plan, measurementEvidence: 'revised' },
    { ...plan, spec: { ...plan.spec, featureId: 'other' } },
    { ...plan, spec: { ...plan.spec, featureColumn: 'other' } },
  ]) {
    expect(evaluationReview(plan, draft, 1, previous)).toMatchObject({ reviewed: false, dirty: true });
  }
  expect(evaluationReview(plan, plan, 1, previous, { revision: 1, checked: false }))
    .toMatchObject({ reviewed: false, dirty: true });
});
