"""Read-only single-feature observations; no predictions or cell-level IPC."""
import hashlib
import json
from pathlib import Path

if 'open_research_h5ad' not in globals():
    from causalmed_worker.backed import open_research_h5ad, iter_frame_index, iter_annotation_column


if 'outcome_selection' not in globals():
    from causalmed_worker.selection import OutcomeSelectionError, file_digest, selection_manifest, outcome_selection


if 'expression_matrix' not in globals():
    from causalmed_worker.qc import expression_matrix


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
        sums, counts = {}, {}
        for start, library_totals in totals_blocks:
            end = start + len(library_totals)
            mask = kept[start:end]
            if not mask.any():
                continue
            values = matrix[start:end, feature_position:feature_position + 1]
            values = values.toarray() if sparse.issparse(values) else np.asarray(values)
            values = values.reshape(-1)[mask].astype(np.float64)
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
