"""Read-only single-feature observations; no predictions or cell-level IPC."""
import hashlib
import json
from pathlib import Path

if 'open_research_h5ad' not in globals():
    from causalmed_worker.backed import open_research_h5ad, iter_frame_index, iter_annotation_column, scratch_vector


if 'outcome_selection' not in globals():
    from causalmed_worker.selection import OutcomeSelectionError, file_digest, selection_manifest, outcome_selection


if 'expression_matrix' not in globals():
    from causalmed_worker.qc import expression_matrix


if 'retained_row_index' not in globals():
    from causalmed_worker.stream_export import retained_row_index


def match_feature_space(frame, column, target, row):
    """Match in source order and hash the historical sorted JSON representation."""
    import sqlite3
    from contextlib import closing

    blocks = iter_frame_index(frame) if column == '_index' else iter_annotation_column(frame, column, include_index=False)
    position = None
    count = matched = 0
    invalid = False
    with closing(sqlite3.connect('')) as database:
        database.execute('PRAGMA cache_size=-1024')
        database.execute('CREATE TABLE features (id TEXT PRIMARY KEY) WITHOUT ROWID')
        for start, block in blocks:
            identifiers = block.astype('string')
            for offset, identifier in enumerate(identifiers):
                if not isinstance(identifier, str) or not identifier.strip():
                    invalid = True
                if isinstance(identifier, str) and identifier == target:
                    position = start + offset
                    matched += 1
            count += len(identifiers)
            database.executemany('INSERT OR IGNORE INTO features VALUES (?)',
                                 ((value,) for value in identifiers if isinstance(value, str)))
        row['matchedFeatures'] = matched
        row['featureCount'] = count
        if matched != 1:
            raise ValueError('feature_missing' if not matched else 'feature_ambiguous')
        if invalid or database.execute('SELECT count(*) FROM features').fetchone()[0] != count:
            raise ValueError('feature_space_invalid')
        digest = hashlib.sha256(b'[')
        separator = b''
        for (identifier,) in database.execute('SELECT id FROM features ORDER BY id COLLATE BINARY'):
            digest.update(separator)
            digest.update(json.dumps(identifier, ensure_ascii=False).encode('utf-8'))
            separator = b','
        digest.update(b']')
        row['featureSpaceSha256'] = digest.hexdigest()
    return position


def inspect_outcome(context, context_sha, jobs, progress=lambda p, s: None):
    # Bound progress traffic even for millions of rows.
    send_progress = progress
    last_percent = [-1]
    def progress(percent, phase):
        if percent != last_percent[0]:
            last_percent[0] = percent
            send_progress(percent, phase)
    results = [_inspect_source(context['spec'], source, jobs[index], index, len(jobs), progress)
               for index, source in enumerate(context['inputs'])]
    return dict(version=1, contextSha256=context_sha, inputs=results)


def _inspect_source(spec, source, job, index, input_count, progress):
    obs = source['cohort']['observation']
    row = dict(sourceSha256=source['sourceSha256'], qcId=obs['qcId'], matrix='', featureCount=0,
               featureSpaceSha256=None, matchedFeatures=0, retained=obs['retained'],
               missingDonorCells=obs['missingRetained'], issues=[], donors=[])
    data = None
    try:
        if job.get('issue'):
            raise ValueError(job['issue'])
        progress(int(index * 95 / max(input_count, 1)), 'checksum')
        path = Path(job['path'])
        try:
            before = path.stat()
            if not path.is_file() or file_digest(path) != source['sourceSha256']:
                raise ValueError('file_changed')
        except OSError:
            raise ValueError('file_changed') from None
        try:
            manifest = selection_manifest(job['selectionDir'], job['selection'])
        except OSError:
            raise ValueError('selection_changed') from None
        if manifest['analysisId'] != obs['qcId'] or manifest['source']['sha256'] != source['sourceSha256'] or job['selection']['manifestSha256'] != obs['manifestSha256']:
            raise ValueError('selection_changed')
        expected = {d['label']: d['retained'] for d in obs['donors'] if d['retained'] > 0}
        data = open_research_h5ad(path)
        # Publish metadata only after the complete QC archive has been verified.
        observed = row.copy()
        with outcome_selection(job['selectionDir'], manifest, data.obs, tuple(expected)) as selection:
            def report_progress(done):
                progress(int((index + done) * 95 / max(input_count, 1)), 'expression')

            _measure_outcome(data, spec, manifest, obs, expected, selection, observed, report_progress)
        row = observed
        if not row['issues']:
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError('file_changed')
    except (OSError, KeyError, ValueError, TypeError) as error:
        _set_outcome_issue(row, error)
    finally:
        if data is not None:
            data.file.close()
    return row


def _set_outcome_issue(row, error):
    allowed = {'file_changed', 'selection_changed', 'feature_missing', 'feature_ambiguous',
               'feature_space_invalid', 'empty_cohort', 'missing_donors', 'invalid_library',
               'invalid_expression', 'matrix_unavailable'}
    code = str(error)
    row['issues'] = [code if code in allowed else 'matrix_unavailable']
    row['donors'] = []


def _backed_feature_vectors(matrix, layout):
    import numpy as np

    group = getattr(matrix, 'group', None)
    if getattr(matrix, 'format', None) != layout or group is None:
        return None
    data, indices, indptr = (group[key] for key in ('data', 'indices', 'indptr'))
    dtype = data.dtype
    if not dtype.isnative or dtype.kind not in 'biuf' or dtype == np.float16:
        return None
    major = matrix.shape[0 if layout == 'csr' else 1]
    if (data.ndim != 1 or indices.shape != data.shape or indices.dtype.kind not in 'iu'
            or indptr.shape != (major + 1,) or indptr.dtype.kind not in 'iu'):
        raise ValueError('matrix_unavailable')
    return data, indices, indptr


def _csr_feature_reader(matrix, column, read_bytes=512 * 1024):
    """Project a backed CSR feature without building an in-memory sparse matrix."""
    from itertools import pairwise

    import numpy as np

    vectors = _backed_feature_vectors(matrix, 'csr')
    if vectors is None:
        return None
    data, indices, indptr = vectors
    step = max(1, read_bytes // (indices.dtype.itemsize + data.dtype.itemsize))
    # Scan short gaps in one call. Larger excluded runs can skip whole chunks.
    index_gap = indices.chunks[0] if indices.chunks else 4096 // indices.dtype.itemsize
    value_chunk = data.chunks[0] if data.chunks else None

    def read(start, mask):
        pointers = indptr[start:start + len(mask) + 1]
        if pointers[0] < 0 or pointers[-1] > len(data) or np.any(pointers[1:] < pointers[:-1]):
            raise ValueError('matrix_unavailable')
        starts, stops = pointers[:-1][mask], pointers[1:][mask]
        values = np.zeros(len(starts), dtype=data.dtype)
        occupied = np.flatnonzero(starts != stops)
        if not len(occupied):
            return values
        # Search only occupied spans. This also excludes zero-length retained rows
        # whose pointers coincide with the next row's first entry.
        starts, stops = starts[occupied], stops[occupied]
        cuts = np.flatnonzero(starts[1:] - stops[:-1] > index_gap) + 1
        for begin, end in pairwise([0, *cuts, len(starts)]):
            stop = int(stops[end - 1])
            for offset in range(int(starts[begin]), stop, step):
                last = min(stop, offset + step)
                hits = np.flatnonzero(indices[offset:last] == column) + offset
                if not len(hits):
                    continue
                rows = np.searchsorted(stops, hits.astype(stops.dtype, copy=False), side='right')
                inside = hits >= starts[rows]
                hits, rows = hits[inside], occupied[rows[inside]]
                if not len(hits):
                    continue
                if value_chunk is None:
                    gaps = np.diff(hits) > 4096 // data.dtype.itemsize
                else:
                    gaps = np.diff(hits // value_chunk) > 1
                cuts = np.flatnonzero(gaps) + 1
                for left, right in pairwise([0, *cuts, len(hits)]):
                    positions = hits[left:right]
                    first = int(positions[0])
                    block = data[first:int(positions[-1]) + 1]
                    # Match CSR-to-dense arithmetic in storage order and source dtype.
                    np.add.at(values, rows[left:right], block[positions - first])
        return values

    return read


def _read_csc_value_points(data, coordinates):
    """Read increasing one-dimensional coordinates in storage order."""
    from contextlib import closing

    import h5py
    import numpy as np

    values = np.empty(len(coordinates), dtype=data.dtype)
    with closing(data.id.get_space()) as file_space:
        # Bound the native HDF5 point descriptors as well as the NumPy buffers.
        for start in range(0, len(coordinates), 4096):
            positions = coordinates[start:start + 4096]
            block = values[start:start + len(positions)]
            file_space.select_elements(positions.reshape(-1, 1))
            with closing(h5py.h5s.create_simple(block.shape)) as memory_space:
                data.id.read(memory_space, file_space, block)
    return values


def _csc_retained_values(data, first, stop, retained):
    import numpy as np

    count = int(np.count_nonzero(retained))
    if not count:
        return np.empty(0, dtype=data.dtype)
    # For a dense tile the point descriptors can cost more than the slice.
    width = data.dtype.itemsize
    length = stop - first
    if count * 4 > length or count * (width + np.dtype(np.uint64).itemsize) > length * width:
        return data[first:stop][retained]

    coordinates = np.flatnonzero(retained).astype(np.uint64)
    coordinates += first
    if int(coordinates[-1]) - int(coordinates[0]) + 1 == count:
        return data[int(coordinates[0]):int(coordinates[-1]) + 1]
    return _read_csc_value_points(data, coordinates)


def _csc_feature_reader(matrix, column, kept, retained_count, read_bytes=512 * 1024):
    """Read a single backed CSC column once, then serve rows in QC block order."""
    import numpy as np

    vectors = _backed_feature_vectors(matrix, 'csc')
    if vectors is None:
        return None
    data, indices, indptr = vectors
    first, stop = map(int, indptr[column:column + 2])
    if not 0 <= first <= stop <= len(data):
        raise ValueError('matrix_unavailable')
    step = max(1, read_bytes // (indices.dtype.itemsize + data.dtype.itemsize))
    dense_bytes = len(kept) * data.dtype.itemsize

    def read_rows(left, right):
        rows = indices[left:right]
        if np.any(rows < 0) or np.any(rows >= len(kept)):
            raise ValueError('matrix_unavailable')
        return rows.astype(np.intp, copy=False)

    if dense_bytes > read_bytes and stop - first <= step:
        # A short column stays sparse even if the row axis is very large.
        rows = read_rows(first, stop)
        retained = kept[rows]
        entries = _csc_retained_values(data, first, stop, retained)
        rows = rows[retained]
        if np.any(rows[1:] < rows[:-1]):
            order = np.argsort(rows, kind='stable')
            rows, entries = rows[order], entries[order]

        def read(start, mask):
            left, right = rows.searchsorted((start, start + len(mask)))
            values = np.zeros(len(mask), dtype=data.dtype)
            np.add.at(values, rows[left:right] - start, entries[left:right])
            return values[mask]

        return read

    # Budget for the index as well as the values. Compact only when it buys a
    # substantial reduction over a full-axis mapping.
    compact_bytes = retained_count * (data.dtype.itemsize + np.dtype(np.int64).itemsize)
    retained_rows = None
    if dense_bytes > read_bytes and compact_bytes <= dense_bytes // 2:
        memory_limit = read_bytes if compact_bytes <= read_bytes else 0
        retained_rows = retained_row_index(kept, count=retained_count, memory_limit=memory_limit)
        values = scratch_vector(retained_count, data.dtype, memory_limit=memory_limit)
    else:
        values = scratch_vector(len(kept), data.dtype, memory_limit=read_bytes)

    for left in range(first, stop, step):
        right = min(stop, left + step)
        rows = read_rows(left, right)
        retained = kept[rows]
        if retained.any():
            destinations = rows[retained]
            if retained_rows is not None:
                # Match the query dtype so NumPy does not widen the mapped index.
                destinations = retained_rows.searchsorted(destinations.astype(retained_rows.dtype, copy=False))
            np.add.at(values, destinations, _csc_retained_values(data, left, right, retained))

    def read(start, mask):
        if retained_rows is not None:
            first = retained_rows.searchsorted(retained_rows.dtype.type(start))
            # Callers supply the saved mask's next row block.
            return values[first:first + np.count_nonzero(mask)]
        return values[start:start + len(mask)][mask]

    return read


def _measure_outcome(data, spec, manifest, obs, expected, selection, row, progress):
    import numpy as np
    from scipy import sparse

    kept, codes, missing, totals_blocks = selection
    donor_labels = tuple(expected)
    try:
        key = manifest['qc']['options']['matrix']
        row['matrix'] = key
        try:
            matrix, var = expression_matrix(data, key)
        except ValueError:
            raise ValueError('matrix_unavailable') from None
        feature_position = match_feature_space(var, spec['featureColumn'], spec['featureId'], row)
        if manifest['qc']['retained'] != obs['retained'] or missing != obs['missingRetained']:
            raise ValueError('selection_changed')
        if not obs['retained']:
            raise ValueError('empty_cohort')
        if obs['missingRetained']:
            raise ValueError('missing_donors')
        read_feature = _csr_feature_reader(matrix, feature_position)
        if read_feature is None:
            read_feature = _csc_feature_reader(matrix, feature_position, kept, obs['retained'])
        sums, counts = {}, {}
        for start, library_totals in totals_blocks:
            end = start + len(library_totals)
            mask = kept[start:end]
            if not mask.any():
                continue
            if read_feature is None:
                values = matrix[start:end, feature_position:feature_position + 1]
                values = values.toarray() if sparse.issparse(values) else np.asarray(values)
                values = values.reshape(-1)[mask]
            else:
                values = read_feature(start, mask)
            values = values.astype(np.float64)
            totals = library_totals[mask]
            if not np.isfinite(totals).all() or (totals <= 0).any():
                raise ValueError('invalid_library')
            if not np.isfinite(values).all() or (values < 0).any() or not np.equal(values, np.floor(values)).all() or (values > totals + 1e-6).any():
                raise ValueError('invalid_expression')
            normalized = np.log1p(values / totals * 10000)
            current = codes[start:end][mask]
            for code in np.unique(current):
                selected = current == code
                # The final census check rejects uncaptured donors after all expression checks.
                label = donor_labels[int(code) - 1] if code else None
                sums[label] = sums.get(label, 0.) + float(normalized[selected].sum())
                counts[label] = counts.get(label, 0) + int(selected.sum())
            progress(end / max(data.n_obs, 1))
        if counts != expected:
            raise ValueError('selection_changed')
        row['donors'] = [dict(label=label, cells=counts[label], mean=sums[label] / counts[label])
                         for label in sorted(counts)]
    except OutcomeSelectionError:
        raise
    except (OSError, KeyError, ValueError, TypeError) as error:
        _set_outcome_issue(row, error)
