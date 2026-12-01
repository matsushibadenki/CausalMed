"""Cross-check author barcodes, RNA counts and missing labels in the public Lawlor arms."""
import os
from pathlib import Path
import tempfile
import unittest

import anndata as ad
import numpy as np
import pandas as pd

from causalmed_worker.h5ad import inspect
from scripts.public_data.prepare_lawlor_pbmc import ANNOTATIONS, RNA, read_matrix


@unittest.skipUnless(os.getenv('CAUSALMED_LAWLOR_ARMS') and os.getenv('CAUSALMED_LAWLOR_INPUTS'),
                     'Set both paths to the prepared Lawlor H5ADs and HCA files')
class LawlorTests(unittest.TestCase):
    def test_author_counts_annotations_and_retained_composition(self):
        inputs = Path(os.environ['CAUSALMED_LAWLOR_INPUTS'])
        arms = Path(os.environ['CAUSALMED_LAWLOR_ARMS'])
        deposited = pd.read_csv(inputs / ANNOTATIONS, index_col=0, keep_default_na=False)
        with tempfile.TemporaryDirectory() as scratch, read_matrix(inputs / RNA, scratch) as matrix:
            features, cell_ids, ptr, index, counts = matrix
            for arm, raw, labelled in [('Baseline', 16175, 5207), ('CD3_CD28', 21333, 5743)]:
                with self.subTest(arm=arm):
                    path = arms / f'Lawlor-{arm}.h5ad'
                    data = ad.read_h5ad(path)
                    expected = deposited.query('HTO_Classification == @arm and Demuxlet_Classification == "SNG"')
                    self.assertEqual(len(expected), raw)
                    np.testing.assert_array_equal(sorted(data.obs_names), sorted(expected.index))
                    np.testing.assert_array_equal(data.var_names, features)
                    meta = expected.loc[data.obs_names]
                    for col in deposited.columns:
                        actual = data.obs[col].astype('string').fillna('NA')
                        np.testing.assert_array_equal(actual, meta[col])
                    self.assertEqual(data.obs.Celltype_Annotation.notna().sum(), labelled)
                    original = cell_ids.get_indexer(data.obs_names)
                    np.testing.assert_array_equal(original, data.obs.source_column)
                    # Compare every selected sparse row directly to the author's CSC column.
                    for i, source in enumerate(original):
                        start, end = data.X.indptr[i:i+2]
                        lo, hi = ptr[source:source+2]
                        np.testing.assert_array_equal(data.X.indices[start:end], index[lo:hi])
                        np.testing.assert_array_equal(data.X.data[start:end], counts[lo:hi])
                    report = inspect(path, options={'donorColumn':'Donor_of_Origin','cellTypeColumn':'Celltype_Annotation'})
                    qc = report['qc']
                    self.assertEqual(qc['mitoFeatures'], 0)
                    detected = np.asarray((data.X > 0).sum(axis=1)).ravel()
                    keep = (detected >= 200) & (detected <= 6000)
                    self.assertEqual(qc['retained'], keep.sum())
                    tab = pd.crosstab(meta.Donor_of_Origin[keep], meta.Celltype_Annotation[keep])
                    self.assertEqual(tab.shape, (10,8))  # seven assigned types and the NA token
                    comp = qc['composition']
                    self.assertEqual(comp['missingDonor'], 0)
                    self.assertEqual({r['donor'] for r in comp['rows']},set(tab.index))
                    for row in comp['rows']:
                        author = tab.loc[row['donor']]
                        self.assertEqual(row['counts'], author[comp['types']].tolist())
                        self.assertEqual(row['missing'], author['NA'])
                        self.assertEqual(row['retained'], author.sum())
