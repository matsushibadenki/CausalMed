"""Create two 24-hour PBMC arms from the Lawlor author deposit on the HCA portal."""
import argparse
from contextlib import contextmanager
import gzip
import hashlib
import os
from pathlib import Path
import tempfile

import anndata as ad
import numpy as np
import pandas as pd
from scipy import sparse

PROJECT = 'https://explore.data.humancellatlas.org/projects/efea6426-510a-4b60-9a19-277e52bfa815'
RNA = 'CZI.PBMC.RNA.matrix.Rds'
ANNOTATIONS = 'CZI.PBMC.cell.annotations.csv'
DIGESTS = {RNA: 'c6c1b29e8737085d89f2af35c23fb9ce0e189369e65061f18cfe8532bd1e80c5',
           ANNOTATIONS: '76a6548089867687461603ed0031ba02f9203885cd8a623b7497bdceccaf7229'}
ARMS = ('Baseline', 'CD3_CD28')


@contextmanager
def read_matrix(path, scratch):
    """Use rdata's R object parser and map the large sparse slots on disk."""
    from rdata.parser import DEFAULT_ALTREP_MAP
    from rdata.parser._xdr import ParserXDR

    class MatrixParser(ParserXDR):
        def _parse_array_values(self, dtype, length):
            dtype = np.dtype(dtype)
            chunk = 1024 * 1024 // dtype.itemsize
            if length <= chunk:
                return super()._parse_array_values(dtype, length)
            with tempfile.TemporaryFile(dir=scratch) as tmp:
                result = np.memmap(tmp, mode='w+', dtype=dtype, shape=(length,))
            for start in range(0, length, chunk):
                n = min(chunk, length - start)
                result[start:start+n] = super()._parse_array_values(dtype, n)
            return result

        def parse_nullable_int_array(self, **kwargs):
            # dgCMatrix dimensions, indices and pointers must all be non-missing.
            values = self._parse_array(np.int32)
            for start in range(0, len(values), 262144):
                if (values[start:start+262144] == np.iinfo(np.int32).min).any():
                    raise ValueError('Missing integer in count matrix structure')
            return values

    with gzip.open(path, 'rb') as stream:
        if stream.read(2) != b'X\n':
            raise ValueError('Expected XDR RDS')
        parser = MatrixParser(memoryview(b''), expand_altrep=False, altrep_constructor_dict=DEFAULT_ALTREP_MAP)
        parser.file = stream
        obj = parser.parse_all().object
        parser.check_complete()
    slots = {}
    node = obj.attributes
    while node.value is not None:
        value, node_next = node.value
        slots[node.tag.value.value.decode()] = value.value
        node = node_next
    if slots['class'][0].value != b'dgCMatrix':
        raise ValueError('Expected an R Matrix dgCMatrix')
    features, cells = [pd.Index([item.value.decode() for item in axis.value]) for axis in slots['Dimnames']]
    shape = tuple(slots['Dim'])
    ptr, indices, counts = (slots[k] for k in ('p', 'i', 'x'))
    if (shape != (len(features), len(cells)) or not cells.is_unique or len(ptr) != len(cells)+1
            or ptr[0] != 0 or ptr[-1] != len(indices) or len(indices) != len(counts)
            or (np.diff(ptr) < 0).any()):
        raise ValueError('Invalid cell or sparse-matrix axes')
    yield features, cells, ptr, indices, counts


def read_annotations(path, cells):
    table = pd.read_csv(path, index_col=0, keep_default_na=False, dtype=str)
    if not table.index.is_unique or len(table) != len(cells) or not cells.isin(table.index).all():
        raise ValueError('Expected an exact one-to-one match on the complete run-prefixed barcode')
    table = table.loc[cells].copy()
    table['Celltype_Annotation'] = pd.Categorical(table['Celltype_Annotation'].replace('NA', None))
    return table


def select_counts(rows, ptr, indices, counts, n_genes):
    lengths = ptr[rows+1] - ptr[rows]
    offsets = np.empty(len(rows)+1, dtype=np.int64)
    offsets[0] = 0
    np.cumsum(lengths, dtype=np.int64, out=offsets[1:])
    data = np.empty(offsets[-1], dtype=np.int32)
    genes = np.empty_like(data)
    for i, row in enumerate(rows):
        source = slice(ptr[row], ptr[row+1])
        target = slice(offsets[i], offsets[i+1])
        values = counts[source]
        if not ((values >= 0) & (values <= np.iinfo(np.int32).max) & (values == np.floor(values))).all():
            raise ValueError('Expected nonnegative integer RNA counts')
        data[target] = values
        genes[target] = indices[source]
    matrix = sparse.csr_matrix((data, genes, offsets), shape=(len(rows), n_genes))
    matrix.check_format(full_check=True)
    if not matrix.has_canonical_format:
        raise ValueError('Unexpected feature ordering or duplicate entries')
    return matrix


def prepare(source, output):
    for name, expected in DIGESTS.items():
        with (source / name).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError(f'Unexpected source digest: {name}')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        stage = Path(scratch) / 'arms'
        stage.mkdir()
        with read_matrix(source / RNA, scratch) as (features, cells, ptr, indices, counts):
            annotations = read_annotations(source / ANNOTATIONS, cells)
            for arm in ARMS:
                selected = ((annotations['HTO_Classification'] == arm) & (annotations['HTO_Barcodes'] == arm)
                            & (annotations['Demuxlet_Classification'] == 'SNG'))
                rows = np.flatnonzero(selected)
                obs = annotations.iloc[rows].copy()
                obs['source_column'] = rows
                obs['condition'] = 'PBMC'
                if obs.empty or obs.Donor_of_Origin.isin(['', 'NA']).any():
                    raise ValueError(f'Missing donor or empty arm: {arm}')
                data = ad.AnnData(select_counts(rows, ptr, indices, counts, len(features)), obs=obs,
                                  var=pd.DataFrame(index=features))
                data.uns['lawlor_preparation'] = {
                    'recipe_version': 1, 'source': PROJECT, 'publication': '10.3389/fimmu.2021.636720',
                    'hours_in_culture': 24, 'arm': arm, 'digests': DIGESTS,
                    'selection': 'HTO_Barcodes and HTO_Classification equal arm; Demuxlet_Classification=SNG',
                    'cell_type': 'Original Celltype_Annotation; deposited NA is missing',
                    'source_column': 'zero-based column in the deposited RNA dgCMatrix',
                }
                data.write_h5ad(stage / f'Lawlor-{arm}.h5ad', compression='gzip', compression_opts=1)
                print(f'{arm}: {len(obs)} cells, {obs.Donor_of_Origin.nunique()} donors, '
                      f'{obs.Celltype_Annotation.notna().sum()} cells with author labels', flush=True)
        os.rename(stage, output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path, help='New directory for the two H5ADs')
    args = parser.parse_args()
    prepare(args.source, args.output)
