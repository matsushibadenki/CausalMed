import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

try:
    import anndata as ad
    import numpy as np
    import pandas as pd
    from scipy import sparse
except ImportError:
    ad = None

from causalmed_worker.h5ad import inspect
from causalmed_worker.selection import export_selection, file_digest, load_selection, compare_selections


@unittest.skipIf(ad is None, 'Install python/requirements.txt for selection tests')
class SelectionTests(unittest.TestCase):
    def make_input(self, directory):
        path = Path(directory) / 'input.synthetic.h5ad'
        data = ad.AnnData(sparse.csr_matrix([[1,4,0],[0,0,0],[4,1,0],[0,2,3]]),
                          obs=pd.DataFrame({'subject': ['A',None,'B','B'], 'existing': [1,2,3,4]}, index=['duplicate','duplicate','c2','c3']),
                          var=pd.DataFrame(index=['MT-A','G1','G2']))
        data.layers['counts'] = data.X.copy()
        data.obsm['embedding'] = np.arange(8).reshape(4,2)
        data.obsp['pairwise'] = sparse.eye(4,format='csr')
        data.raw = data.copy()
        data.uns['original'] = 'preserve me'
        data.write_h5ad(path)
        return path

    def test_streamed_npz_matches_full_arrays_across_block_boundaries(self):
        from unittest.mock import patch
        from causalmed_worker.qc import QcArray

        n = 8200
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'cells.h5ad'
            names = ['duplicate'] * n
            names[-1] = '細胞😀' * 30
            donors = ['D'] * n
            donors[-3:] = [None, ' ', '長いID']
            matrix = np.tile([1, 4], (n, 1))
            matrix[8191] = 0
            data = ad.AnnData(matrix, obs=pd.DataFrame({'donor': donors}, index=names),
                              var=pd.DataFrame(index=['MT-A', 'G1']))
            data.write_h5ad(source)
            options = {'donorColumn': 'donor', 'minGenes': 1, 'maxMitoPct': 10}
            with patch.object(QcArray, 'materialize', side_effect=AssertionError('full array allocation')):
                report = inspect(source, options=options, artifact_dir=root / 'run')
            self.assertEqual(report['duplicateCellIds'], n - 2)

            _, arrays = load_selection(root / 'run', report['selection'])
            reasons = np.full(n, 32, dtype=np.uint8)
            reasons[8191] = 3
            mito = np.full(n, 20.0)
            mito[8191] = np.nan
            expected = {
                'source_row': np.arange(n), 'cell_id': np.asarray(names, dtype=str),
                'retained': reasons == 0, 'reason_bits': reasons,
                'total_counts': matrix.sum(axis=1, dtype=float),
                'detected_genes': (matrix > 0).sum(axis=1),
                'mito_percent': mito,
                'donor_id': np.asarray(['' if value is None else value for value in donors], dtype=str),
                'donor_missing': np.asarray([not (value or '').strip() for value in donors]),
            }
            for key, values in expected.items():
                self.assertEqual(arrays[key].dtype, values.dtype, key)
                np.testing.assert_array_equal(arrays[key], values, err_msg=key)

    def test_legacy_numpy_archive_opens_as_read_only_mapped_arrays(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_input(root)
            artifact = root / 'run'
            report = inspect(source, options={'donorColumn': 'subject', 'minGenes': 1}, artifact_dir=artifact)
            manifest, arrays = load_selection(artifact, report['selection'])
            old_values = {name: np.array(values) for name, values in arrays.items()}
            np.savez_compressed(artifact / 'cells.npz', **old_values)
            manifest['selectionSha256'] = file_digest(artifact / 'cells.npz')
            manifest_path = artifact / 'manifest.json'
            manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
            receipt = {**report['selection'], 'sha256': manifest['selectionSha256'],
                       'manifestSha256': file_digest(manifest_path)}
            _, mapped = load_selection(artifact, receipt)
            for name, values in old_values.items():
                self.assertIsInstance(mapped[name], np.memmap)
                self.assertFalse(mapped[name].flags.writeable)
                np.testing.assert_array_equal(mapped[name], values)
            output = root / 'old-history.h5ad'
            export_selection(source, artifact, output, receipt, 'export_h5ad')
            self.assertEqual(list(ad.read_h5ad(output).obs_names), ['duplicate', 'c3'])

    def test_history_comparison_uses_cell_identity_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            source = self.make_input(directory)
            a_dir, b_dir = Path(directory)/'a', Path(directory)/'b'
            a = inspect(source, options={'minGenes':1,'maxMitoPct':None}, artifact_dir=a_dir)
            b = inspect(source, options={'minGenes':2,'maxMitoPct':20}, artifact_dir=b_dir)
            result = compare_selections(a_dir,a['selection'],b_dir,b['selection'])
            self.assertTrue(result['comparable'])
            self.assertEqual([result[k] for k in ['bothRetained','removed','added','bothExcluded']], [2,1,0,1])
            reverse = compare_selections(b_dir,b['selection'],a_dir,a['selection'])
            self.assertEqual(reverse['added'],1)
            changed = Path(directory)/'different.h5ad'
            data = ad.read_h5ad(source); data.uns['different'] = True; data.write_h5ad(changed)
            c_dir=Path(directory)/'c'; c=inspect(changed,options={'minGenes':1},artifact_dir=c_dir)
            from unittest.mock import patch
            with patch('causalmed_worker.selection.map_selection_arrays',
                       side_effect=AssertionError('distinct sources should only read archives for hashing')):
                cross = compare_selections(a_dir, a['selection'], c_dir, c['selection'])
                self.assertFalse(cross['comparable'])
                self.assertNotIn('composition', cross)
                with (c_dir / 'cells.npz').open('ab') as stream:
                    stream.write(b'tamper')
                with self.assertRaisesRegex(ValueError, 'selection_changed'):
                    compare_selections(a_dir, a['selection'], c_dir, c['selection'])
            with (b_dir/'cells.npz').open('ab') as stream: stream.write(b'tamper')
            with self.assertRaisesRegex(ValueError,'selection_changed'):
                compare_selections(a_dir,a['selection'],b_dir,b['selection'])

    def test_id_comparison_bounds_reads_and_preserves_unicode_values(self):
        from unittest.mock import patch
        from causalmed_worker.selection import _check_cell_ids

        class LimitedStream(io.BytesIO):
            def read(self, size=-1):
                if not 0 <= size <= 64:
                    raise AssertionError(f'unbounded cell ID read: {size}')
                return super().read(size)

        def field(values, dtype):
            array = np.array(values, dtype=dtype)
            return LimitedStream(array.tobytes()), array.dtype

        values = ['細胞😀', 'a\0b', '細胞😀', '']
        with patch('causalmed_worker.selection._QC_READ_BYTES', 64):
            for a, b in [('U8','U8'), ('<U8','>U10'), ('>U40','<U44'), ('U44','U40')]:
                with self.subTest(a=a,b=b):
                    _check_cell_ids(field(values,a), field(values,b), len(values))
                    for changed in [['細胞😀','a\0c','細胞😀',''], [*values[:-1], 'x']]:
                        with self.assertRaisesRegex(ValueError, 'selection_changed'):
                            _check_cell_ids(field(values,a), field(changed,b), len(values))
            empty = (LimitedStream(b''), np.dtype('U0'))
            _check_cell_ids(empty, field(['', ''], '>U44'), 2)
            with self.assertRaisesRegex(ValueError, 'selection_changed'):
                _check_cell_ids(field([''], 'U40'), field(['\0'*42+'x'], '>U44'), 1)

    def test_stream_comparison_checks_unused_fields_and_last_row_without_scratch(self):
        from unittest.mock import patch
        from causalmed_worker.selection import _compare_same_source

        n = 8193
        mask = np.arange(n) % 2 == 0
        arrays = dict(source_row=np.arange(n), cell_id=np.full(n,'同'), retained=mask,
                      reason_bits=(~mask).astype('>u2'), total_counts=np.zeros(n),
                      detected_genes=np.zeros(n,dtype=int), mito_percent=np.zeros(n),
                      donor_id=np.full(n,'D'), donor_missing=np.zeros(n,dtype=bool))
        manifest = {'source':{'cells':n}, 'qc':{'retained':int(mask.sum())}}
        with tempfile.TemporaryDirectory() as folder:
            a,b = (Path(folder)/key for key in ('a','b'))
            a.mkdir()
            b.mkdir()
            np.savez(a/'cells.npz', **arrays)
            with patch('tempfile.TemporaryFile', side_effect=AssertionError('unexpected scratch file')):
                other = dict(arrays, cell_id=arrays['cell_id'].astype('>U8'))
                with zipfile.ZipFile(b/'cells.npz', 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                    for name, values in other.items():
                        with archive.open(name + '.npy', 'w') as member:
                            np.lib.format.write_array(member, values, version=(2, 0), allow_pickle=False)
                self.assertEqual(_compare_same_source(a,manifest,b,manifest), {
                    'comparable':True, 'bothRetained':4097, 'bothExcluded':4096, 'added':0, 'removed':0})
                wrong_count = dict(manifest, qc={'retained':0})
                with self.assertRaisesRegex(ValueError, 'selection_changed'):
                    _compare_same_source(a,manifest,b,wrong_count)
                for name, last in [('source_row',-1),('cell_id','另'),('reason_bits',7),('retained',False)]:
                    bad = other[name].copy()
                    bad[-1] = last
                    np.savez(b/'cells.npz', **dict(other, **{name:bad}))
                    with self.subTest(field=name), self.assertRaisesRegex(ValueError, 'selection_changed'):
                        _compare_same_source(a,manifest,b,manifest)
                np.savez(b/'cells.npz', **dict(other, donor_id=np.zeros(n)))
                with self.assertRaisesRegex(ValueError, 'selection_changed'):
                    _compare_same_source(a,manifest,b,manifest)
                # Damage the last data byte of an unused stored member, leaving its header intact.
                np.savez(b/'cells.npz', **other)
                with zipfile.ZipFile(b/'cells.npz') as archive:
                    with archive.open('donor_id.npy') as member:
                        offset = archive.fp.tell() + archive.getinfo('donor_id.npy').file_size - 1
                with (b/'cells.npz').open('r+b') as stream:
                    stream.seek(offset)
                    stream.write(b'X')
                with self.assertRaisesRegex(ValueError, 'selection_changed'):
                    _compare_same_source(a,manifest,b,manifest)

    def test_all_cell_results_and_retained_h5ad_preserve_alignment_and_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            source = self.make_input(directory); before = file_digest(source)
            artifact = Path(directory) / 'selection'
            report = inspect(source, options={'donorColumn':'subject','minGenes':2,'maxMitoPct':20}, artifact_dir=artifact)
            selection = report['selection']
            manifest, arrays = load_selection(artifact, selection)
            np.testing.assert_array_equal(arrays['retained'], [True,False,False,True])
            self.assertEqual(report['qc']['retained'], 2)
            self.assertEqual(report['qc']['excluded'], 2)
            self.assertEqual(arrays['reason_bits'][1] & 1, 1)
            bundle = Path(directory) / 'qc.zip'
            export_selection(source, artifact, bundle, selection, 'export_qc')
            with zipfile.ZipFile(bundle) as archive:
                saved = json.loads(archive.read('manifest.json'))
                rows = list(csv.DictReader(io.StringIO(archive.read('cells.tsv').decode()), delimiter='\t'))
            self.assertEqual(len(rows), 4)
            self.assertEqual([row['retained'] for row in rows], ['True','False','False','True'])
            self.assertEqual(rows[1]['cell_id'], 'duplicate')
            self.assertEqual(rows[1]['donor_missing'], 'True')
            self.assertEqual(rows[1]['mito_percent'], '')
            self.assertEqual(saved['qc']['options']['donorColumn'], 'subject')
            self.assertEqual(saved['source']['sha256'], before)
            destination = Path(directory) / 'retained.h5ad'
            receipt = export_selection(source, artifact, destination, selection, 'export_h5ad')
            output = ad.read_h5ad(destination); original = ad.read_h5ad(source)
            self.assertEqual(output.shape, (2,3))
            self.assertEqual(list(output.obs_names), ['duplicate','c3'])
            np.testing.assert_array_equal(output.X.toarray(), original.X[[0,3],:].toarray())
            np.testing.assert_array_equal(output.layers['counts'].toarray(), original.layers['counts'][[0,3],:].toarray())
            np.testing.assert_array_equal(output.raw.X.toarray(), original.raw.X[[0,3],:].toarray())
            np.testing.assert_array_equal(output.obsm['embedding'], original.obsm['embedding'][[0,3]])
            np.testing.assert_array_equal(output.obsp['pairwise'].toarray(), np.eye(2))
            self.assertEqual(output.uns['original'], 'preserve me')
            provenance = output.uns[receipt['provenanceKey']]
            self.assertEqual(json.loads(provenance['manifest_json']), manifest)
            columns = json.loads(provenance['obs_columns_json'])
            self.assertEqual(list(output.obs[columns['source_row']]), [0,3])
            self.assertEqual(list(output.obs[columns['donor_id']]), ['A','B'])
            self.assertEqual(file_digest(source), before)
            self.assertEqual(receipt['sha256'], file_digest(destination))

    def test_qc_zip_streams_legacy_wide_ids_and_keeps_published_files_on_failure(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = self.make_input(root)
            run = root / 'history'
            report = inspect(source, options={'donorColumn':'subject', 'minGenes':1}, artifact_dir=run)
            with np.load(run/'cells.npz', allow_pickle=False) as saved:
                arrays = dict(saved)
            long_id = '😀' + '\0' * 34 + '末'
            arrays['cell_id'] = np.array(['a"\t\r\nb', long_id, long_id, ''], dtype='>U128')
            arrays['donor_id'] = np.array(['Ω','', 'A\tB','尾'], dtype='<U80')
            arrays['mito_percent'] = np.array([np.nan, np.inf, -np.inf, -0.0], dtype='>f4')
            arrays['reason_bits'] = np.array([64, 3, 0, 0], dtype='>u2')
            arrays['retained'] = arrays['reason_bits'] == 0
            manifest = json.loads((run/'manifest.json').read_bytes())
            manifest['qc'].update(retained=2, excluded=2)

            def write_legacy():
                np.savez(run/'cells.npz', **arrays)
                manifest['selectionSha256'] = file_digest(run/'cells.npz')
                (run/'manifest.json').write_text(json.dumps(manifest))
                return dict(report['selection'], sha256=manifest['selectionSha256'],
                            manifestSha256=file_digest(run/'manifest.json'), retained=2, excluded=2)

            receipt = write_legacy()
            output = root / 'table.zip'
            source.rename(root/'moved.h5ad')
            with (patch('causalmed_worker.selection._QC_READ_BYTES', 64),
                  patch('causalmed_worker.selection.map_selection_arrays',
                        side_effect=AssertionError('unexpected full archive mapping')),
                  patch('zipfile.ZIP64_LIMIT', 256)):
                actual = export_selection(source, run, output, receipt, 'export_qc')
            self.assertEqual((actual['retained'], actual['excluded']), (2, 2))
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(archive.getinfo('cells.tsv').extract_version, zipfile.ZIP64_VERSION)
                self.assertIsNone(archive.testzip())
                self.assertEqual(json.loads(archive.read('manifest.json')), manifest)
                rows = list(csv.DictReader(io.StringIO(archive.read('cells.tsv').decode(), newline=''),
                                           delimiter='\t'))
            self.assertEqual([r['source_row'] for r in rows], ['0','1','2','3'])
            self.assertEqual([r['cell_id'] for r in rows], arrays['cell_id'].tolist())
            self.assertEqual([r['donor_id'] for r in rows], arrays['donor_id'].tolist())
            self.assertEqual([r['mito_percent'] for r in rows], ['', '', '', '-0.0'])
            self.assertEqual([r['reason_bits'] for r in rows], ['64','3','0','0'])
            self.assertEqual([r['zeroCounts'] for r in rows], ['False','True','False','False'])
            self.assertEqual([r['retained'] for r in rows], ['False','False','True','True'])
            alias = root/'saved.zip'
            os.link(run/'cells.npz', alias)
            with self.assertRaisesRegex(ValueError, 'source_conflict'):
                export_selection(source, run, alias, receipt, 'export_qc')
            self.assertEqual(file_digest(alias), receipt['sha256'])

            # A late semantic failure must leave standalone destinations and Rust staging safe.
            arrays['source_row'][-1] = 1
            bad = write_legacy()
            published = file_digest(output)
            empty = root/'stage.partial'
            empty.touch()
            absent = root/'absent.zip'
            for dest in [output, empty, absent]:
                with self.assertRaisesRegex(ValueError, 'selection_changed'):
                    export_selection(source, run, dest, bad, 'export_qc')
            self.assertEqual(file_digest(output), published)
            self.assertEqual(empty.stat().st_size, 0)
            self.assertFalse(absent.exists())

    def test_changed_source_or_artifacts_and_original_alias_cannot_be_exported(self):
        with tempfile.TemporaryDirectory() as directory:
            source = self.make_input(directory); artifact = Path(directory)/'selection'
            report = inspect(source, options={'minGenes':0}, artifact_dir=artifact)
            output = Path(directory)/'out.h5ad'
            with self.assertRaisesRegex(ValueError,'source_conflict'):
                export_selection(source,artifact,source,report['selection'],'export_h5ad')
            alias = Path(directory)/'alias.h5ad'; os.link(source,alias)
            with self.assertRaisesRegex(ValueError,'source_conflict'):
                export_selection(source,artifact,alias,report['selection'],'export_h5ad')
            with source.open('ab') as stream: stream.write(b'changed')
            with self.assertRaisesRegex(ValueError,'file_changed'):
                export_selection(source,artifact,output,report['selection'],'export_h5ad')
            self.assertFalse(output.exists())
            # The full QC archive remains usable without rereading a moved/changed source.
            export_selection(source,artifact,Path(directory)/'qc.zip',report['selection'],'export_qc')
            with (artifact/'cells.npz').open('ab') as stream: stream.write(b'tampered')
            with self.assertRaisesRegex(ValueError,'selection_changed'):
                export_selection(source,artifact,output,report['selection'],'export_h5ad')

    def test_empty_selection_can_be_saved_but_not_written_as_retained_h5ad(self):
        with tempfile.TemporaryDirectory() as directory:
            source = self.make_input(directory); artifact = Path(directory)/'selection'
            report = inspect(source, options={'minGenes':100}, artifact_dir=artifact)
            self.assertEqual(report['selection']['retained'],0)
            export_selection(source,artifact,Path(directory)/'empty-qc.zip',report['selection'],'export_qc')
            with self.assertRaisesRegex(ValueError,'empty_selection'):
                export_selection(source,artifact,Path(directory)/'empty.h5ad',report['selection'],'export_h5ad')

    def test_invalid_counts_do_not_create_a_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            source = self.make_input(directory)
            data = ad.read_h5ad(source); data.X.data[0] = -1; data.write_h5ad(source)
            report = inspect(source, artifact_dir=Path(directory)/'selection')
            self.assertNotIn('selection',report)
            self.assertFalse((Path(directory)/'selection/cells.npz').exists())

    @unittest.skipUnless(os.environ.get('CAUSALMED_TEST_DONOR_H5AD'), 'Set public Kang2018 path')
    def test_public_donor_file_round_trip(self):
        source = Path(os.environ['CAUSALMED_TEST_DONOR_H5AD']); before = file_digest(source)
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory)/'selection'
            report = inspect(source, options={'donorColumn':'replicate'}, artifact_dir=artifact)
            output = Path(directory)/'kang-retained.h5ad'
            receipt = export_selection(source, artifact, output, report['selection'], 'export_h5ad')
            data = ad.read_h5ad(output,backed='r')
            try:
                self.assertEqual(data.shape, (24562,15706))
                self.assertEqual(data.obs['replicate'].nunique(),8)
                self.assertEqual(json.loads(data.uns[receipt['provenanceKey']]['manifest_json'])['qc']['options']['donorColumn'],'replicate')
            finally: data.file.close()
        self.assertEqual(file_digest(source),before)
