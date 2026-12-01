"""Compare a restored STAMP QC export to a direct sparse-matrix calculation."""
import json
import sys
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd


def verify(source, output, report_path):
    original, exported = ad.read_h5ad(source), ad.read_h5ad(output)
    report = json.loads(Path(report_path).read_text())
    totals = np.asarray(original.X.sum(axis=1)).ravel()
    genes = np.asarray((original.X > 0).sum(axis=1)).ravel()
    np.testing.assert_array_equal(totals, original.obs.nCount_RNA)
    np.testing.assert_array_equal(genes, original.obs.nFeature_RNA)
    mt = original.var_names.str.upper().str.startswith('MT-')
    mito = np.asarray(original.X[:, mt].sum(axis=1)).ravel()
    keep = (totals > 0) & (genes >= 200) & (genes <= 6000) & (mito * 100 <= totals * 20)
    reference = original[keep]
    np.testing.assert_array_equal(exported.obs_names, reference.obs_names)
    np.testing.assert_array_equal(exported.var_names, reference.var_names)
    assert (reference.X != exported.X).nnz == 0
    pd.testing.assert_frame_equal(reference.obs, exported.obs[reference.obs.columns], check_categorical=False)
    labels = reference.obs.deposited_cluster.astype('string')
    assigned = labels[labels.str.strip().ne('').fillna(False)]
    counts = assigned.value_counts().sort_index()
    missing = len(labels) - len(assigned)
    assert report['qc']['composition'] == {
        'status':'sample', 'types':counts.index.tolist(), 'counts':counts.tolist(),
        'retained':int(keep.sum()), 'missing':missing,
    }
    assert dict(exported.uns['stamp_preparation']['input_sha256']) == dict(original.uns['stamp_preparation']['input_sha256'])
    print(f'{Path(source).stem}: {len(labels)} retained, {len(counts)} clusters, {missing} missing', flush=True)


if __name__ == '__main__':
    verify(*sys.argv[1:])
