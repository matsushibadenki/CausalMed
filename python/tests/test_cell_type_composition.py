"""Retained-cell composition contracts and optional public H5AD reference."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import anndata as ad
import numpy as np
import pandas as pd

from causalmed_worker.h5ad import inspect
from causalmed_worker.qc import qc_options, quality_control, retained_composition, donor_summary


class CompositionTests(unittest.TestCase):
    def summarize(self, donors, types, retained):
        frame = pd.DataFrame({'subject': pd.Categorical(donors), 'cell_type': pd.Categorical(types)})
        mask = np.asarray(retained, dtype=bool)
        donor = donor_summary(frame, 'subject', mask)
        return retained_composition(frame, dict(donor, column='subject'), 'cell_type', mask)

    def test_missing_unretained_and_exact_labels(self):
        result = self.summarize(['01','01','01','01',None,' ', '02'], ['A',None,' A','B','A','B','B'],
                                [True,True,True,False,True,True,False])
        self.assertEqual(result, {'status':'complete','types':[' A','A'],'missingDonor':2,
                                   'rows':[{'donor':'01','retained':3,'counts':[1,1],'missing':1}]})

    def test_comparison_keeps_an_arm_with_no_assigned_types(self):
        from causalmed_worker.selection import compare_selections

        with tempfile.TemporaryDirectory() as root:
            selections = []
            for i, label in enumerate(['', 'T']):
                data = ad.AnnData(np.ones((2, 1), dtype=int),
                                  obs=pd.DataFrame({'donor': ['D', ''], 'type': [label, label]},
                                                   index=['a','b']))
                path = Path(root) / f'{i}.h5ad'
                directory = Path(root) / f'run{i}'
                data.write_h5ad(path)
                report = inspect(path, options={'donorColumn':'donor','cellTypeColumn':'type','minGenes':1},
                                 artifact_dir=directory)
                selections.extend([directory, report['selection']])
            comparison = compare_selections(*selections)
            blank = comparison['composition']['left']
            self.assertEqual(blank['types'], [])
            self.assertEqual(blank['rows'], [{'donor':'D','retained':1,'missing':1,'counts':[]}])
            self.assertEqual(blank['missingDonor'], 1)
            self.assertEqual(comparison['composition']['right']['rows'][0]['counts'], [1])

    def test_mixed_or_incomplete_histories_keep_each_side_and_its_provenance(self):
        from causalmed_worker.selection import compare_selections

        kinds = (('complete', {'donorColumn':'donor', 'cellTypeColumn':'label'}),
                 ('sample', {'cellTypeColumn':'label'}), ('absent', {}),
                 ('type_limit', {'cellTypeColumn':'over_limit'}),
                 ('donor_limit', {'donorColumn':'over_limit', 'cellTypeColumn':'label'}))
        with tempfile.TemporaryDirectory() as root:
            records = {}
            for kind, options in kinds:
                path = Path(root) / f'{kind}.h5ad'
                cells = pd.DataFrame({'donor':['D']*65, 'label':['L']*65,
                                      'over_limit':[str(i) for i in range(65)]},
                                     index=[f'{kind}-{i}' for i in range(65)])
                ad.AnnData(np.ones((65,1), dtype=int), obs=cells).write_h5ad(path)
                run = Path(root) / kind
                report = inspect(path, options=dict(options,minGenes=1), artifact_dir=run)
                records[kind] = (run, report)
            for first, second in [('sample','complete'), ('complete','sample'), ('absent','sample'),
                                  ('complete','absent'), ('sample','donor_limit'), ('type_limit','complete')]:
                with self.subTest(first=first, second=second):
                    a, left = records[first]
                    b, right = records[second]
                    result = compare_selections(a,left['selection'],b,right['selection'])
                    self.assertFalse(result['comparable'])
                    self.assertNotIn('composition',result)
                    self.assertNotIn('sampleCompositions',result)
                    for side, kind, report in [('left',first,left),('right',second,right)]:
                        if kind == 'absent':
                            self.assertNotIn(side,result['annotationSummaries'])
                            continue
                        expected = dict(report['qc']['composition'],
                                        column=report['qc']['options']['cellTypeColumn'],
                                        manifestSha256=report['selection']['manifestSha256'])
                        self.assertEqual(expected['status'],kind)
                        self.assertEqual(result['annotationSummaries'][side],expected)

    def test_inventory_bounds_and_old_options(self):
        self.assertEqual(self.summarize(['a']*65, list(map(str,range(65))), [True]*65), {'status':'type_limit'})
        self.assertEqual(self.summarize(['a'], ['あ'*67], [True]), {'status':'type_limit'})
        self.assertEqual(self.summarize(list(map(str,range(31))), ['T']*31, [True]*31), {'status':'donor_limit'})
        self.assertEqual(qc_options({}), qc_options({'cellTypeColumn':''}))
        self.assertEqual(qc_options({'cellTypeColumn':'clusters'})['donorColumn'], '')
        with self.assertRaisesRegex(ValueError, 'invalid_qc_options'):
            qc_options({'donorColumn':'same','cellTypeColumn':'same'})

    def test_sample_counts_missing_labels_and_empty_selection(self):
        frame = pd.DataFrame({'cluster': pd.Categorical(['Z',' Z','',None,'drop'])})
        donor = {'column':'', 'groups':[]}
        result = retained_composition(frame, donor, 'cluster', np.array([True]*4+[False]))
        self.assertEqual(result, {'status':'sample', 'types':[' Z','Z'], 'counts':[1,1],
                                  'missing':2, 'retained':4})
        empty = retained_composition(frame, donor, 'cluster', np.zeros(5,dtype=bool))
        self.assertEqual(empty, {'status':'sample','types':[], 'counts':[], 'missing':0,'retained':0})

    def test_optional_annotation_read_budget_preserves_qc(self):
        data = ad.AnnData(np.ones((3, 1), dtype=int),
                          obs=pd.DataFrame({'donor':['d']*3, 'type':['T']*3}, index=['a','b','c']))
        options = {'donorColumn':'donor', 'cellTypeColumn':'type', 'minGenes':1}
        with patch('causalmed_worker.qc.retained_composition', side_effect=ValueError('vlen_budget_exceeded')):
            result = quality_control(data, options)
        self.assertEqual(result['retained'], 3)
        self.assertEqual(result['composition'], {'status':'type_limit'})

    @unittest.skipUnless(os.getenv('CAUSALMED_TEST_DONOR_H5AD'), 'requires the public Kang H5AD')
    def test_public_census_against_independent_counts(self):
        source = Path(os.environ['CAUSALMED_TEST_DONOR_H5AD'])
        with tempfile.TemporaryDirectory() as folder:
            report = inspect(source, options={'donorColumn':'replicate','cellTypeColumn':'cell_type'}, artifact_dir=folder)
            result = report['qc']['composition']
            data = ad.read_h5ad(source)
            counts = np.asarray(data.X.sum(axis=1)).ravel()
            detected = np.asarray((data.X > 0).sum(axis=1)).ravel()
            mt = data.var_names.str.upper().str.startswith('MT-')
            mt_counts = np.asarray(data.X[:, mt].sum(axis=1)).ravel()
            keep = (counts > 0) & (detected >= 200) & (detected <= 6000) & (mt_counts * 100 <= counts * 20)
            with np.load(Path(folder)/'cells.npz', allow_pickle=False) as saved:
                np.testing.assert_array_equal(saved['retained'], keep)
            cross = pd.crosstab(data.obs.loc[keep,'replicate'], data.obs.loc[keep,'cell_type'])
            self.assertEqual((len(result['rows']), len(result['types']), int(keep.sum())), (8,8,24562))
            self.assertEqual(result['missingDonor'], 0)
            self.assertEqual({r['donor'] for r in result['rows']}, set(cross.index))
            for row in result['rows']:
                expected = cross.loc[row['donor'], result['types']]
                self.assertEqual(row['counts'], expected.tolist())
                self.assertEqual(row['missing'], 0)
                self.assertEqual(row['retained'], int(expected.sum()))
            manifest = json.loads((Path(folder)/'manifest.json').read_text())
            self.assertEqual(manifest['qc']['composition'], result)
