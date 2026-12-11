"""Immutable, per-cell QC selections and read-only-source export helpers."""
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid

if 'open_research_h5ad' not in globals():
    from causalmed_worker.backed import open_research_h5ad, iter_annotation_matches, iter_frame_index, index_text_values, referenced_donor_blocks, scratch_vector

if 'DonorExportColumn' not in globals():
    from causalmed_worker.stream_export import DonorExportColumn

QC_REASONS = ['zeroCounts', 'lowGenes', 'highGenes', 'lowCounts', 'highCounts', 'highMito']


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def save_selection(directory, report, arrays):
    import numpy as np
    import zipfile
    if 'QcArray' not in globals():
        from causalmed_worker.qc import QcArray
    else:
        QcArray = globals()['QcArray']

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    selection_path = directory / 'cells.npz'
    with zipfile.ZipFile(selection_path, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for key, values in arrays.items():
            with archive.open(key + '.npy', 'w', force_zip64=True) as member:
                if isinstance(values, QcArray):
                    values.write(member)
                else:
                    np.lib.format.write_array(member, values, allow_pickle=False)
    analysis_id = str(uuid.uuid4())
    created = datetime.now(timezone.utc).isoformat()
    manifest = {
        'schemaVersion': 1, 'analysisId': analysis_id, 'createdAt': created,
        'algorithm': 'causalmed-count-qc-v1', 'anndataVersion': report['anndataVersion'],
        'source': {key: report[key] for key in ('name', 'sha256', 'cells', 'genes')},
        'cellIdentity': 'zero-based source row index plus original obs_name; duplicates preserved',
        'reasonBits': {name: 1 << index for index, name in enumerate(QC_REASONS)},
        'qc': report['qc'], 'selectionSha256': file_digest(selection_path),
    }
    manifest_path = directory / 'manifest.json'
    with manifest_path.open('x', encoding='utf-8') as stream:
        json.dump(manifest, stream, ensure_ascii=False, allow_nan=False, sort_keys=True)
    return {'id': analysis_id, 'createdAt': created, 'sha256': manifest['selectionSha256'],
            'manifestSha256': file_digest(manifest_path), 'retained': report['qc']['retained'],
            'excluded': report['qc']['excluded']}


def selection_manifest(directory, expected):
    directory = Path(directory)
    manifest_path, cells_path = directory / 'manifest.json', directory / 'cells.npz'
    if file_digest(manifest_path) != expected['manifestSha256'] or file_digest(cells_path) != expected['sha256']:
        raise ValueError('selection_changed')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest['analysisId'] != expected['id'] or manifest['selectionSha256'] != expected['sha256']:
        raise ValueError('selection_changed')
    return manifest


def _check_qc_rows(rows, retained, reasons, start):
    import numpy as np
    if (not np.array_equal(rows, np.arange(start, start + len(rows)))
            or not np.array_equal(retained, reasons == 0)):
        raise ValueError('selection_changed')


def selection_arrays(directory, manifest):
    import numpy as np
    n = manifest['source']['cells']
    arrays = map_selection_arrays(Path(directory) / 'cells.npz', n)
    if arrays['retained'].dtype != np.bool_:
        raise ValueError('selection_changed')
    retained = 0
    for start in range(0, n, 8192):
        stop = min(start + 8192, n)
        block = slice(start, stop)
        mask = arrays['retained'][block]
        _check_qc_rows(arrays['source_row'][block], mask, arrays['reason_bits'][block], start)
        retained += int(mask.sum())
    if retained != manifest['qc']['retained']:
        raise ValueError('selection_changed')
    return arrays


def load_selection(directory, expected):
    manifest = selection_manifest(directory, expected)
    return manifest, selection_arrays(directory, manifest)


_QC_MEMBER_KINDS = {
    'source_row': 'iu', 'cell_id': 'U', 'retained': 'b', 'reason_bits': 'iu',
    'total_counts': 'fiu', 'detected_genes': 'iu', 'mito_percent': 'f',
    'donor_id': 'U', 'donor_missing': 'b',
}
_QC_READ_BYTES = 1024 * 1024


def _read_exact(member, size):
    data = member.read(size)
    if len(data) != size:
        raise ValueError('selection_changed')
    return data


@contextmanager
def _qc_archive(path, length):
    """Keep requested members open and validate their NPY headers before use."""
    import zipfile
    import zlib
    import numpy as np
    readers = {(1, 0): np.lib.format.read_array_header_1_0,
               (2, 0): np.lib.format.read_array_header_2_0}
    try:
        with zipfile.ZipFile(path) as archive, ExitStack() as streams:
            names = archive.namelist()
            if any(names.count(key + '.npy') != 1 for key in _QC_MEMBER_KINDS):
                raise ValueError('selection_changed')

            def open_field(key):
                info = archive.getinfo(key + '.npy')
                member = streams.enter_context(archive.open(info))
                version = np.lib.format.read_magic(member)
                if version not in readers:
                    raise ValueError('selection_changed')
                shape, _, dtype = readers[version](member)
                size = length * dtype.itemsize
                if (shape != (length,) or dtype.kind not in _QC_MEMBER_KINDS[key]
                        or info.file_size - member.tell() != size):
                    raise ValueError('selection_changed')
                return member, dtype

            yield open_field
    except (zipfile.BadZipFile, zlib.error, EOFError, TypeError, ValueError) as error:
        raise ValueError('selection_changed') from error


def _map_qc_member(field, length):
    import shutil
    import tempfile
    import numpy as np

    member, dtype = field
    size = length * dtype.itemsize
    if not size:
        return np.empty(length, dtype=dtype)
    with tempfile.TemporaryFile() as backing:
        shutil.copyfileobj(member, backing, length=_QC_READ_BYTES)
        if backing.tell() != size:
            raise ValueError('selection_changed')
        backing.flush()
        return np.memmap(backing, dtype=dtype, mode='r', shape=(length,))


def map_selection_arrays(path, length):
    """Inflate each NPY member to anonymous disk storage, then map it read-only."""
    with _qc_archive(path, length) as open_field:
        return {key: _map_qc_member(open_field(key), length) for key in _QC_MEMBER_KINDS}


def _drain_qc_member(field, length):
    member, dtype = field
    size = length * dtype.itemsize
    for offset in range(0, size, _QC_READ_BYTES):
        _read_exact(member, min(_QC_READ_BYTES, size - offset))


def _qc_block(field, rows):
    import numpy as np
    member, dtype = field
    return np.frombuffer(_read_exact(member, rows * dtype.itemsize), dtype=dtype, count=rows)


def _check_cell_ids(left, right, rows):
    """Match fixed-width Unicode by value across widths and byte orders."""
    import numpy as np
    left_stream, left_dtype = left
    right_stream, right_dtype = right
    if left_dtype == right_dtype:
        size = rows * left_dtype.itemsize
        for offset in range(0, size, _QC_READ_BYTES):
            count = min(size - offset, _QC_READ_BYTES)
            if _read_exact(left_stream, count) != _read_exact(right_stream, count):
                raise ValueError('selection_changed')
        return
    width = max(left_dtype.itemsize, right_dtype.itemsize)
    if width <= _QC_READ_BYTES and min(left_dtype.itemsize, right_dtype.itemsize) > 0:
        step = max(1, _QC_READ_BYTES // width)
        for start in range(0, rows, step):
            count = min(rows - start, step)
            if not np.array_equal(_qc_block(left, count), _qc_block(right, count)):
                raise ValueError('selection_changed')
        return
    # One row may itself exceed the read budget. Compare UTF-32 units, then
    # require zero padding in the wider field, including legacy zero-width IDs.
    common = min(left_dtype.itemsize, right_dtype.itemsize)
    longer, longer_dtype = left if left_dtype.itemsize >= right_dtype.itemsize else right
    for _ in range(rows):
        for offset in range(0, common, _QC_READ_BYTES):
            count = min(common - offset, _QC_READ_BYTES)
            a = np.frombuffer(_read_exact(left_stream, count), left_dtype.str[0] + 'u4')
            b = np.frombuffer(_read_exact(right_stream, count), right_dtype.str[0] + 'u4')
            if not np.array_equal(a, b):
                raise ValueError('selection_changed')
        for offset in range(common, longer_dtype.itemsize, _QC_READ_BYTES):
            data = _read_exact(longer, min(longer_dtype.itemsize - offset, _QC_READ_BYTES))
            if data.count(0) != len(data):
                raise ValueError('selection_changed')


@contextmanager
def _qc_comparison_fields(directory, length):
    """Drain unused fields to verify lengths and ZIP CRCs without scratch files."""
    with _qc_archive(Path(directory) / 'cells.npz', length) as open_field:
        fields = {}
        for key in _QC_MEMBER_KINDS:
            member, dtype = open_field(key)
            if key in ('source_row', 'cell_id', 'retained', 'reason_bits'):
                fields[key] = member, dtype
            else:
                _drain_qc_member((member, dtype), length)
                member.close()
        yield fields


def _compare_same_source(left_dir, left, right_dir, right):
    import numpy as np
    n = left['source']['cells']
    if n != right['source']['cells']:
        raise ValueError('selection_changed')
    with _qc_comparison_fields(left_dir, n) as a, _qc_comparison_fields(right_dir, n) as b:
        _check_cell_ids(a['cell_id'], b['cell_id'], n)
        retained = [0, 0]
        both = 0
        for start in range(0, n, 8192):
            stop = min(start + 8192, n)
            count = stop - start
            masks = []
            for side, fields in enumerate((a, b)):
                mask = _qc_block(fields['retained'], count)
                _check_qc_rows(_qc_block(fields['source_row'], count), mask,
                               _qc_block(fields['reason_bits'], count), start)
                retained[side] += int(np.count_nonzero(mask))
                masks.append(mask)
            both += int(np.count_nonzero(masks[0] & masks[1]))
        if retained != [left['qc']['retained'], right['qc']['retained']]:
            raise ValueError('selection_changed')
    left_count, right_count = retained
    return dict(comparable=True, bothRetained=both, removed=left_count - both,
                added=right_count - both, bothExcluded=n - left_count - right_count + both)


def _wide_qc_text(member, dtype, *, max_chars=None):
    """Decode one padded UTF-32 slot. Return None if its text exceeds max_chars."""
    encoding = 'utf-32-be' if dtype.str.startswith('>') else 'utf-32-le'
    parts = []
    pending_nuls = 0
    too_long = False
    for offset in range(0, dtype.itemsize, _QC_READ_BYTES):
        chunk = _read_exact(member, min(dtype.itemsize - offset, _QC_READ_BYTES))
        if too_long:
            continue
        used = (len(chunk.rstrip(b'\x00')) + 3) // 4 * 4
        if max_chars is not None and used and offset + used > max_chars * 4:
            too_long = True
            continue
        if used:
            if pending_nuls:
                parts.append('\x00' * pending_nuls)
            parts.append(chunk[:used].decode(encoding))
            pending_nuls = 0
        pending_nuls += (len(chunk) - used) // 4
    return None if too_long else ''.join(parts)


def _check_archived_index(frame, field):
    """Match source IDs to sequential NPY data, including padded legacy Unicode."""
    import numpy as np
    import pandas as pd

    member, dtype = field
    step = max(1, _QC_READ_BYTES // max(1, dtype.itemsize))
    for _, block in iter_frame_index(frame):
        # A missing value can promote a whole numeric block to floats, including
        # its nonmissing IDs. Convert that source block before splitting NPZ reads.
        value_dtype = block.cat.categories.dtype if isinstance(block.dtype, pd.CategoricalDtype) else block.dtype
        numeric = pd.api.types.is_numeric_dtype(value_dtype)
        numeric_text = index_text_values(block, dtype) if numeric else None
        if numeric and numeric_text is None:
            raise ValueError('selection_changed')
        for start in range(0, len(block), step):
            span = slice(start, start + step)
            part = numeric_text[span] if numeric else index_text_values(block.iloc[span], dtype)
            if part is None:
                raise ValueError('selection_changed')
            if not dtype.itemsize:
                match = np.all(part == '')
            elif dtype.itemsize > _QC_READ_BYTES:
                match = part[0] == _wide_qc_text(member, dtype)
            else:
                match = np.array_equal(part, _qc_block(field, len(part)))
            if not match:
                raise ValueError('selection_changed')


def _outcome_donor_codes(field, length, donor_labels, reference):
    """Encode the captured census once. Zero identifies an uncaptured label."""
    import numpy as np

    member, dtype = field
    lookup = {label: code for code, label in enumerate(donor_labels, 1)}
    longest = max(map(len, lookup), default=0)
    codes = scratch_vector(length, np.min_scalar_type(len(donor_labels)), memory_limit=_QC_READ_BYTES)
    step = max(1, min(8192, _QC_READ_BYTES // max(1, dtype.itemsize)))

    def encode(start, count, source=None):
        for offset in range(0, count, step):
            n = min(step, count - offset)
            if not dtype.itemsize:
                labels = [''] * n
            elif dtype.itemsize > _QC_READ_BYTES:
                limit = max(longest, len(source[offset])) if source is not None else longest
                labels = [_wide_qc_text(member, dtype, max_chars=limit)]
            else:
                labels = _qc_block(field, n).tolist()
            if source is not None and labels != source[offset:offset + n]:
                raise ValueError('selection_changed')
            codes[start + offset:start + offset + n] = [lookup.get(label, 0) for label in labels]

    if reference is None:
        encode(0, length)
    else:
        end = 0
        for start, block in reference:
            if start != end:
                raise ValueError('selection_changed')
            source = block.astype('string').fillna('').tolist()
            encode(start, len(source), source)
            end += len(source)
        if end != length:
            raise ValueError('selection_changed')
    return codes


class OutcomeSelectionError(ValueError):
    """An unreadable saved QC artifact invalidates the entire observation."""


def _read_outcome_selection(directory, manifest, frame, donor_labels):
    """Yield validated selection metadata followed by library totals in source order."""
    import numpy as np

    n = manifest['source']['cells']
    try:
        if len(frame) != n:
            raise ValueError('selection_changed')
        with _qc_archive(Path(directory) / 'cells.npz', n) as open_field:
            _check_archived_index(frame, open_field('cell_id'))
            reference = referenced_donor_blocks(frame, manifest['qc']['options']['donorColumn'])
            codes = _outcome_donor_codes(open_field('donor_id'), n, donor_labels, reference)
            retained = scratch_vector(n, np.bool_, memory_limit=_QC_READ_BYTES)
            flags = open_field('retained')
            rows, reasons = open_field('source_row'), open_field('reason_bits')
            missing_flags = open_field('donor_missing')
            count_retained = missing = 0
            for start in range(0, n, 8192):
                count = min(8192, n - start)
                mask = _qc_block(flags, count)
                _check_qc_rows(_qc_block(rows, count), mask, _qc_block(reasons, count), start)
                retained[start:start + count] = mask
                count_retained += int(np.count_nonzero(mask))
                missing += int(np.count_nonzero(mask & _qc_block(missing_flags, count)))
            if count_retained != manifest['qc']['retained']:
                raise ValueError('selection_changed')
            for key in ('detected_genes', 'mito_percent'):
                _drain_qc_member(open_field(key), n)
            totals = open_field('total_counts')
            yield retained, codes, missing
            for start in range(0, n, 8192):
                yield start, _qc_block(totals, min(8192, n - start))
    except (OSError, ValueError) as error:
        raise OutcomeSelectionError('selection_changed') from error


@contextmanager
def outcome_selection(directory, manifest, frame, donor_labels):
    """Keep the archive open until aggregation and CRC verification finish."""
    with closing(_read_outcome_selection(directory, manifest, frame, donor_labels)) as reader:
        retained, codes, missing = next(reader)
        yield retained, codes, missing, reader
        # An early feature or expression issue still requires the remainder's CRC.
        for _ in reader:
            pass


def _qc_table_blocks(fields, n):
    row_bytes = sum(dtype.itemsize for _, dtype in fields.values())
    # TSV conversion also creates Python scalar objects for each row.
    step = max(1, min(1024, _QC_READ_BYTES // row_bytes))
    for start in range(0, n, step):
        count = min(step, n - start)
        block = {}
        for key, (member, dtype) in fields.items():
            if not dtype.itemsize:
                block[key] = [''] * count
            elif dtype.kind == 'U' and dtype.itemsize > _QC_READ_BYTES:
                block[key] = [_wide_qc_text(member, dtype)]
            else:
                block[key] = _qc_block((member, dtype), count)
        _check_qc_rows(block['source_row'], block['retained'], block['reason_bits'], start)
        yield start, block


def _write_qc_table(path, directory, manifest, progress):
    import csv
    import io
    import zipfile
    import numpy as np

    n = manifest['source']['cells']
    retained = 0
    flags = [tuple(bool(bits & (1 << i)) for i in range(len(QC_REASONS)))
             for bits in range(1 << len(QC_REASONS))]
    with _qc_archive(Path(directory) / 'cells.npz', n) as open_field:
        fields = {key: open_field(key) for key in _QC_MEMBER_KINDS}
        # A UTF-32 slot covers a UTF-8 character or a doubled ASCII quote.
        # Allow 256 bytes per row for numbers, flags, delimiters and outer quotes.
        # ZipFile applies its usual ZIP64 safety margin to this upper bound.
        table = zipfile.ZipInfo('cells.tsv')
        table.compress_type = zipfile.ZIP_DEFLATED
        table.file_size = n * (256 + fields['cell_id'][1].itemsize + fields['donor_id'][1].itemsize) + 512
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, allow_nan=False, sort_keys=True))
            with (archive.open(table, 'w') as raw,
                  io.TextIOWrapper(raw, encoding='utf-8', newline='') as text):
                writer = csv.writer(text, delimiter='\t')
                writer.writerow(['source_row', 'cell_id', 'retained', 'reason_bits', *QC_REASONS,
                                 'total_counts', 'detected_genes', 'mito_percent', 'donor_id', 'donor_missing'])
                last_bucket = -1
                for start, block in _qc_table_blocks(fields, n):
                    retained += int(np.count_nonzero(block['retained']))
                    mito = block['mito_percent']
                    percentages = [float(value) if valid else '' for value, valid in zip(mito.tolist(), np.isfinite(mito))]
                    columns = {key: values.tolist() if isinstance(values, np.ndarray) else values
                               for key, values in block.items() if key != 'mito_percent'}
                    for row, cell, keep, bits, total, genes, percent, donor, missing in zip(
                            columns['source_row'], columns['cell_id'], columns['retained'], columns['reason_bits'],
                            columns['total_counts'], columns['detected_genes'], percentages, columns['donor_id'],
                            columns['donor_missing'], strict=True):
                        writer.writerow((row, cell, keep, bits, *flags[bits & (len(flags) - 1)],
                                         float(total), genes, percent, donor, missing))
                    bucket = start * 20 // n
                    if bucket != last_bucket:
                        progress(10 + start * 75 // n, 'writing')
                        last_bucket = bucket
            if retained != manifest['qc']['retained']:
                raise ValueError('selection_changed')
    return retained


def _export_qc_table(output, directory, manifest, progress):
    import tempfile
    # Rust supplies an empty staging file and owns its cleanup after cancellation.
    if output.is_file() and output.stat().st_size == 0:
        try:
            return _write_qc_table(output, directory, manifest, progress)
        except Exception:
            with output.open('wb'):
                pass
            raise
    # Standalone callers may supply an existing destination. Publish only a validated ZIP.
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        staged = Path(stage) / 'qc.zip'
        staged.touch(mode=0o600)
        retained = _write_qc_table(staged, directory, manifest, progress)
        staged.replace(output)
        return retained


def export_selection(source, directory, output, expected, kind, progress=lambda percent, phase: None, definition=None):
    import numpy as np
    progress(2, 'selection')
    manifest = selection_manifest(directory, expected)
    output = Path(output)
    if output.resolve() == Path(source).resolve() or (output.exists() and Path(source).exists() and output.samefile(source)):
        raise ValueError('source_conflict')
    if output.exists():
        for name in ('cells.npz', 'manifest.json', 'report.json'):
            saved = Path(directory) / name
            if saved.exists() and output.samefile(saved):
                raise ValueError('source_conflict')
    # Rust owns the staging file and publishes after verifying the worker receipt.
    if kind == 'export_qc':
        retained = _export_qc_table(output, directory, manifest, progress)
        provenance_key = ''
    elif kind in ('export_h5ad', 'export_cohort'):
        arrays = selection_arrays(directory, manifest)
        progress(5, 'checksum')
        if not Path(source).is_file() or file_digest(source) != manifest['source']['sha256']:
            raise ValueError('file_changed')
        if not np.any(arrays['retained']):
            raise ValueError('empty_selection')
        before = Path(source).stat()
        matched = manifest['source']['cells']
        if kind == 'export_cohort':
            if not isinstance(definition, dict) or len(definition.get('json', '').encode('utf-8')) > 65536 or hashlib.sha256(definition.get('json', '').encode('utf-8')).hexdigest() != definition.get('sha256'):
                raise ValueError('invalid_export')
            payload = json.loads(definition['json'])
            observation = payload['alignment']['observation']
            if payload['sourceSha256'] != manifest['source']['sha256'] or observation['qcId'] != expected['id'] or observation['manifestSha256'] != expected['manifestSha256'] or payload['metadata']['donorColumn'] != manifest['qc']['options']['donorColumn']:
                raise ValueError('selection_changed')
            data = open_research_h5ad(source)
            try:
                selected = scratch_vector(data.n_obs, np.bool_)
                selected[:] = True
                for role, single, many in (('conditionColumn', payload['conditionValue'], payload.get('conditionValues', [])), ('perturbationColumn', payload['perturbationValue'], payload.get('perturbationValues', []))):
                    if not isinstance(many, list) or (many and (not 2 <= len(many) <= 20 or any(not isinstance(v, str) or not v.strip() or len(v.encode('utf-8')) > 200 or '\0' in v for v in many) or many != sorted(set(many)) or many[0] != single)):
                        raise ValueError('invalid_export')
                    values = many or [single]
                    column = payload['metadata'][role]
                    if not column or column not in data.obs or not isinstance(single, str) or not single.strip():
                        raise ValueError('invalid_export')
                    for start, matches in iter_annotation_matches(data.obs, column, values):
                        selected[start:start + len(matches)] &= matches
            finally:
                data.file.close()
            matched = int(selected.sum())
            row_digest = hashlib.sha256()
            parent_retained = arrays['retained']
            for start in range(0, len(selected), 8192):
                block = slice(start, start + 8192)
                selected[block] &= parent_retained[block]
                row_digest.update(arrays['source_row'][block][selected[block]].astype('<i8').tobytes())
            if not selected.any():
                raise ValueError('empty_selection')
            arrays['retained'] = selected
            mappings = {m['label']: m for m in payload['alignment']['settings']['mappings']}
            arrays['canonical_donor_id'] = DonorExportColumn(arrays['donor_id'], mappings)
            arrays['canonical_donor_reviewed'] = DonorExportColumn(arrays['donor_id'], mappings, reviewed=True)
            manifest['cohort'] = {'definition_json': definition['json'], 'definition_sha256': definition['sha256'], 'matched': matched, 'retained': int(arrays['retained'].sum()), 'source_rows_sha256': row_digest.hexdigest(), 'selection_rule': 'exact-value OR within each role; condition AND perturbation AND parent QC retained; missing values excluded'}
        writer = globals().get('stream_retained_h5ad')
        if writer is None:
            from causalmed_worker.stream_export import stream_retained_h5ad as writer
        provenance_key, streaming = writer(source, output, manifest, arrays, expected, progress)
        retained = int(arrays['retained'].sum())
        after = Path(source).stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or file_digest(source) != manifest['source']['sha256']:
            raise ValueError('file_changed')
    else:
        raise ValueError('invalid_export')
    progress(95, 'export_verify')
    return {'kind': kind, 'selectionId': manifest['analysisId'], 'sourceSha256': manifest['source']['sha256'],
            'sha256': file_digest(output), 'bytes': output.stat().st_size,
            'retained': retained, 'excluded': manifest['source']['cells'] - retained,
            'definitionId': payload['id'] if kind == 'export_cohort' else None, 'definitionSha256': definition['sha256'] if kind == 'export_cohort' else None, 'matched': matched if kind == 'export_cohort' else None,
            'provenanceKey': provenance_key, 'streaming': streaming if kind in ('export_h5ad', 'export_cohort') else None, 'createdAt': datetime.now(timezone.utc).isoformat()}


def compare_selections(left_dir, left, right_dir, right):
    a = selection_manifest(left_dir, left)
    b = selection_manifest(right_dir, right)
    result = {'leftId': left['id'], 'rightId': right['id'], 'comparable': False}
    if a['source']['sha256'] != b['source']['sha256']:
        sides = {}
        for side, manifest, selection in (('left', a, left), ('right', b, right)):
            qc = manifest['qc']
            composition = qc.get('composition', {})
            if composition.get('status') in ('complete', 'sample', 'donor_limit', 'type_limit'):
                sides[side] = dict(composition, manifestSha256=selection['manifestSha256'],
                                   column=qc['options']['cellTypeColumn'])
        statuses = [entry['status'] for entry in sides.values()]
        if statuses == ['complete', 'complete']:
            result['composition'] = sides
        elif statuses == ['sample', 'sample']:
            result['sampleCompositions'] = sides
        else:
            result['annotationSummaries'] = sides
        return result
    result.update(_compare_same_source(left_dir, a, right_dir, b))
    return result
