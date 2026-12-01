import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { CohortReview } from '../lib/types';
import { PairedDonors } from './PairedDonors';

function cohort(control: boolean, retained = 10, id = 'donor-1'): CohortReview {
  const treatment = control ? 'control' : 'stim';
  return {
    updatedAt: '',
    observation: {
      sourceSha256: treatment, qcId: '', manifestSha256: '', metadataSha256: '',
      donorColumn: 'donor', conditionColumn: 'cell', perturbationColumn: 'arm',
      retained, missingRetained: 0, qcStatus: 'complete', donors: [{ label: 'A', retained }],
      conditionValue: 'PBMC', perturbationValue: treatment,
    },
    settings: {
      studyId: 'study', contextId: 'PBMC', perturbationId: treatment, partition: 'unassigned',
      isControl: control, reviewed: false, evidence: '',
      mappings: [{ label: 'A', canonicalId: id, reviewed: control, evidence: '' }],
    },
  };
}

const render = (cohorts: CohortReview[]) => renderToStaticMarkup(<PairedDonors cohorts={cohorts} locale="en"/>);

describe('within-study donor pairs', () => {
  it('requires explicit common IDs and retained cells on both sides', () => {
    const control = cohort(true);
    for (const other of [cohort(false, 0), cohort(false, 20, ''), cohort(false, 20, 'donor-2')]) {
      expect(render([control, other])).toContain('No shared donor IDs');
    }
    const other = cohort(false, 20);
    expect(render([control, other])).toContain('Unreviewed identity');
    other.settings.mappings[0].reviewed = true;
    expect(render([control, other])).toContain('Reviewed identity');
  });

  it('separates studies and contexts and skips excluded or identical arms', () => {
    for (const fields of [{studyId: 'second'}, {contextId: 'other'}, {partition: 'exclude'}, {perturbationId: 'control'}]) {
      const other = cohort(false);
      Object.assign(other.settings, fields);
      expect(render([cohort(true), other])).toBe('');
    }
  });
});
