"""Prepare two research H5AD cohorts from the exact GEO count distributions.

Run with the worker Python. See docs/PBMC_STUDY_PAIR.md for sample selection.
"""
import argparse
import gzip
import hashlib
import json
from itertools import groupby
from operator import itemgetter
import tempfile
from pathlib import Path

import anndata as ad
import h5py
import numpy as np
import pandas as pd
from scipy import sparse


# Accession, original donor label, file prefix and per-file SHA-256.
CONTROL = {
    'GSM9129490': ('H002', 'H002_P2_1', (
        'd21527c94b576e5585002361f04a173c2bd06f2ab416ecb651173b60828dc6dd',
        'a698fb66875f9f5c2c19a83bd95193d2cef39168436495505041941b55c24a3f',
        'd53c304faa1a6c3349a533bc1d4dd5e5d8203bceab878229b40bbd1c289a701c')),
    'GSM9129496': ('H005', 'H005_P2_1', (
        'dc38e187a6350b21c12f05f3f285e4f5d0b50a579f0f4ee3cd38bbb4ed47601c',
        'a698fb66875f9f5c2c19a83bd95193d2cef39168436495505041941b55c24a3f',
        '16a178195791439c325a063d4827d803ac4f3fc7a1b1e33e9e2cb293d9cb5a05'))}
STIMULATED = {
    'GSM7079700': ('D34', 'D34_24h', ('5731cb493091587f32437985a886f373bf6996b8f6d5e4fb4701fc0c5b6137bc',)),
    'GSM7079708': ('D38', 'D38_24h', ('40de0b801e6a6f59faf4c237e56adf80aca8ab760d50e6fea520c64290642d98',))}
MIN_GENES = 750

CD3_CD28 = {
    'GSM9129491': ('H002', 'H002_P2_2', (
        '0e679303c2f8b28dc4d51139144dd67d7bac13a5d80c889c95d2674c56245774',
        'a698fb66875f9f5c2c19a83bd95193d2cef39168436495505041941b55c24a3f',
        'cbbc127a6d0502fa1f83c3e068ea252fae27f0b495664e034b564f7250f2b2db')),
    'GSM9129497': ('H005', 'H005_P2_2', (
        '823576fbbed040f56c8a4a25cd8b363855e29a8645444bb4b490fff8d4311522',
        'a698fb66875f9f5c2c19a83bd95193d2cef39168436495505041941b55c24a3f',
        '367a914dbed0916668228c46e9579439d34818a3fe5835c9a746826cb21e9b8c'))}
ZERO_HOUR = {
    'GSM7079694': ('D34', 'D34_0h', ('f2e31955abc0b901bb90ec05286200e6fd7b2364cea4086380ffec1b0d31dfc9',)),
    'GSM7079702': ('D38', 'D38_0h', ('d3c522f89ee6e7e8287d62745e780d12f558b3714f34de04943fc281665ced08',))}


def inputs(paired_arms=False):
    mtx = ('barcodes.tsv.gz', 'features.tsv.gz', 'matrix.mtx.gz')
    h5 = ('raw_feature_bc_matrix.h5',)
    arms = [('GSE303537', 'no-CD3-CD28_no-CBD_no-TAC', CONTROL, mtx),
            ('GSE226572', 'IFN-beta', STIMULATED, h5)]
    if paired_arms:
        arms.extend([('GSE303537', 'CD3-CD28_no-CBD_no-TAC', CD3_CD28, mtx),
                     ('GSE226572', 'IFN-beta-0h', ZERO_HOUR, h5)])
    for series, treatment, samples, extensions in arms:
        for gsm, (donor, prefix, hashes) in samples.items():
            files = {f'{gsm}_{prefix}_{ext}': sha for ext, sha in zip(extensions, hashes, strict=True)}
            yield series, treatment, gsm, donor, files


def url(name):
    gsm = name.split('_')[0]
    return f'https://ftp.ncbi.nlm.nih.gov/geo/samples/{gsm[:-3]}nnn/{gsm}/suppl/{name}'


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def keep_rows(block):
    block.sum_duplicates()
    block.eliminate_zeros()
    if block.dtype.kind not in 'iu' or np.any(block.data < 0):
        raise ValueError('Expected nonnegative integer counts')
    rows = np.flatnonzero(np.diff(block.indptr) >= MIN_GENES)
    return rows, block[rows]


def read_h5(path):
    matrices, kept, labels = [], [], []
    with h5py.File(path, 'r') as f:
        m = f['matrix']
        var = pd.DataFrame({key: m['features'][key].asstr()[:] for key in ('id', 'name', 'feature_type')})
        genes, cells = map(int, m['shape'][:])
        # Each 10x CSC column is one barcode, equivalent to a CSR cell row.
        for start in range(0, cells, 8192):
            end = min(start + 8192, cells)
            ptr = m['indptr'][start:end + 1]
            if np.max(np.diff(ptr)) < MIN_GENES:
                continue
            span = slice(ptr[0], ptr[-1])
            block = sparse.csr_matrix((m['data'][span], m['indices'][span], ptr - ptr[0]),
                                      shape=(end - start, genes))
            rows, counts = keep_rows(block)
            if rows.size:
                matrices.append(counts)
                kept.extend(start + rows)
                labels.extend(m['barcodes'].asstr()[start:end][rows])
    return sparse.vstack(matrices, format='csr'), var, kept, labels, cells


def read_mtx(barcodes, features, matrix):
    var = pd.read_csv(features, sep='\t', header=None, names=['id', 'name', 'feature_type'], keep_default_na=False)
    kept, matrices = [], []
    with gzip.open(matrix, 'rb') as stream:
        if stream.readline().strip() != b'%%MatrixMarket matrix coordinate integer general':
            raise ValueError('Expected integer coordinate Matrix Market file')
        line = next(line for line in stream if not line.startswith(b'%'))
        genes, cells, entries = map(int, line.split())
        if genes != len(var):
            raise ValueError('Feature table length differs from matrix')
        # The pinned Cell Ranger files are sorted by barcode. Carry the final
        # barcode across chunk boundaries so a cell is never counted twice.
        chunks = pd.read_csv(stream, sep=' ', header=None, dtype=np.int32, chunksize=500_000)
        carry = np.empty((0, 3), dtype=np.int32)
        seen = 0

        def append(coords):
            gene, cell, value = coords.T
            first, last = int(cell[0]), int(cell[-1])
            block = sparse.csr_matrix((value, (cell - first, gene - 1)), shape=(last - first + 1, genes))
            rows, counts = keep_rows(block)
            if rows.size:
                kept.extend(rows + first - 1)
                matrices.append(counts)

        for chunk in chunks:
            seen += len(chunk)
            coords = np.concatenate((carry, chunk.to_numpy()))
            col = coords[:, 1]
            if col[0] < 1 or col[-1] > cells or (col[1:] < col[:-1]).any():
                raise ValueError('Unexpected barcode order')
            split = np.searchsorted(col, col[-1])
            if split:
                append(coords[:split])
            carry = coords[split:].copy()
        if seen != entries:
            raise ValueError('Matrix entry count mismatch')
        if carry.size:
            append(carry)
    wanted = set(kept)
    with gzip.open(barcodes, 'rt') as stream:
        labels = [label.rstrip('\n') for i, label in enumerate(stream) if i in wanted]
    return sparse.vstack(matrices, format='csr'), var, kept, labels, cells


def prepare(source, output, paired_arms=False):
    # Build privately, then publish the complete pair together.
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / 'cohorts'
        stage.mkdir()
        reference = None
        for (series, treatment), samples in groupby(inputs(paired_arms), key=itemgetter(0, 1)):
            libraries = []
            for _, _, gsm, donor, files in samples:
                paths = [source / name for name in files]
                if any(digest(path) != files[path.name] for path in paths):
                    raise ValueError(f'{gsm}: source SHA-256 mismatch')
                counts, var, rows, barcodes, total = read_h5(paths[0]) if len(paths) == 1 else read_mtx(*paths)
                if not var.id.is_unique or not var.feature_type.eq('Gene Expression').all():
                    raise ValueError(f'{gsm}: invalid expression feature table')
                if reference is None:
                    reference = var
                else:
                    pd.testing.assert_frame_equal(reference, var)
                obs = pd.DataFrame(dict(barcode=barcodes, source_row=np.asarray(rows), donor=donor,
                                        sample=gsm, condition='PBMC', perturbation=treatment),
                                   index=[f'{gsm}:{b}' for b in barcodes])
                if not obs.index.is_unique:
                    raise ValueError(f'{gsm}: duplicate selected barcodes')
                provenance = dict(study=series, donor=donor, input_barcodes=total, selected=len(obs),
                                  files=files, urls={name: url(name) for name in files})
                libraries.append((ad.AnnData(counts, obs=obs, var=var.set_index('id')), gsm, provenance))
            combined = ad.concat([a for a, _, _ in libraries], merge='same')
            combined.uns['geo_preparation'] = dict(min_detected_genes=MIN_GENES, version=1,
                inputs_json=json.dumps({s: p for _, s, p in libraries}, sort_keys=True))
            stem = f'{series}-{treatment}' if paired_arms else series
            path = stage / f'{stem}.h5ad'
            combined.write_h5ad(path, compression='gzip')
            print(stem, combined.shape, digest(path), flush=True)
            del combined
        stage.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--urls', action='store_true', help='Print the GEO download URLs')
    parser.add_argument('--paired-arms', action='store_true', help='Prepare both arms for the same donors in each study')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.urls:
        for *_, files in inputs(args.paired_arms):
            for filename in files:
                print(url(filename))
    elif args.source and args.output:
        prepare(args.source, args.output, args.paired_arms)
    else:
        parser.error('Use --urls or provide --source and --output')
