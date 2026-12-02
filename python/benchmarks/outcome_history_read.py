"""Compare complete single-feature donor observations in fresh macOS or Linux workers."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

from qc_history_compare import ROOT, embedded_worker, measure, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('history', type=Path)
    parser.add_argument('feature')
    parser.add_argument('--feature-column', default='_index')
    parser.add_argument('--baseline-root', required=True, type=Path, help='previous CausalMed source tree')
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    manifest = json.loads((args.history / 'manifest.json').read_bytes())
    qc = manifest['qc']
    donor = qc['donor']
    selection = receipt(args.history)
    observation = dict(qcId=selection['id'], manifestSha256=selection['manifestSha256'],
                       retained=qc['retained'], missingRetained=donor['missingRetained'], donors=donor['groups'])
    context = dict(spec=dict(featureId=args.feature, featureColumn=args.feature_column),
                   inputs=[dict(sourceSha256=manifest['source']['sha256'], cohort=dict(observation=observation))])
    context_sha = hashlib.sha256(json.dumps(context, separators=(',', ':')).encode()).hexdigest()
    job = dict(operation='inspect_outcome', context=context, contextSha256=context_sha,
               inputs=[dict(path=str(args.source.resolve()), selectionDir=str(args.history.resolve()),
                            selection=selection)])
    workers = {name: embedded_worker(root=root) for name, root in
               [('baseline', args.baseline_root), ('current', ROOT)]}
    runs = {name: [] for name in workers}
    reference = None
    for i in range(args.repeats):
        for name in (reversed(workers) if i % 2 else workers):
            result, sample = measure(workers[name], job, include_cpu=True)
            if result['inputs'][0]['issues'] or (reference is not None and result != reference):
                raise ValueError(f"Incomplete or differing outcome from {name}: {result}")
            reference = result
            runs[name].append(sample)
    print(json.dumps(dict(runs=runs, medians={
        name: dict(seconds=median(s[0] for s in samples), peakRssMiB=median(s[1] for s in samples),
                   cpuSeconds=median(s[2] for s in samples))
        for name, samples in runs.items()}, result=reference), indent=2))


if __name__ == '__main__':
    main()
