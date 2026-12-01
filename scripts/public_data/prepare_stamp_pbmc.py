"""Prepare four separate author-deposited STAMP PBMC samples. See docs/STAMP_PBMC.md."""
import argparse
import gzip
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd
from scipy import io

HERE = Path(__file__).resolve().parent
ARMS = {'GSM8814956': 'aCD3aCD28_24h_r1', 'GSM8814957': 'aCD3aCD28_24h_r2',
        'GSM8814960': 'ctrl_24h_r1', 'GSM8814961': 'ctrl_24h_r2'}
DIGESTS = json.loads((HERE / 'stamp_24h_sha256.json').read_text())
CLUSTER = 'RNA_nbclust_15556049.cdbc.4d77.a26d.acf08f485c20_1_clusters'


def urls():
    for name in DIGESTS:
        yield f'https://ftp.ncbi.nlm.nih.gov/geo/samples/GSM8814nnn/{name[:10]}/suppl/{name}'


def read_axis(path):
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        labels = pd.Index([line.rstrip('\r\n') for line in stream])
    if not labels.is_unique or '' in labels:
        raise ValueError(f'Invalid identifiers in {path.name}')
    return labels


def prepare_sample(source, stage, scratch, rscript, accession, sample):
    stem = accession + '_Stamp_C_13a_' + sample
    digests = {k:v for k,v in DIGESTS.items() if k.startswith(stem)}
    if len(digests) != 4:
        raise ValueError('Incomplete input manifest')
    for name, expected in digests.items():
        with (source / name).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError(f'Source digest changed: {name}')
    qs = scratch / 'sample.qs'
    with gzip.open(source / (stem+'.qs.gz'), 'rb') as src, qs.open('wb') as dst:
        shutil.copyfileobj(src, dst)
    table, schema = scratch / 'coldata.tsv', scratch / 'columns.txt'
    subprocess.run([rscript, '--vanilla', str(HERE / 'stamp_coldata.R'), str(qs), str(table), str(schema)], check=True)
    obs = pd.read_csv(table, sep='\t', index_col='barcode', keep_default_na=False)
    cells = read_axis(source / (stem+'_barcodes.tsv.gz'))
    genes = read_axis(source / (stem+'_features.tsv.gz'))
    if (not obs.index.is_unique or len(obs)!=len(cells) or not cells.isin(obs.index).all()
            or set(obs['sample']) != {sample}):
        raise ValueError('Sample or barcode mismatch between QS and matrix')
    obs = obs.loc[cells].copy()
    obs.index.name = 'barcode'
    obs['deposited_cluster'] = pd.Categorical(obs.deposited_cluster.replace('', None))
    obs['accession'] = accession
    obs['replicate'] = sample.rsplit('_',1)[1]
    obs['condition'] = 'PBMC'
    obs['perturbation'] = sample.split('_',1)[0]
    x = io.mmread(source / (stem+'_matrix.mtx.gz')).T.tocsr()
    if (x.shape != (len(cells),len(genes)) or x.dtype.kind not in 'iu' or x.data.min() < 0
            or x.data.max() > np.iinfo(np.int32).max):
        raise ValueError('Invalid count matrix')
    if (not np.array_equal(np.asarray(x.sum(axis=1)).ravel(),obs.nCount_RNA)
            or not np.array_equal(np.asarray((x>0).sum(axis=1)).ravel(),obs.nFeature_RNA)):
        raise ValueError('RNA matrix disagrees with per-cell QS counts')
    adata = ad.AnnData(x.astype(np.int32), obs=obs, var=pd.DataFrame(index=genes))
    adata.uns['stamp_preparation'] = {
        'recipe_version':1, 'series':'GSE290466', 'accession':accession, 'sample':sample,
        'hours_in_culture':24, 'assay':'CosMx Human Universal Cell Characterization RNA Panel',
        'source_url':f'https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={accession}',
        'input_sha256':digests, 'cluster_source_column':CLUSTER,
        'source_coldata_columns':schema.read_text().splitlines(),
        'donor_status':'unverified', 'author_final_cell_type_status':'not identified in deposited colData',
    }
    adata.write_h5ad(stage / f'{accession}.h5ad', compression='gzip', compression_opts=1)
    print(f'{accession}: {adata.n_obs} cells, {adata.n_vars} features, {obs.deposited_cluster.nunique()} deposited clusters',flush=True)


def prepare(source, output, rscript):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        scratch = Path(directory)
        stage = scratch / 'samples'
        stage.mkdir()
        for accession, sample in ARMS.items():
            prepare_sample(source, stage, scratch, rscript, accession, sample)
        stage.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--urls', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--rscript', default='Rscript')
    args = parser.parse_args()
    if args.urls:
        print('\n'.join(urls()))
    elif args.source and args.output:
        prepare(args.source, args.output, args.rscript)
    else:
        parser.error('Supply --source and --output, or --urls')
