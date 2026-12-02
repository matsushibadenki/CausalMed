"""Measure QC history comparison or ZIP table export in fresh macOS or Linux workers."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile


ROOT = Path(__file__).resolve().parents[2]


def embedded_worker(baseline_selection=None, *, root=ROOT):
    # Follow the Rust launcher's source order so both processes run the same entry point.
    rust = (root / 'src-tauri/src/h5ad.rs').read_text()
    body = rust.split('pub fn worker_script()', 1)[1].split('\n}', 1)[0]
    files = re.findall(r'include_str!\("([^"]+)"\)', body)
    if not files or not any(Path(name).name == 'selection.py' for name in files):
        raise ValueError('Could not locate the embedded QC worker sources')
    parts = []
    for name in files:
        path = root / 'src-tauri/src' / name
        if path.name == 'selection.py' and baseline_selection:
            path = baseline_selection
        parts.append(path.read_bytes())
    return b'\n'.join(parts)


def measure(script, job, *, include_cpu=False):
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output:
        source.write(script)
        source.seek(0)
        args = [sys.executable, '-I', '-B', '-u', '-', '', '{}', '', json.dumps(job)]
        start = time.perf_counter()
        with subprocess.Popen(args, stdin=source, stdout=output) as child:
            _, status, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
        seconds = time.perf_counter() - start
        output.seek(0)
        event = {}
        for line in output:
            event = json.loads(line)
        expected = 'export_result' if job['operation'] == 'export_qc' else 'result'
        if child.returncode or event.get('type') != expected:
            raise RuntimeError(event)
    rss_mib = usage.ru_maxrss / (1024**2 if sys.platform == 'darwin' else 1024)
    sample = (seconds, rss_mib)
    if include_cpu:
        sample += (usage.ru_utime + usage.ru_stime,)
    return event['report'], sample


def receipt(folder):
    record = json.loads((folder / 'report.json').read_bytes())
    return record.get('report', record)['selection']


def verified_contents(report, path):
    with zipfile.ZipFile(path) as archive:
        if archive.namelist() != ['manifest.json', 'cells.tsv']:
            raise ValueError('Unexpected QC ZIP members')
        result = {key: report[key] for key in ('kind', 'selectionId', 'sourceSha256', 'retained', 'excluded')}
        for name in archive.namelist():
            with archive.open(name) as member:
                result[name] = hashlib.file_digest(member, 'sha256').hexdigest()
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('left', type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('right', type=Path, nargs='?')
    mode.add_argument('--export-table', action='store_true', help='export the left history to a QC ZIP')
    parser.add_argument('--baseline-selection', type=Path, help='previous local selection.py to measure')
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    workers = {}
    if args.baseline_selection:
        workers['baseline'] = embedded_worker(args.baseline_selection)
    workers['current'] = embedded_worker()
    samples = {key: [] for key in workers}
    reference = None
    archive_bytes = {}
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / 'export.zip'
        if args.export_table:
            job = dict(operation='export_qc', selectionDir=str(args.left.resolve()),
                       selection=receipt(args.left), output=str(output))
        else:
            job = dict(operation='compare', leftDir=str(args.left.resolve()), left=receipt(args.left),
                       rightDir=str(args.right.resolve()), right=receipt(args.right))
        for index in range(args.repeats):
            for key in (reversed(workers) if index % 2 else workers):
                if args.export_table:
                    output.write_bytes(b'')  # The native supervisor supplies an empty staging file.
                report, sample = measure(workers[key], job)
                if args.export_table:
                    archive_bytes[key] = report['bytes']
                    report = verified_contents(report, output)
                elif not report['comparable']:
                    raise ValueError('Select two histories from the same source')
                if reference is not None and report != reference:
                    raise ValueError('QC results differ')
                reference = report
                samples[key].append(sample)
    print(json.dumps({**({'archiveBytes': archive_bytes} if args.export_table else {}),
                      'result': reference, 'runs': samples, 'medians': {
        key: {'seconds': statistics.median(t for t, _ in values),
              'peakRssMiB': statistics.median(rss for _, rss in values)}
        for key, values in samples.items()}}, indent=2))


if __name__ == '__main__':
    main()
