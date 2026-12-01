"""Independent input-to-H5AD comparison for the optional GEO PBMC recipes."""
import gzip
import os
import unittest
from pathlib import Path


@unittest.skipUnless(os.getenv('CAUSALMED_TEST_PBMC_INPUTS'), 'Set the path to the raw GEO counts')
class PublicPairTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv('CAUSALMED_TEST_PBMC_PAIR'), 'Set the path to the original two cohorts')
    def test_original_counts_barcodes_features_and_row_selection(self):
        self.compare_libraries(Path(os.environ['CAUSALMED_TEST_PBMC_PAIR']), False)

    @unittest.skipUnless(os.getenv('CAUSALMED_TEST_PBMC_ARMS'), 'Set the path to the paired study arms')
    def test_paired_arms_counts_barcodes_features_and_row_selection(self):
        self.compare_libraries(Path(os.environ['CAUSALMED_TEST_PBMC_ARMS']), True)

    def compare_libraries(self, directory, paired):
        import anndata as ad
        import h5py
        import numpy as np
        import pandas as pd
        from scipy import io, sparse

        src = Path(os.environ['CAUSALMED_TEST_PBMC_INPUTS'])
        arms = [
            ('GSE303537', 'no-CD3-CD28_no-CBD_no-TAC', [('GSM9129490', 'H002'), ('GSM9129496', 'H005')]),
            ('GSE226572', 'IFN-beta', [('GSM7079700', 'D34'), ('GSM7079708', 'D38')]),
        ]
        if paired:
            arms.extend([
                ('GSE303537', 'CD3-CD28_no-CBD_no-TAC', [('GSM9129491', 'H002'), ('GSM9129497', 'H005')]),
                ('GSE226572', 'IFN-beta-0h', [('GSM7079694', 'D34'), ('GSM7079702', 'D38')]),
            ])
        for study, treatment, samples in arms:
            stem = f'{study}-{treatment}' if paired else study
            # The independent reference holds one raw library at a time.
            data = ad.read_h5ad(directory / f'{stem}.h5ad', backed='r')
            try:
                self.assertEqual(set(data.obs['perturbation']), {treatment})
                self.assertEqual(set(data.obs['sample']), {gsm for gsm, _ in samples})
                for gsm, donor in samples:
                    with self.subTest(gsm=gsm):
                        if study == 'GSE303537':
                            raw = io.mmread(next(src.glob(f'{gsm}_*matrix.mtx.gz'))).T.tocsr()
                            table = pd.read_csv(next(src.glob(f'{gsm}_*features.tsv.gz')), header=None,
                                                sep='\t', keep_default_na=False)
                            ids, symbols = table[0], table[1]
                            with gzip.open(next(src.glob(f'{gsm}_*barcodes.tsv.gz')), 'rt') as f:
                                all_labels = [line.strip() for line in f]
                        else:
                            with h5py.File(next(src.glob(f'{gsm}_*.h5'))) as f:
                                m = f['matrix']
                                raw = sparse.csc_matrix((m['data'][:], m['indices'][:], m['indptr'][:]),
                                                        shape=tuple(m['shape'][:])).T
                                ids, symbols = m['features/id'].asstr()[:], m['features/name'].asstr()[:]
                                all_labels = m['barcodes'][:]
                        np.testing.assert_array_equal(data.var_names, ids)
                        np.testing.assert_array_equal(data.var['name'], symbols)
                        keep = np.flatnonzero(np.asarray((raw > 0).sum(axis=1)).ravel() >= 750)
                        selected = np.flatnonzero(data.obs['sample'] == gsm)
                        obs = data.obs.iloc[selected]
                        np.testing.assert_array_equal(obs['source_row'], keep)
                        labels = np.asarray([all_labels[i] for i in keep], dtype=str)
                        np.testing.assert_array_equal(obs['barcode'], labels)
                        np.testing.assert_array_equal(obs.index, [f'{gsm}:{bc}' for bc in labels])
                        self.assertEqual(set(obs['donor']), {donor})
                        for start in range(0, len(keep), 512):
                            part = slice(start, start + 512)
                            self.assertEqual((raw[keep[part]] != data.X[selected[part]]).nnz, 0)
                        del raw, all_labels
            finally:
                data.file.close()
