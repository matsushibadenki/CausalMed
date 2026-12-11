import tempfile
import unittest
from pathlib import Path
import anndata as ad
import numpy as np
import pandas as pd
from scipy import sparse
from causalmed_worker.h5ad import inspect
from causalmed_worker.outcome import inspect_outcome

class OutcomeTests(unittest.TestCase):
    def fixture(self, root, encoding='csr'):
        x = np.array([[1, 3], [3, 1], [0, 2], [2, 2]], dtype=np.float32)
        a = ad.AnnData(sparse.csr_matrix(x) if encoding == 'csr' else sparse.csc_matrix(x) if encoding == 'csc' else x,
                       obs=pd.DataFrame({'donor':['a','a','b','b']}, index=['c0','c1','c2','c3']),
                       var=pd.DataFrame(index=['G','MT-X']))
        path = root/'test.h5ad'
        a.write_h5ad(path)
        report = inspect(path, options={'donorColumn':'donor','minGenes':0,'maxMitoPct':None}, artifact_dir=root/'qc')
        obs = dict(qcId=report['selection']['id'], manifestSha256=report['selection']['manifestSha256'],retained=4,missingRetained=0,donors=[dict(label='a',retained=2),dict(label='b',retained=2)])
        ctx = dict(spec=dict(featureId='G',featureColumn='_index'), inputs=[dict(sourceSha256=report['sha256'],cohort=dict(observation=obs))])
        jobs = [dict(path=str(path),selectionDir=str(root/'qc'),selection=report['selection'])]
        return x, ctx, jobs

    def test_dense_csr_csc_equal_donor_means_and_missing_feature(self):
        hashes=[]
        for encoding in ('dense','csr','csc'):
            with self.subTest(encoding=encoding), tempfile.TemporaryDirectory() as tmp:
                x, ctx, jobs = self.fixture(Path(tmp),encoding)
                r = inspect_outcome(ctx,'a'*64,jobs)['inputs'][0]
                self.assertEqual(r['issues'],[])
                expected=np.log1p(x[:,0]/x.sum(axis=1)*10000)
                np.testing.assert_allclose([d['mean'] for d in r['donors']], [expected[:2].mean(),expected[2:].mean()],rtol=1e-7)
                self.assertEqual([d['cells'] for d in r['donors']],[2,2])
                hashes.append(r['featureSpaceSha256'])
                ctx['spec']['featureId']='absent'
                r=inspect_outcome(ctx,'b'*64,jobs)['inputs'][0]
                self.assertEqual(r['issues'],['feature_missing'])
                self.assertEqual(r['donors'],[])
        self.assertEqual(len(set(hashes)),1)

    def test_changed_selection_and_source_abstain(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); _, ctx, jobs=self.fixture(root)
            (root/'qc'/'cells.npz').write_bytes(b'changed')
            self.assertEqual(inspect_outcome(ctx,'a'*64,jobs)['inputs'][0]['issues'],['selection_changed'])
            Path(jobs[0]['path']).write_bytes(b'changed')
            self.assertEqual(inspect_outcome(ctx,'a'*64,jobs)['inputs'][0]['issues'],['file_changed'])

    def test_backed_csr_feature_skips_excluded_spans_and_preserves_duplicate_arithmetic(self):
        import h5py
        from anndata.io import sparse_dataset
        from unittest.mock import patch
        from causalmed_worker.outcome import _csr_feature_reader

        mask = np.array([True, False, True, True])
        for dtype, values in [('float32', [2**24, 100, 1, -(2**24)]),
                              ('uint8', [250, 100, 10, 1]),
                              ('int32', [11, 100, 2, 7])]:
            with self.subTest(dtype=dtype), tempfile.TemporaryDirectory() as tmp:
                with h5py.File(Path(tmp) / 'csr.h5', 'w') as h5:
                    h5.attrs['h5sparse_format'] = 'csr'
                    h5.attrs['h5sparse_shape'] = (4, 4)
                    h5.create_dataset('indptr', data=[0, 4, 1004, 1004, 1006], dtype='uint64')
                    h5.create_dataset('indices', data=[3, 1, 3, 3] + [3]*1000 + [3, 1],
                                      dtype='int32', chunks=(16,), compression='gzip')
                    h5.create_dataset('data', data=values + [1]*1000 + [5, 1],
                                      dtype=dtype, chunks=(16,), compression='gzip')
                    matrix = sparse_dataset(h5)
                    expected = matrix[:, 3:4].toarray().ravel()[mask]
                    read = _csr_feature_reader(matrix, 3, read_bytes=16)
                    original_read = h5py.Dataset.__getitem__
                    reads = []

                    def track(dataset, key):
                        block = original_read(dataset, key)
                        if dataset.name in ('/data', '/indices'):
                            reads.append((dataset.name, key.start, key.stop, block.nbytes))
                        return block

                    with patch.object(h5py.Dataset, '__getitem__', track):
                        result = read(0, mask)
                    np.testing.assert_array_equal(result, expected)
                    self.assertTrue(reads)
                    self.assertTrue(all(stop <= 4 or start >= 1004 for _, start, stop, _ in reads))
                    self.assertLessEqual(max(size for _, _, _, size in reads), 16)

    def test_backed_csc_reads_one_column_once_across_row_groups(self):
        import h5py
        from anndata.io import sparse_dataset
        from unittest.mock import patch
        from causalmed_worker.outcome import _csc_feature_reader, retained_row_index, scratch_vector

        # The same retained row has duplicates in different tiles. Their
        # float32 sum depends on preserving storage order.
        kept = np.zeros(64, dtype=bool)
        kept[[0, 1, 31, 63]] = True
        with tempfile.TemporaryDirectory() as tmp, h5py.File(Path(tmp) / 'csc.h5', 'w') as h5:
            h5.attrs['encoding-type'] = 'csc_matrix'
            h5.attrs['shape'] = (64, 4)
            h5.create_dataset('indptr', data=[0, 2, 13, 13, 13], dtype='int64')
            h5.create_dataset('indices', data=[1, 63, 63, 0, 31, 0, 4, 0, 63, 7, 2, 31, 7],
                              dtype='int32', chunks=(4,), compression='gzip')
            h5.create_dataset('data', data=[5, 4, 8, 2**24, 2, 1, 9, -(2**24), 6, 4, 3, 7, 1],
                              dtype='float32', chunks=(4,), compression='gzip')
            matrix = sparse_dataset(h5)
            blocks = [(start, kept[start:start + 16]) for start in range(0, len(kept), 16)]
            expected = np.concatenate([
                matrix[start:start + len(mask), 1:2].toarray().ravel()[mask]
                for start, mask in blocks if mask.any()
            ])
            original_read = h5py.Dataset.__getitem__
            for budget, compact in ((16, True), (64, True), (96, False), (512, False)):
                with self.subTest(budget=budget):
                    reads = {'/indices': [], '/data': [], '/indptr': []}

                    def track(dataset, key):
                        result = original_read(dataset, key)
                        reads[dataset.name].append((key.start, key.stop, result.nbytes))
                        return result

                    with (patch.object(h5py.Dataset, '__getitem__', track),
                          patch('causalmed_worker.outcome.retained_row_index', wraps=retained_row_index) as index,
                          patch('causalmed_worker.outcome.scratch_vector', wraps=scratch_vector) as values):
                        read = _csc_feature_reader(matrix, 1, kept, 4, read_bytes=budget)
                        actual = np.concatenate([read(start, mask) for start, mask in blocks if mask.any()])
                    np.testing.assert_array_equal(actual, expected)
                    self.assertEqual(index.called, compact)
                    if compact:
                        self.assertEqual(index.call_args.kwargs['count'], 4)
                        self.assertEqual(values.call_args.args[0], 4)
                        self.assertEqual(values.call_args.kwargs['memory_limit'], budget if budget == 64 else 0)
                    self.assertEqual(reads['/indptr'], [(1, 3, 16)])
                    self.assertEqual(sum(end - start for start, end, _ in reads['/indices']), 11)
                    for key in ('/indices', '/data'):
                        self.assertTrue(all(2 <= start < end <= 13 and size <= budget
                                            for start, end, size in reads[key]))
                        self.assertTrue(all(a[1] <= b[0] for a, b in zip(reads[key], reads[key][1:])))

    def test_sparse_csc_value_reads_select_only_retained_positions(self):
        import h5py
        from unittest.mock import patch
        from causalmed_worker.outcome import _csc_retained_values, _read_csc_value_points

        source = np.arange(33000, dtype=np.int32)
        sparse_mask = np.zeros(32768, dtype=bool)
        sparse_mask[::5] = True  # spans two native point batches
        contiguous = np.zeros(32768, dtype=bool)
        contiguous[102:112] = True
        dense = np.ones(32768, dtype=bool)
        dense[0] = False
        first, stop = 17, 32785
        with tempfile.TemporaryDirectory() as tmp, h5py.File(Path(tmp) / 'values.h5', 'w') as h5:
            for compression in (None, 'gzip'):
                data = h5.create_dataset(str(compression), data=source, compression=compression)
                old_read = h5py.Dataset.__getitem__
                for mask in (sparse_mask, contiguous, dense, np.zeros_like(dense)):
                    with self.subTest(compression=compression, retained=int(mask.sum())):
                        slices = []

                        def track(dataset, key):
                            slices.append(key)
                            return old_read(dataset, key)

                        with (patch.object(h5py.Dataset, '__getitem__', track),
                              patch('causalmed_worker.outcome._read_csc_value_points',
                                    wraps=_read_csc_value_points) as points):
                            actual = _csc_retained_values(data, first, stop, mask)
                        np.testing.assert_array_equal(actual, source[first:stop][mask])
                        if mask is sparse_mask:
                            points.assert_called_once()
                            np.testing.assert_array_equal(points.call_args.args[1], first + np.flatnonzero(mask))
                            self.assertEqual(slices, [])
                        else:
                            points.assert_not_called()
                            expected = ([slice(first + 102, first + 112)] if mask is contiguous
                                        else [slice(first, stop)] if mask is dense else [])
                            self.assertEqual(slices, expected)

    def test_saved_qc_matrix_is_used_for_layers_and_both_raw_layouts(self):
        import h5py
        for layout in ('layer:counts', 'raw', 'raw-dot'):
            with self.subTest(layout=layout), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _, ctx, _ = self.fixture(root)
                path = root / 'test.h5ad'
                data = ad.read_h5ad(path)
                counts = sparse.csr_matrix([[2, 2], [1, 3], [4, 4], [0, 2]])
                if layout.startswith('layer:'):
                    data.layers['counts'] = counts
                    key = layout
                else:
                    data.raw = ad.AnnData(counts, obs=data.obs, var=pd.DataFrame(index=['RAW-G', 'MT-R']))
                    ctx['spec']['featureId'] = 'RAW-G'
                    key = 'raw'
                data.write_h5ad(path)
                if layout == 'raw-dot':
                    with h5py.File(path, 'r+') as handle:
                        handle.move('raw/X', 'raw.X')
                        handle.move('raw/var', 'raw.var')
                        del handle['raw']
                directory = root / 'selected'
                options = {'matrix': key, 'donorColumn': 'donor', 'minGenes': 0, 'maxMitoPct': None}
                report = inspect(path, options=options, artifact_dir=directory)
                selection = report['selection']
                source = ctx['inputs'][0]
                source['sourceSha256'] = report['sha256']
                source['cohort']['observation'].update(qcId=selection['id'], manifestSha256=selection['manifestSha256'])
                job = dict(path=path, selectionDir=directory, selection=selection)
                row = inspect_outcome(ctx, 'a' * 64, [job])['inputs'][0]
                self.assertEqual(row['issues'], [])
                self.assertEqual(row['matrix'], key)
                values = np.log1p(np.array([0.5, 0.25, 0.5, 0]) * 10000)
                np.testing.assert_allclose([d['mean'] for d in row['donors']],
                                           [values[:2].mean(), values[2:].mean()])

    def test_projected_history_checks_ids_unused_columns_and_retention(self):
        from contextlib import contextmanager
        import json
        import struct
        import weakref
        import zipfile
        from unittest.mock import patch
        from causalmed_worker import selection
        from causalmed_worker.outcome import match_feature_space

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, ctx, jobs = self.fixture(root)
            expected = inspect_outcome(ctx, 'a' * 64, jobs)
            self.assertEqual(expected['inputs'][0]['issues'], [])
            archive = root / 'qc' / 'cells.npz'
            manifest = root / 'qc' / 'manifest.json'
            with np.load(archive, allow_pickle=False) as saved:
                arrays = dict(saved)
            arrays['cell_id'] = arrays['cell_id'].astype('>U128')
            arrays['donor_id'] = arrays['donor_id'].astype('>U128')

            def publish_receipt():
                data = json.loads(manifest.read_bytes())
                data['selectionSha256'] = selection.file_digest(archive)
                manifest.write_text(json.dumps(data))
                digest = selection.file_digest(manifest)
                jobs[0]['selection'].update(manifestSha256=digest, sha256=data['selectionSha256'])
                ctx['inputs'][0]['cohort']['observation']['manifestSha256'] = digest

            np.savez(archive, **arrays)
            publish_receipt()
            with (patch.object(selection, '_QC_READ_BYTES', 64),
                  patch.object(selection, '_map_qc_member',
                               side_effect=AssertionError('unexpected full-column scratch file'))):
                self.assertEqual(inspect_outcome(ctx, 'a' * 64, jobs), expected)
            previous = []

            @contextmanager
            def track_arrays(*args):
                self.assertTrue(all(ref() is None for ref in previous))
                with selection.outcome_selection(*args) as prepared:
                    kept, codes, _, _ = prepared
                    previous[:] = [weakref.ref(kept), weakref.ref(codes)]
                    yield prepared

            repeated = dict(ctx, inputs=ctx['inputs'] * 2)
            with patch('causalmed_worker.outcome.outcome_selection', track_arrays):
                self.assertEqual(inspect_outcome(repeated, 'a' * 64, jobs * 2)['inputs'],
                                 expected['inputs'] * 2)
            self.assertTrue(all(ref() is None for ref in previous))

            for key, replacement in [('cell_id', 'other'), ('reason_bits', 1), ('source_row', 0),
                                     ('donor_missing', True), ('donor_id', 'unknown')]:
                with self.subTest(key=key):
                    changed = arrays[key].copy()
                    changed[-1] = replacement
                    np.savez(archive, **(arrays | {key: changed}))
                    publish_receipt()
                    row = inspect_outcome(ctx, 'b' * 64, jobs)['inputs'][0]
                    self.assertEqual((row['issues'], row['donors']), (['selection_changed'], []))

            # A valid container digest still requires each member's CRC. Even
            # when feature lookup abstains early, a bad totals member takes precedence.
            for key, feature in [('detected_genes', 'G'), ('total_counts', 'G'),
                                 ('total_counts', 'absent')]:
                with self.subTest(damaged=key, feature=feature):
                    np.savez(archive, **arrays)
                    with zipfile.ZipFile(archive) as zipped:
                        member = zipped.getinfo(key + '.npy')
                    with archive.open('r+b') as raw:
                        raw.seek(member.header_offset + 26)
                        name, extra = struct.unpack('<HH', raw.read(4))
                        offset = member.header_offset + 30 + name + extra + member.file_size - 1
                        raw.seek(offset)
                        byte = raw.read(1)[0]
                        raw.seek(offset)
                        raw.write(bytes([byte ^ 1]))
                    publish_receipt()
                    ctx['spec']['featureId'] = feature
                    # Keep ZIP read-ahead from checking this tiny member while
                    # parsing its header, so the totals drain is exercised.
                    with (patch.object(zipfile.ZipExtFile, 'MIN_READ_SIZE', 1),
                          patch('causalmed_worker.outcome.match_feature_space',
                                wraps=match_feature_space) as match):
                        row = inspect_outcome(ctx, 'c' * 64, jobs)['inputs'][0]
                    self.assertEqual(match.called, key == 'total_counts')
                    self.assertEqual((row['issues'], row['donors']), (['selection_changed'], []))
                    self.assertEqual((row['matrix'], row['featureCount'], row['matchedFeatures']), ('', 0, 0))

            # Older NPY totals retain their dtype/byte order through normalization.
            ctx['spec']['featureId'] = 'G'
            np.savez_compressed(archive, **(arrays | {'total_counts': arrays['total_counts'].astype('>u4')}))
            publish_receipt()
            self.assertEqual(inspect_outcome(ctx, 'a' * 64, jobs), expected)
            bad_totals = arrays['total_counts'].copy()
            bad_totals[-1] = np.nan
            np.savez_compressed(archive, **(arrays | {'total_counts': bad_totals}))
            publish_receipt()
            row = inspect_outcome(ctx, 'c' * 64, jobs)['inputs'][0]
            self.assertEqual((row['issues'], row['donors']), (['invalid_library'], []))
            self.assertEqual(row['matrix'], 'X')
            self.assertEqual(row['matchedFeatures'], 1)

    def test_donor_codes_cover_padding_unicode_unknowns_and_private_spill(self):
        import io
        from unittest.mock import patch
        from causalmed_worker.selection import _outcome_donor_codes

        census = [f'D{i}' for i in range(254)] + [' A ', '漢\0😀']
        labels = np.array(['漢\0😀', '漢\0😀' + '\0' * 50 + '末', ' A ', '', 'D0'] * 15,
                          dtype='>U80')
        for order in ('<', '>'):
            stored = labels.astype(order + 'U80')
            member = io.BytesIO(stored.tobytes())
            with patch('causalmed_worker.selection._QC_READ_BYTES', 64):
                codes = _outcome_donor_codes((member, stored.dtype), len(stored), census, None)
            self.assertIsInstance(codes, np.memmap)
            self.assertEqual(codes.dtype, np.uint16)
            np.testing.assert_array_equal(codes, [256, 0, 255, 0, 1] * 15)
            self.assertEqual(member.tell(), stored.nbytes)
        empty = (io.BytesIO(b''), np.dtype('U0'))
        np.testing.assert_array_equal(_outcome_donor_codes(empty, 3, [], None), [0, 0, 0])

    def test_unavailable_source_is_bounded_abstention(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,ctx,_=self.fixture(Path(tmp))
            r=inspect_outcome(ctx,'a'*64,[dict(issue='file_changed')])['inputs'][0]
            self.assertEqual(r['issues'],['file_changed']);self.assertEqual(r['donors'],[])
