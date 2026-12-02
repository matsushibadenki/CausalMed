"""Streamed matrix correctness and explicit numeric block bounds; synthetic QA only."""
import tempfile
import os
import unittest
from pathlib import Path
from unittest.mock import patch
try:
    import anndata as ad
    import numpy as np
    import pandas as pd
    from scipy import sparse
except ImportError:
    ad = None
from causalmed_worker.h5ad import inspect
from causalmed_worker.selection import load_selection, export_selection, file_digest
from causalmed_worker.stream_export import stream_retained_h5ad


@unittest.skipIf(ad is None, 'Install python/requirements.txt for H5AD tests')
class StreamExportTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv('CAUSALMED_TEST_HEART_H5AD'), 'Set the public Heart Cell Atlas 20k path')
    def test_public_heart_dataframe_references_and_retained_export(self):
        source = Path(os.environ['CAUSALMED_TEST_HEART_H5AD'])
        sha = '4a54acfa72faf108473f8c2705894eea2194b45a2b5e21b7630bdd32eaf1e808'
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            directory, output = folder / 'qc', folder / 'kept.h5ad'
            report = inspect(source, options={'minGenes': 600, 'donorColumn': 'donor'},
                             expected_sha=sha, artifact_dir=directory)
            export_selection(source, directory, output, report['selection'], 'export_h5ad')
            original, actual = ad.read_h5ad(source), ad.read_h5ad(output)
            with np.load(directory / 'cells.npz', allow_pickle=False) as saved:
                np.testing.assert_array_equal(saved['donor_id'], original.obs['donor'].astype(str))
                expected = original[saved['retained']]
            self.assertEqual(actual.shape, (16229, 26662))
            self.assertEqual(actual.obs['donor'].nunique(), 14)
            pd.testing.assert_frame_equal(expected.obs, actual.obs[expected.obs.columns], check_categorical=False)
            pd.testing.assert_frame_equal(expected.var, actual.var)
            self.assertEqual((expected.X != actual.X).nnz, 0)
            self.assertEqual(file_digest(source), sha)

    def test_dataframe_01_referenced_donors_survive_selection_and_export(self):
        import h5py
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / 'referenced.h5ad'
            frame = pd.DataFrame({'donor': pd.Categorical(['D2', 'D1', 'D2', None], ordered=True)},
                                 index=['c1', 'c2', 'c3', 'c4'])
            data = ad.AnnData(np.array([[1, 2], [0, 0], [1, 3], [2, 0]]), obs=frame,
                              var=pd.DataFrame(index=['G', 'MT-X']))
            data.write_h5ad(path)
            with h5py.File(path, 'r+') as f:
                obs = f['obs']
                obs.attrs['encoding-version'] = '0.1.0'
                labels = obs.create_group('__categories')
                obs.move('donor/categories', '__categories/donor')
                obs.move('donor/codes', 'original_codes')
                del obs['donor']
                obs.move('original_codes', 'donor')
                labels['donor'].attrs['ordered'] = True
                obs['donor'].attrs['categories'] = labels['donor'].ref
            directory = root / 'qc'
            report = inspect(path, options={'donorColumn': 'donor', 'minGenes': 1,
                                           'maxMitoPct': None}, artifact_dir=directory)
            expected = report['selection']
            manifest, arrays = load_selection(directory, expected)
            np.testing.assert_array_equal(arrays['donor_id'], ['D2', 'D1', 'D2', ''])
            from causalmed_worker.selection import _outcome_donor_codes, outcome_selection_arrays
            from causalmed_worker.backed import open_research_h5ad, referenced_donor_blocks
            import io
            data = open_research_h5ad(path)
            try:
                projected, missing = outcome_selection_arrays(directory, manifest, data.obs, ['D2'])
                self.assertEqual(missing, 1)
                np.testing.assert_array_equal(projected['donor_codes'], [1, 0, 1, 0])
                # Both old and forged labels are outside the census on an excluded row.
                stale = np.asarray(['D2', '0', 'D2', ''], dtype='>U128')
                with self.assertRaisesRegex(ValueError, 'selection_changed'):
                    _outcome_donor_codes((io.BytesIO(stale.tobytes()), stale.dtype), len(stale),
                                         ['D2'], referenced_donor_blocks(data.obs, 'donor'))
            finally:
                data.file.close()
            self.assertEqual(report['qc']['donor']['missingRetained'], 1)
            output = root / 'retained.h5ad'
            export_selection(path, directory, output, expected, 'export_h5ad')
            result = ad.read_h5ad(output)
            pd.testing.assert_series_equal(result.obs['donor'], frame.iloc[[0, 2, 3]]['donor'])
            with h5py.File(output) as f:
                self.assertEqual(f[f['obs/donor'].attrs['categories']], f['obs/__categories/donor'])
            arrays['donor_id'] = np.array(['1', '0', '1', '-1'])
            with self.assertRaisesRegex(ValueError, 'selection_changed'):
                stream_retained_h5ad(path, root / 'stale.h5ad', manifest, arrays, expected, lambda *_: None)

    def test_compound_reference_fields_preserve_hdf5_copy_tokens(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'dest.h5', 'w') as dest:
                referenced = source.create_dataset('referenced', data=[1, 2, 3])
                dtype = np.dtype([('refs', [('object', h5py.ref_dtype),
                                            ('region', h5py.regionref_dtype, (2,))]),
                                  ('text', h5py.string_dtype())])
                values = np.empty(5, dtype=dtype)
                for i in range(len(values)):
                    values[i] = ((referenced.ref, [referenced.regionref[:1], h5py.RegionReference()]), f'細胞-{i}')
                table = source.create_dataset('table', data=values)
                table.attrs['text'] = ['a', '中文']
                source.copy(table, dest, name='reference')
                copier = H5adStreamCopy()
                with patch.object(h5py.File, 'copy', side_effect=AssertionError('whole object copy')), patch(
                    'causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 20
                ):
                    copier.copy_object(table, dest, 'output')
                actual, expected = dest['output'][:], dest['reference'][:]
                self.assertEqual(actual.dtype, expected.dtype)
                np.testing.assert_array_equal(actual['text'], expected['text'])
                np.testing.assert_array_equal(dest['output'].attrs['text'], dest['reference'].attrs['text'])
                for name in ('object', 'region'):
                    self.assertEqual([bool(x) for x in actual['refs'][name].flat],
                                     [bool(x) for x in expected['refs'][name].flat])

    def test_mixed_nested_reference_and_vlen_are_copied_in_tiles(self):
        import h5py
        from causalmed_worker.vlen_io import _vlen_hdf5
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'dest.h5', 'w') as dest:
                referenced = source.create_dataset('referenced', data=[1, 2, 3])
                leaf = np.dtype([('object', h5py.ref_dtype), ('region', h5py.regionref_dtype),
                                 ('text', h5py.string_dtype()), ('seq', h5py.vlen_dtype('>i2'))])
                dtype = np.dtype([('items', leaf, (2,)), ('fixed', '>i4')])
                data = np.empty((2, 3), dtype=dtype)
                data['fixed'] = 21
                data['items']['text'] = '細胞'
                for index in np.ndindex(data['items'].shape):
                    row = data['items'][index]
                    row['object'] = referenced.ref if index[-1] else h5py.Reference()
                    row['region'] = referenced.regionref[:1] if index[-1] else h5py.RegionReference()
                    row['seq'] = np.array([9, 500], dtype='>i2')
                table = source.create_dataset('table', data=data)
                source.copy(table, dest, name='expected')
                with patch.object(h5py.File, 'copy', side_effect=AssertionError('whole object copy')), patch(
                    'causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 33
                ):
                    H5adStreamCopy().copy_object(table, dest, 'output')
                actual, expected = dest['output'][:], dest['expected'][:]
                self.assertEqual(actual.dtype, expected.dtype)
                np.testing.assert_array_equal(actual['fixed'], expected['fixed'])
                np.testing.assert_array_equal(actual['items']['text'], expected['items']['text'])
                for index in np.ndindex(data['items'].shape):
                    np.testing.assert_array_equal(actual['items']['seq'][index], expected['items']['seq'][index])
                library, _, _ = _vlen_hdf5()
                for key, ref in [(b'object', h5py.h5t.STD_REF_OBJ), (b'region', h5py.h5t.STD_REF_DSETREG)]:
                    projected_leaf = h5py.h5t.create(h5py.h5t.COMPOUND, ref.get_size())
                    projected_leaf.insert(key, 0, ref)
                    array = h5py.h5t.array_create(projected_leaf, (2,))
                    projected = h5py.h5t.create(h5py.h5t.COMPOUND, array.get_size())
                    projected.insert(b'items', 0, array)
                    tokens = []
                    for name in ('output', 'expected'):
                        raw = np.empty(data.size * projected.get_size(), dtype=np.uint8)
                        dataset = dest[name]
                        self.assertEqual(library.H5Dread(dataset.id.id, projected.id, 0, 0, 0, raw.ctypes.data), 0)
                        tokens.append(raw)
                    np.testing.assert_array_equal(*tokens)

    def test_native_vlen_attribute_packs_staging_without_changing_storage_type(self):
        import h5py
        from causalmed_worker.backed import scratch_vector
        from causalmed_worker.stream_export import H5adStreamCopy

        dtype = np.dtype({'names': ['text', 'fixed'], 'formats': [h5py.string_dtype(), '>i4'],
                          'offsets': [0, 128], 'itemsize': 256})
        data = np.array([('細胞', 51), ('中文', 19)], dtype=dtype)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'dest.h5', 'w') as dest:
                source.attrs.create('padded', data, dtype=dtype)
                source_type = source.attrs.get_id('padded').get_type()
                packed = source_type.copy()
                packed.pack()
                self.assertLess(packed.get_size(), source_type.get_size())
                with patch('causalmed_worker.vlen_io.scratch_vector', wraps=scratch_vector) as staging:
                    H5adStreamCopy.copy_object_attrs(source, dest)
                staging.assert_called_once_with(len(data) * packed.get_size(), 'uint8', memory_limit=1024 * 1024)
                self.assertEqual(dest.attrs.get_id('padded').get_type(), source_type)
                np.testing.assert_array_equal(dest.attrs['padded'], source.attrs['padded'])

    def test_compound_array_members_and_native_vlen_attribute_match_hdf5_copy(self):
        import h5py
        from h5py._hl.attrs import AttributeManager
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'dest.h5', 'w') as dest:
                leaf = np.dtype([('label', h5py.string_dtype()), ('sequence', h5py.vlen_dtype('int32')),
                                 ('fixed', '>i2')])
                dtype = np.dtype([('items', leaf, (2, 3)), ('text', h5py.string_dtype(), (2,))])
                data = np.empty(4, dtype=dtype)
                data['items']['label'] = '細胞'
                data['items']['fixed'] = 25
                data['text'] = ['a', '中文']
                for index in np.ndindex(data['items'].shape):
                    data['items']['sequence'][index] = np.arange(sum(index), dtype='int32')
                table = source.create_dataset('table', data=data)
                table.attrs['native_vlen'] = data
                source.copy(table, dest, name='reference')

                original_read = AttributeManager.__getitem__

                def read_attribute(attrs, name):
                    if name == 'native_vlen':
                        raise AssertionError('attribute decoded to Python objects')
                    return original_read(attrs, name)

                with patch.object(AttributeManager, '__getitem__', read_attribute), patch(
                    'causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 190
                ):
                    H5adStreamCopy().copy_object(table, dest, 'output')
                for actual, expected in [(dest['output'][:], dest['reference'][:]),
                                         (dest['output'].attrs['native_vlen'], dest['reference'].attrs['native_vlen'])]:
                    self.assertEqual(actual.dtype, expected.dtype)
                    np.testing.assert_array_equal(actual['text'], expected['text'])
                    np.testing.assert_array_equal(actual['items']['label'], expected['items']['label'])
                    np.testing.assert_array_equal(actual['items']['fixed'], expected['items']['fixed'])
                    for index in np.ndindex(actual['items'].shape):
                        np.testing.assert_array_equal(actual['items']['sequence'][index],
                                                      expected['items']['sequence'][index])
                with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 60):
                    with self.assertRaisesRegex(ValueError, 'vlen_budget_exceeded'):
                        H5adStreamCopy().copy_object(table, dest, 'too_large')

    def test_nested_compound_and_large_attribute_match_hdf5_copy(self):
        import h5py
        from h5py._hl.attrs import AttributeManager
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'dest.h5', 'w') as dest:
                dtype = np.dtype([
                    ('outer', [('inner', [('text', h5py.string_dtype()),
                                          ('sequence', h5py.vlen_dtype('int32')),
                                          ('fixed', '>i4', (2,))])]),
                    ('title', h5py.string_dtype()),
                ])
                records = np.empty((2, 3), dtype=dtype)
                for index in np.ndindex(records.shape):
                    records[index] = ((('細胞', np.arange(7, dtype='int32') + sum(index), [1, 7]),), 'name')
                table = source.create_dataset('table', data=records, track_order=True)
                table.attrs['large'] = np.arange(300000, dtype='>i4').reshape(300, 1000)
                source.copy(table, dest, name='reference')

                original_read = AttributeManager.__getitem__

                def read_attribute(attrs, name):
                    if name == 'large':
                        raise AssertionError('large attribute allocated as a Python array')
                    return original_read(attrs, name)

                with patch.object(AttributeManager, '__getitem__', read_attribute), patch(
                    'causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 45
                ):
                    H5adStreamCopy().copy_object(table, dest, 'output')
                for index in np.ndindex(records.shape):
                    actual, expected = dest['output'][index], dest['reference'][index]
                    self.assertEqual(actual['title'], expected['title'])
                    a, b = actual['outer']['inner'], expected['outer']['inner']
                    self.assertEqual(a['text'], b['text'])
                    np.testing.assert_array_equal(a['sequence'], b['sequence'])
                    np.testing.assert_array_equal(a['fixed'], b['fixed'])
                self.assertEqual(dest['output'].dtype, dest['reference'].dtype)
                self.assertEqual(dest['output'].attrs.get_id('large').dtype,
                                 dest['reference'].attrs.get_id('large').dtype)
                np.testing.assert_array_equal(dest['output'].attrs['large'], dest['reference'].attrs['large'])
                with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 39):
                    with self.assertRaisesRegex(ValueError, 'vlen_budget_exceeded'):
                        H5adStreamCopy().copy_object(table, dest, 'too_large')

    def test_compound_metadata_payload_and_cross_file_references(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'dest.h5', 'w') as dest:
                dtype = np.dtype([('text', h5py.string_dtype()), ('values', h5py.vlen_dtype('int32')),
                                  ('index', 'i4')])
                data = np.empty((2, 3), dtype=dtype)
                for index in np.ndindex(data.shape):
                    data[index] = ('細胞', np.arange(7, dtype='int32') + sum(index), sum(index))
                table = source.create_dataset('table', data=data)
                table.attrs['schema'] = 'test'
                table.attrs['pointer'] = table.ref
                with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 45):
                    H5adStreamCopy().copy_object(table, dest, 'table')
                for index in np.ndindex(data.shape):
                    expected, actual = table[index], dest['table'][index]
                    self.assertEqual(actual['text'], expected['text'])
                    self.assertEqual(actual['index'], expected['index'])
                    np.testing.assert_array_equal(actual['values'], expected['values'])
                self.assertEqual(dest['table'].attrs['schema'], 'test')
                self.assertFalse(dest['table'].attrs['pointer'])
                with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 34):
                    with self.assertRaisesRegex(ValueError, 'vlen_budget_exceeded'):
                        H5adStreamCopy().copy_object(table, dest, 'too_large')
                for name, dtype, ref in [('object', h5py.ref_dtype, table.ref),
                                         ('region', h5py.regionref_dtype, table.regionref[:])]:
                    refs = source.create_dataset(name, (4,), dtype=dtype)
                    refs[0] = ref
                    source.copy(refs, dest, name='reference_' + name)
                    H5adStreamCopy().copy_object(refs, dest, name)
                    self.assertEqual([bool(x) for x in dest[name][:]],
                                     [bool(x) for x in dest['reference_' + name][:]])

    def test_metadata_copy_bounds_dense_and_ragged_reads(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            with h5py.File(Path(directory) / 'metadata.h5', 'w') as handle:
                group = handle.create_group('source')
                group.attrs['description'] = 'metadata'
                dense = group.create_dataset('dense', data=np.arange(3000).reshape(3, 1000))
                group['alias'] = dense
                group['link'] = h5py.SoftLink('dense')
                ragged = group.create_dataset('ragged', (2, 3), dtype=h5py.vlen_dtype('int32'))
                for index in np.ndindex(ragged.shape):
                    ragged[index] = np.arange(12, dtype=np.int32) + sum(index)
                copier = H5adStreamCopy(block_bytes=1024)
                with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 55):
                    copier.copy_object(group, handle, 'output')
                output = handle['output']
                self.assertEqual(output.attrs['description'], 'metadata')
                self.assertEqual(output['dense'].id, output['alias'].id)
                self.assertIsInstance(output.get('link', getlink=True), h5py.SoftLink)
                np.testing.assert_array_equal(output['dense'][:], dense[:])
                self.assertLessEqual(copier.max_read_bytes, 1024)
                for index in np.ndindex(ragged.shape):
                    np.testing.assert_array_equal(output['ragged'][index], ragged[index])
                with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 47):
                    with self.assertRaisesRegex(ValueError, 'vlen_budget_exceeded'):
                        copier.copy_object(ragged, handle, 'too_large')

    def test_multidimensional_vlen_export_tiles_bytes_and_keeps_selected_axes(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            with h5py.File(Path(directory) / 'matrix.h5', 'w') as handle:
                rows = np.array([0, 2])
                for shape, columns in [((3, 301), np.arange(1, 301, 2)), ((3, 3, 91), None)]:
                    data = np.asarray([f'細胞-{i:04}' for i in range(np.prod(shape))], dtype=object).reshape(shape)
                    source = handle.create_dataset('source', data=data, dtype=h5py.string_dtype())
                    with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 100):
                        H5adStreamCopy().copy(source, handle, 'output', rows, columns)
                    expected = data[rows] if columns is None else data[rows][:, columns]
                    np.testing.assert_array_equal(handle['output'].asstr()[:], expected)
                    del handle['source'], handle['output']

    def test_legacy_variable_strings_use_projected_bounded_reads(self):
        import h5py
        from anndata.io import write_elem
        from causalmed_worker.backed import LegacyFrame, VLEN_BLOCK_ROWS, read_bounded_vlen

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'legacy.h5ad'
            count = 769
            dtype = np.dtype([('cell', h5py.string_dtype('utf-8')),
                              ('text', h5py.string_dtype('utf-8')), ('donor', 'i2')])
            table = np.empty(count, dtype=dtype)
            table['cell'] = [f'細胞-{i // 2}' for i in range(count)]
            table['text'] = ['値' * (100 + i % 7) for i in range(count)]
            table['donor'] = np.arange(count) % 3 - 1
            data = np.tile([1, 4], (count, 1))
            data[::7] = 0
            with h5py.File(source, 'w') as handle:
                handle.create_dataset('obs', data=table)
                handle.create_dataset('var', data=np.array([(b'MT-A',), (b'G1',)], dtype=[('gene', 'S4')]))
                write_elem(handle, 'X', sparse.csc_matrix(data))
                write_elem(handle, 'uns', {'donor_categories': np.array([f'D{i}' for i in range(300)])})
            expected = ad.read_h5ad(source)
            reads = []

            def limited_read(node, selection, **kwargs):
                values = read_bounded_vlen(node, selection, **kwargs)
                if kwargs.get('field') in ('text', 'cell'):
                    self.assertLessEqual(len(values), VLEN_BLOCK_ROWS)
                    reads.append(len(values))
                return values

            original_getitem = h5py.Dataset.__getitem__

            def reject_full_table(node, selection, *args, **kwargs):
                if node.name in ('/obs', '/var') and 'new_dtype' not in kwargs:
                    raise AssertionError('legacy table decoded without field projection')
                return original_getitem(node, selection, *args, **kwargs)

            with patch.object(LegacyFrame, 'index', new=property(
                lambda frame: self.fail('full legacy index decode')
            )), patch('causalmed_worker.backed.read_bounded_vlen', side_effect=limited_read), patch.object(
                h5py.Dataset, '__getitem__', reject_full_table
            ):
                run = root / 'run'
                report = inspect(source, options={'minGenes': 0, 'donorColumn': 'donor'}, artifact_dir=run)
                output = root / 'result.h5ad'
                export_selection(source, run, output, report['selection'], 'export_h5ad')
            self.assertGreater(len(reads), 3)
            self.assertEqual(report['duplicateCellIds'], int(expected.obs_names.duplicated().sum()))
            actual = ad.read_h5ad(output)
            keep = data.sum(axis=1) > 0
            pd.testing.assert_frame_equal(actual.obs[expected.obs.columns], expected.obs.iloc[keep])
            pd.testing.assert_frame_equal(actual.var, expected.var)
            np.testing.assert_array_equal(actual.X.toarray(), data[keep])

    def test_compact_disk_row_index_preserves_offsets_across_blocks(self):
        from causalmed_worker.stream_export import retained_row_index

        retained = np.zeros(17000, dtype=bool)
        retained[[0, 8191, 8192, 16384, 16999]] = True
        rows = retained_row_index(retained)
        self.assertIsInstance(rows, np.memmap)
        self.assertEqual(rows.dtype, np.dtype('int32'))
        np.testing.assert_array_equal(rows, np.flatnonzero(retained))
        self.assertEqual(len(retained_row_index(~np.ones(10, dtype=bool))), 0)

    def test_dense_csr_csc_layers_raw_embeddings_pairwise_and_nullable_annotations(self):
        for form in ('dense', 'csr', 'csc'):
            with self.subTest(form=form), tempfile.TemporaryDirectory() as directory:
                p = Path(directory)
                matrix = np.repeat((np.arange(79) % 3)[:, None], 503, axis=1).astype(np.int32)
                x = matrix if form == 'dense' else getattr(sparse, form + '_matrix')(matrix)
                obs = pd.DataFrame({'donor': pd.Categorical(['A','B','C'] * 26 + ['A']),
                                    'nullable': pd.array([None, 3, 5] * 26 + [3], dtype='Int64'),
                                    'flag': pd.array([True, None, False] * 26 + [None], dtype='boolean')}, index=[f'c{i}' for i in range(79)])
                var = pd.DataFrame({'length': np.arange(503, dtype=np.int32)}, index=[f'g{i}' for i in range(503)])
                data = ad.AnnData(x, obs=obs, var=var)
                data.layers['dense'] = matrix.astype(np.float64) * -0.25
                data.layers['sparse'] = sparse.csc_matrix(matrix)
                data.obsm['dense'] = np.arange(79 * 17).reshape(79, 17)
                data.obsm['frame'] = pd.DataFrame({'label': pd.Categorical(['A']*79), 'value': np.arange(79)}, index=data.obs_names)
                data.obsp['dense'] = np.arange(79*79).reshape(79,79)
                data.obsp['csr'] = sparse.csr_matrix(data.obsp['dense'])
                data.obsp['csc'] = sparse.csc_matrix(data.obsp['dense'])
                data.varm['fixed'] = np.arange(1006).reshape(503,2)
                data.varp['fixed'] = sparse.eye(503,format='csr')
                data.uns['record'] = {'label': 'Synthetic fixture', 'values': np.arange(19)}
                data.raw = ad.AnnData(sparse.csc_matrix(np.ones((79, 509))), obs=data.obs.copy(), var=pd.DataFrame(index=[f'r{i}' for i in range(509)]))
                source = p/'source.h5ad'; data.write_h5ad(source); sha = file_digest(source)
                report = inspect(source, options={'minGenes':1,'minCounts':800,'maxMitoPct':None}, artifact_dir=p/'qc')
                manifest, arrays = load_selection(p/'qc', report['selection']); rows = np.flatnonzero(arrays['retained'])
                events = []
                _, stats = stream_retained_h5ad(source,p/'out.h5ad',manifest,arrays,report['selection'],lambda n,phase:events.append(n),block_bytes=1024)
                self.assertLessEqual(stats['maxReadBlockBytes'],1024)
                self.assertEqual(events,sorted(events)); self.assertGreater(stats['readBlocks'],50)
                actual = ad.read_h5ad(p/'out.h5ad'); expected = data[rows,:].copy()
                dense = lambda v: v.toarray() if sparse.issparse(v) else np.asarray(v)
                np.testing.assert_array_equal(dense(actual.X),dense(expected.X))
                for key in data.layers: np.testing.assert_array_equal(dense(actual.layers[key]),dense(expected.layers[key]))
                for key in data.obsp: np.testing.assert_array_equal(dense(actual.obsp[key]),dense(expected.obsp[key]))
                np.testing.assert_array_equal(actual.obsm['dense'],expected.obsm['dense'])
                pd.testing.assert_frame_equal(actual.obsm['frame'],expected.obsm['frame'])
                pd.testing.assert_series_equal(actual.obs['donor'],data.obs.iloc[rows]['donor'])
                pd.testing.assert_series_equal(actual.obs['nullable'],expected.obs['nullable'])
                pd.testing.assert_series_equal(actual.obs['flag'],expected.obs['flag'])
                np.testing.assert_array_equal(actual.raw.X.toarray(),expected.raw.X.toarray())
                pd.testing.assert_frame_equal(actual.var, expected.var)
                np.testing.assert_array_equal(actual.varm['fixed'],data.varm['fixed'])
                np.testing.assert_array_equal(actual.varp['fixed'].toarray(),data.varp['fixed'].toarray())
                np.testing.assert_array_equal(actual.uns['record']['values'],data.uns['record']['values'])
                self.assertEqual(file_digest(source),sha)

    def test_small_sparse_axis_lookup_preserves_unsorted_and_duplicate_entries(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            with h5py.File(Path(directory) / 'sparse.h5', 'w') as handle:
                source = handle.create_group('source')
                source.attrs['encoding-type'] = 'csc_matrix'
                source.attrs['shape'] = (20, 2)
                source['data'] = np.arange(7, dtype=np.float32)
                source['indices'] = np.array([9, 2, 9, 5, 2, 0, 9], dtype=np.int32)
                source['indptr'] = np.array([0, 4, 7], dtype=np.int32)
                rows = np.array([2, 9], dtype=np.int32)
                for budget in (1024, 8192):
                    name = str(budget)
                    H5adStreamCopy(budget).sparse(source, handle, name, rows, None, lambda _: None)
                    actual = handle[name]
                    np.testing.assert_array_equal(actual['data'][:], [0, 1, 2, 4, 6])
                    np.testing.assert_array_equal(actual['indices'][:], [1, 0, 1, 0, 1])
                    np.testing.assert_array_equal(actual['indptr'][:], [0, 3, 5])

    def test_sparse_exclusion_lookup_preserves_order_and_duplicate_entries(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            with h5py.File(Path(directory) / 'sparse.h5', 'w') as handle:
                source = handle.create_group('source')
                source.attrs['encoding-type'] = 'csc_matrix'
                source.attrs['shape'] = (1000, 2)
                source['data'] = np.arange(9, dtype=np.float32)
                source['indices'] = np.array([999, 0, 998, 32, 998, 31, 33, 1, 7], dtype=np.int32)
                source['indptr'] = np.array([0, 5, 9], dtype=np.int32)
                rows = np.delete(np.arange(1000, dtype=np.int32), [0, 32, 999])
                copier = H5adStreamCopy(4096)
                with patch.object(copier, 'excluded_sparse_indices', wraps=copier.excluded_sparse_indices) as build:
                    copier.sparse(source, handle, 'output', rows, None, lambda _: None)
                    build.assert_called_once()
                actual = handle['output']
                np.testing.assert_array_equal(actual['data'][:], [2, 4, 5, 6, 7, 8])
                np.testing.assert_array_equal(actual['indices'][:], [996, 996, 30, 31, 0, 6])
                np.testing.assert_array_equal(actual['indptr'][:], [0, 2, 6])

    def test_sparse_membership_filter_checks_wrapped_collisions_exactly(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            with h5py.File(Path(directory) / 'sparse.h5', 'w') as handle:
                source = handle.create_group('source')
                source.attrs['encoding-type'] = 'csc_matrix'
                source.attrs['shape'] = (5000, 2)
                source['data'] = np.arange(8, dtype=np.int32)
                source['indices'] = np.array([2050, 2, 4100, 2, 4, 0, 5000, -1], dtype=np.int32)
                source['indptr'] = np.array([0, 4, 8], dtype=np.int32)
                rows = np.array([2, 4], dtype=np.int32)
                for budget in (4096, 128 * 1024):
                    copier = H5adStreamCopy(budget)
                    with (
                        patch.object(copier, 'sparse_hash_index', return_value=None),
                        patch.object(copier, 'sparse_membership_filter', wraps=copier.sparse_membership_filter) as build,
                    ):
                        copier.sparse(source, handle, str(budget), rows, None, lambda _: None)
                        build.assert_called_once()
                    actual = handle[str(budget)]
                    np.testing.assert_array_equal(actual['data'][:], [1, 3, 4])
                    np.testing.assert_array_equal(actual['indices'][:], [0, 0, 1])
                    np.testing.assert_array_equal(actual['indptr'][:], [0, 2, 3])

    def test_sparse_hash_lookup_checks_collisions_and_keeps_sparse_order(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            with h5py.File(Path(directory) / 'sparse.h5', 'w') as handle:
                source = handle.create_group('source')
                source.attrs['encoding-type'] = 'csc_matrix'
                source.attrs['shape'] = (5000, 2)
                source['data'] = np.arange(8, dtype=np.int32)
                source['indices'] = np.array([16, 257, 1, 16, 2, 18, 0, -1], dtype=np.int32)
                source['indptr'] = np.array([0, 4, 8], dtype=np.int32)
                rows = np.array([1, 2, 16], dtype=np.int32)
                copier = H5adStreamCopy(4096)
                table = copier.sparse_hash_index(rows, 5000)
                self.assertLess(table[1], -1)
                self.assertEqual(table[2], 1)
                with patch.object(np, 'searchsorted', wraps=np.searchsorted) as search:
                    copier.sparse(source, handle, 'output', rows, None, lambda _: None)
                np.testing.assert_array_equal(search.call_args.args[1], [16, 257, 1, 16])
                actual = handle['output']
                np.testing.assert_array_equal(actual['data'][:], [0, 2, 3, 4])
                np.testing.assert_array_equal(actual['indices'][:], [2, 0, 2, 1])
                np.testing.assert_array_equal(actual['indptr'][:], [0, 3, 4])

    def test_single_large_sparse_row_is_split_and_export_never_uses_to_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory); matrix=np.vstack([np.ones(12000),np.zeros(12000),np.full(12000,2)])
            data=ad.AnnData(sparse.csr_matrix(matrix));data.write_h5ad(p/'source.h5ad')
            report=inspect(p/'source.h5ad',options={'minGenes':1,'maxGenes':None,'maxMitoPct':None},artifact_dir=p/'qc')
            manifest, arrays=load_selection(p/'qc',report['selection'])
            _,stats=stream_retained_h5ad(p/'source.h5ad',p/'tiny.h5ad',manifest,arrays,report['selection'],lambda *a:None,1024)
            self.assertLessEqual(stats['maxReadBlockBytes'],1024);self.assertGreater(stats['readBlocks'],500)
            np.testing.assert_array_equal(ad.read_h5ad(p/'tiny.h5ad').X.toarray(),matrix[[0,2]])
            with patch.object(ad.AnnData,'to_memory',side_effect=AssertionError('full matrix materialization forbidden')),patch.object(ad,'read_h5ad',side_effect=AssertionError('backed read can eagerly load layers')):
                result=export_selection(p/'source.h5ad',p/'qc',p/'full.h5ad',report['selection'],'export_h5ad')
            self.assertLessEqual(result['streaming']['maxReadBlockBytes'],result['streaming']['blockBudgetBytes'])

    def test_legacy_raw_dot_layout_is_filtered_instead_of_copied_whole(self):
        import h5py
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);x=np.ones((13,17),dtype=np.int32);x[::2]=0
            data=ad.AnnData(sparse.csr_matrix(x));data.raw=ad.AnnData(sparse.csc_matrix(np.arange(13*23).reshape(13,23)))
            data.write_h5ad(p/'source.h5ad');report=inspect(p/'source.h5ad',options={'minGenes':1,'maxMitoPct':None},artifact_dir=p/'qc')
            manifest,arrays=load_selection(p/'qc',report['selection']);rows=np.flatnonzero(arrays['retained'])
            # Change only the on-disk layout after making synthetic decisions.
            with h5py.File(p/'source.h5ad','r+') as f:
                f.move('raw/X','raw.X');f.move('raw/var','raw.var');del f['raw']
            stream_retained_h5ad(p/'source.h5ad',p/'out.h5ad',manifest,arrays,report['selection'],lambda *a:None,1024)
            actual=ad.read_h5ad(p/'out.h5ad')
            np.testing.assert_array_equal(actual.raw.X.toarray(),data.raw.X[rows].toarray())
            self.assertEqual(list(actual.raw.var_names),list(data.raw.var_names))

    def test_modern_obs_is_not_materialized_and_original_encoding_is_preserved(self):
        import h5py
        from anndata.io import read_elem
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            obs = pd.DataFrame({
                'label': ['日本語', '细胞', 'English', 'last'],
                'category': pd.Categorical(['A','B',None,'A'],categories=['unused','B','A'],ordered=True),
                'nullable': pd.array([1,None,3,4],dtype='Int64'),
                'flag': pd.array([True,None,False,True],dtype='boolean')},
                index=pd.Index(['dup','dup','c','d'],name='cell-id'))
            data = ad.AnnData(np.array([[2,1],[0,0],[1,2],[3,1]]),obs=obs)
            data.write_h5ad(root/'source.h5ad')
            report = inspect(root/'source.h5ad',options={'minGenes':1,'maxMitoPct':None},artifact_dir=root/'qc')
            manifest, arrays = load_selection(root/'qc',report['selection'])
            arrays['canonical_donor_id'] = np.array(['common-1','','common-2','common-1'])
            arrays['canonical_donor_reviewed'] = np.array([True,False,False,True])
            def guarded(node,*args,**kwargs):
                if node.attrs.get('encoding-type') == 'dataframe':
                    raise AssertionError('Full annotation frame decoded during export')
                return read_elem(node,*args,**kwargs)
            with patch('anndata.io.read_elem',side_effect=guarded):
                provenance, _ = stream_retained_h5ad(root/'source.h5ad',root/'out.h5ad',manifest,arrays,report['selection'],lambda *a:None,1024)
            actual = ad.read_h5ad(root/'out.h5ad')
            rows = np.flatnonzero(arrays['retained'])
            pd.testing.assert_frame_equal(actual.obs[list(obs.columns)],obs.iloc[rows])
            generated = ['source_row','retained','total_counts','detected_genes','mito_percent','donor_id','donor_missing','canonical_donor_id','canonical_donor_reviewed']
            self.assertEqual(list(actual.obs.columns),list(obs.columns)+[provenance+'_'+key for key in generated])
            for key in generated:
                np.testing.assert_array_equal(actual.obs[provenance+'_'+key].to_numpy(),arrays[key][rows])
            with h5py.File(root/'source.h5ad') as original,h5py.File(root/'out.h5ad') as output:
                for name in obs:
                    self.assertEqual(dict(original['obs'][name].attrs),dict(output['obs'][name].attrs))
                self.assertEqual(output['obs'].attrs['_index'],'cell-id')

    def test_invalid_categorical_codes_are_rejected_without_frame_decode(self):
        import h5py
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = ad.AnnData(np.ones((3,2)),obs=pd.DataFrame({'label':pd.Categorical(['A','B','A'])},index=['a','b','c']))
            data.write_h5ad(root/'source.h5ad')
            report = inspect(root/'source.h5ad',options={'minGenes':1},artifact_dir=root/'qc')
            manifest,arrays = load_selection(root/'qc',report['selection'])
            for invalid in (-2,2):
                with self.subTest(code=invalid):
                    with h5py.File(root/'source.h5ad','r+') as source:
                        source['obs/label/codes'][0] = invalid
                    before = file_digest(root/'source.h5ad')
                    with self.assertRaisesRegex(ValueError,'unsupported_export_encoding'):
                        stream_retained_h5ad(root/'source.h5ad',root/'out.h5ad',manifest,arrays,report['selection'],lambda *a:None,1024)
                    self.assertEqual(file_digest(root/'source.h5ad'),before)
            for label in ('A', '長' * 256, '長' * 24000):
                with self.subTest(label_bytes=len(label.encode('utf-8'))):
                    with h5py.File(root/'source.h5ad','r+') as source:
                        source['obs/label/codes'][0] = 0
                        source['obs/label/categories'][:] = [label, label]
                    with self.assertRaisesRegex(ValueError,'unsupported_export_encoding'):
                        stream_retained_h5ad(root/'source.h5ad',root/'out.h5ad',manifest,arrays,report['selection'],lambda *a:None,1024)

    def test_numeric_and_nullable_dictionaries_validate_during_copy(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'output.h5', 'w') as output:
                category = source.create_group('category')
                category.attrs['encoding-type'] = 'categorical'
                category['codes'] = np.array([0, -1, 1], dtype=np.int8)
                labels = category.create_group('categories')
                labels.attrs['encoding-type'] = 'nullable-integer'
                labels['values'] = np.array([2**63 + 3, 7], dtype=np.uint64)
                labels['mask'] = np.zeros(2, dtype=bool)
                copier = H5adStreamCopy(1024)
                rows = np.arange(3)
                copier.copy(category, output, 'valid', rows, numeric_metadata=True)
                for key in ('values', 'mask'):
                    np.testing.assert_array_equal(output['valid/categories'][key][:], labels[key][:])
                np.testing.assert_array_equal(output['valid/codes'][:], category['codes'][:])

                labels['mask'][1] = True
                with self.assertRaisesRegex(ValueError, 'unsupported_export_encoding'):
                    copier.copy(category, output, 'masked', rows)
                del category['categories']
                category['categories'] = [0.0, -0.0]
                with self.assertRaisesRegex(ValueError, 'unsupported_export_encoding'):
                    copier.copy(category, output, 'duplicate', rows)
                category['categories'][1] = np.nan
                with self.assertRaisesRegex(ValueError, 'unsupported_export_encoding'):
                    copier.copy(category, output, 'nan', rows)

    def test_fixed_string_dictionary_copy_preserves_storage_and_checks_labels(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source, h5py.File(root / 'out.h5', 'w') as out:
                category = source.create_group('category')
                category.attrs['encoding-type'] = 'categorical'
                category['codes'] = np.array([1, -1, 0], dtype=np.int8)
                labels = category.create_group('categories')
                labels.attrs['encoding-type'] = 'nullable-string-array'
                values = labels.create_dataset('values', data=np.array([b'alpha', b'beta '], dtype='S300'))
                mask = labels.create_dataset('mask', data=np.array([0.0, -0.0], dtype=np.float64))
                labels.attrs['provenance'] = 'fixture'
                meta = labels.create_group('aaa_metadata')
                meta['values_alias'] = values
                meta['mask_alias'] = mask
                meta['parent'] = labels
                labels.move('values', 'payload')
                labels['values'] = h5py.SoftLink('payload')
                labels['external'] = h5py.ExternalLink('missing.h5', '/labels')
                copier = H5adStreamCopy(1024)
                rows = np.arange(3)
                with patch.object(copier, 'read', wraps=copier.read) as read:
                    copier.copy(category, out, 'valid', rows)
                for call in read.call_args_list:
                    self.assertNotIn(call.args[0].id, (values.id, mask.id))
                for key in ('values', 'mask'):
                    actual = out['valid/categories'][key]
                    self.assertEqual(actual.dtype, labels[key].dtype)
                    np.testing.assert_array_equal(actual[:], labels[key][:])

                result = out['valid/categories']
                np.testing.assert_array_equal(np.signbit(result['mask'][:]), [False, True])
                self.assertEqual(list(result), list(labels))
                self.assertEqual(result.attrs['provenance'], 'fixture')
                self.assertEqual(result['aaa_metadata/values_alias'].id, result['payload'].id)
                self.assertEqual(result['aaa_metadata/mask_alias'].id, result['mask'].id)
                self.assertEqual(result['aaa_metadata/parent'].id, result.id)
                self.assertEqual(result.get('values', getlink=True).path, 'payload')
                self.assertEqual(result.get('external', getlink=True).filename, 'missing.h5')

                mask[1] = 1
                with self.assertRaisesRegex(ValueError, 'unsupported_export_encoding'):
                    copier.copy(category, out, 'missing', rows)
                mask[1] = np.nan
                with self.assertRaisesRegex(ValueError, 'unsupported_export_encoding'):
                    copier.copy(category, out, 'invalid_mask', rows)
                mask[1] = 0
                for name, invalid in (('duplicate', b'alpha'), ('encoding', b'\xff')):
                    with self.subTest(name=name):
                        values[1] = invalid
                        with self.assertRaisesRegex(ValueError, 'unsupported_export_encoding'):
                            copier.copy(category, out, name, rows)

    def test_same_file_linked_dictionaries_share_validation_only_for_matching_masks(self):
        import h5py
        from causalmed_worker.backed import CategoryDictionary
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source:
                source['labels'] = np.array([b'a', b'b'], dtype='S4')
                source['valid_mask'] = [False, False]
                source['invalid_mask'] = [True, False]
                for name, mask in (('left', 'valid_mask'), ('right', 'valid_mask'), ('bad', 'invalid_mask')):
                    column = source.create_group(name)
                    column.attrs['encoding-type'] = 'categorical'
                    column['codes'] = np.array([0, -1, 1], dtype=np.int8)
                    dictionary = column.create_group('categories')
                    dictionary.attrs['encoding-type'] = 'nullable-string-array'
                    dictionary['values'] = h5py.SoftLink('/labels')
                    dictionary['mask'] = h5py.SoftLink('/' + mask)

            with h5py.File(root / 'source.h5') as source, h5py.File(root / 'out.h5', 'w') as out:
                copier = H5adStreamCopy(1024)
                rows = np.arange(3)
                original = CategoryDictionary.validate_fixed_blocks
                with patch.object(CategoryDictionary, 'validate_fixed_blocks', autospec=True,
                                  side_effect=original) as validate:
                    copier.copy(source['left'], out, 'left', rows)
                    copier.copy(source['right'], out, 'right', rows)
                    self.assertEqual(validate.call_count, 1)
                    with self.assertRaisesRegex(ValueError, 'unsupported_export_encoding'):
                        copier.copy(source['bad'], out, 'bad', rows)
                    self.assertEqual(validate.call_count, 2)
                for name in ('left', 'right'):
                    dictionary = out[name]['categories']
                    self.assertEqual(dictionary.get('values', getlink=True).path, '/labels')
                    self.assertEqual(dictionary.get('mask', getlink=True).path, '/valid_mask')

    def test_dictionary_validation_populates_unfiltered_metadata_link_target(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with h5py.File(root / 'source.h5', 'w') as source:
                metadata = source.create_group('uns')
                values = metadata.create_dataset('labels', data=np.array([b'alpha', b'beta'], dtype='S16'))
                values.attrs['marker'] = 'preserved'
                metadata['mask'] = np.array([0.0, -0.0])
                obs = source.create_group('obs')
                obs.attrs['encoding-type'] = 'dataframe'
                for name in ('first', 'second'):
                    column = obs.create_group(name)
                    column.attrs['encoding-type'] = 'categorical'
                    column['codes'] = np.array([0, -1, 1], dtype=np.int8)
                    dictionary = column.create_group('categories')
                    dictionary.attrs['encoding-type'] = 'nullable-string-array'
                    dictionary['values'] = h5py.SoftLink('/uns/labels')
                    dictionary['mask'] = h5py.SoftLink('/uns/mask')

            with h5py.File(root / 'source.h5') as source, h5py.File(root / 'out.h5', 'w') as out:
                copier = H5adStreamCopy(1024)
                copier.plan_linked_copies(source)
                with patch.object(copier, 'read', wraps=copier.read) as read:
                    copier.copy_object(source['uns'], out, 'uns')
                    self.assertEqual(len(copier.pending_linked_copies), 2)
                    copier.copy(source['obs'], out, 'obs', np.arange(3))
                    self.assertFalse(copier.pending_linked_copies)
                    copier.finish_linked_copies(source, out)
                    for call in read.call_args_list:
                        self.assertNotIn(call.args[0].name, ('/uns/labels', '/uns/mask'))
                np.testing.assert_array_equal(out['uns/labels'][:], source['uns/labels'][:])
                np.testing.assert_array_equal(np.signbit(out['uns/mask'][:]), [False, True])
                self.assertEqual(out['uns/labels'].attrs['marker'], 'preserved')
                for name in ('first', 'second'):
                    dictionary = out['obs'][name]['categories']
                    self.assertEqual(dictionary.get('values', getlink=True).path, '/uns/labels')
                    self.assertEqual(dictionary['values'].id, out['uns/labels'].id)

    def test_linked_vlen_dictionary_reuses_bounded_validation_buffers(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = root / 'source.h5'
            labels = ['長' * 24000, 'short']
            with h5py.File(source_path, 'w') as source:
                metadata = source.create_group('uns')
                values = metadata.create_dataset('labels', data=labels, dtype=h5py.string_dtype())
                values.attrs['marker'] = 'preserved'
                metadata['mask'] = [False, False]
                obs = source.create_group('obs')
                obs.attrs['encoding-type'] = 'dataframe'
                column = obs.create_group('column')
                column.attrs['encoding-type'] = 'categorical'
                column['codes'] = np.array([0, -1, 1], dtype=np.int8)
                dictionary = column.create_group('categories')
                dictionary.attrs['encoding-type'] = 'nullable-string-array'
                dictionary['values'] = h5py.SoftLink('/uns/labels')
                dictionary['mask'] = h5py.SoftLink('/uns/mask')

            with h5py.File(source_path) as source, h5py.File(root / 'out.h5', 'w') as out:
                copier = H5adStreamCopy(1024)
                copier.plan_linked_copies(source)
                with patch.object(copier, 'read', wraps=copier.read) as read:
                    copier.copy_object(source['uns'], out, 'uns')
                    copier.copy(source['obs'], out, 'obs', np.arange(3))
                    self.assertFalse(copier.pending_linked_copies)
                    for call in read.call_args_list:
                        self.assertNotIn(call.args[0].name, ('/uns/labels', '/uns/mask'))
                np.testing.assert_array_equal(out['uns/labels'].asstr()[:], labels)
                self.assertEqual(out['uns/labels'].attrs['marker'], 'preserved')
                self.assertEqual(out['obs/column/categories'].get('values', getlink=True).path, '/uns/labels')

            with h5py.File(source_path) as source, h5py.File(root / 'rejected.h5', 'w') as out:
                copier = H5adStreamCopy(1024)
                copier.plan_linked_copies(source)
                copier.copy_object(source['uns'], out, 'uns')
                with patch('causalmed_worker.vlen_io.VLEN_BYTE_LIMIT', 4096):
                    with self.assertRaisesRegex(ValueError, 'vlen_budget_exceeded'):
                        copier.copy(source['obs'], out, 'obs', np.arange(3))

    def test_generated_columns_are_selected_and_written_within_budget(self):
        import h5py
        from causalmed_worker.stream_export import H5adStreamCopy
        with tempfile.TemporaryDirectory() as directory:
            rows = np.arange(1,20000,3)
            values = {'count':np.arange(20000,dtype=np.int64),
                      'metric':np.linspace(0,1,20000),'flag':np.arange(20000)%2==0,
                      'donor':np.array(['日本語','细胞','English','']*5000)}
            copier = H5adStreamCopy(1024)
            with h5py.File(Path(directory)/'generated.h5ad','w') as handle:
                for name,value in values.items():
                    copier.generated_column(value,handle,name,rows)
                for name,value in values.items():
                    actual = handle[name].asstr()[:] if value.dtype.kind == 'U' else handle[name][:]
                    np.testing.assert_array_equal(actual,value[rows])
            self.assertLessEqual(copier.max_generated_bytes,1024)
            self.assertGreater(copier.generated_blocks,100)
            with h5py.File(Path(directory)/'invalid.h5ad','w') as handle:
                with self.assertRaisesRegex(ValueError,'unsupported_export_encoding'):
                    copier.generated_column(np.array(['x'*300]),handle,'too-wide',np.array([0]))
                self.assertNotIn('too-wide',handle)

    def test_unknown_row_encoding_aborts_without_touching_source(self):
        import h5py
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);ad.AnnData(np.ones((4,5))).write_h5ad(p/'source.h5ad')
            with h5py.File(p/'source.h5ad','r+') as f:
                g=f['obsm'].create_group('unknown');g.attrs['encoding-type']='unknown';g.attrs['encoding-version']='9'
            # Use a clean QC source to obtain decisions, then point the low-level encoder
            # at this deliberately malformed fixture; it must fail closed.
            ad.AnnData(np.ones((4,5))).write_h5ad(p/'clean.h5ad')
            report=inspect(p/'clean.h5ad',options={'minGenes':1},artifact_dir=p/'qc')
            manifest,arrays=load_selection(p/'qc',report['selection']);before=file_digest(p/'source.h5ad')
            with self.assertRaisesRegex(ValueError,'unsupported_export_encoding'):
                stream_retained_h5ad(p/'source.h5ad',p/'staged.h5ad',manifest,arrays,report['selection'],lambda *a:None)
            self.assertEqual(file_digest(p/'source.h5ad'),before)
