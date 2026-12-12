"""Offline checks of the data shared with model clients."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from causalmed_worker import research


class ResearchBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        manifest = {
            'schemaVersion': 1, 'algorithm': 'causalmed-count-qc-v1',
            'analysisId': '00000000-0000-4000-8000-000000000001',
            'source': {'sha256': 'b' * 64, 'cells': 10, 'genes': 400, 'name': 'private.h5ad'},
            'qc': {
                'status': 'partial', 'retained': 8, 'excluded': 2, 'mitoFeatures': 0,
                'options': {'minGenes': 200, 'maxGenes': 6000, 'minCounts': 0,
                            'maxCounts': None, 'maxMitoPct': 20, 'donorColumn': 'private-column'},
                'donor': {'distinct': 2, 'missing': 1, 'missingRetained': 0,
                          'groups': [{'label': 'private-donor'}]},
            },
        }
        raw = json.dumps(manifest).encode()
        archive = root / 'qc.zip'
        with zipfile.ZipFile(archive, 'w') as out:
            out.writestr('manifest.json', raw)
            out.writestr('cells.csv', 'private-cell')
        summary = research.qc_archive_snapshot(archive, 'synthetic')
        self.assertEqual(summary['savedQc']['archiveManifestSha256'], hashlib.sha256(raw).hexdigest())
        self.assertNotIn('private', json.dumps(summary))
        path = root / 'summary.json'
        summary['sourcePath'] = 'private-path'
        summary['metrics']['groups'] = ['private-donor']
        summary['savedQc']['extra'] = 'private-field'
        path.write_text(json.dumps(summary), encoding='utf-8')
        self.summary = research.load_snapshot(path)
        self.assertNotIn('private', json.dumps(self.summary))

    def test_mcp_exposes_only_the_configured_summary(self):
        messages = [
            ('tools/list', {}),
            ('tools/call', {'name': 'get_qc_summary', 'arguments': {'path': 'private.h5ad'}}),
            ('tools/call', {'name': 'get_qc_summary', 'arguments': {}}),
        ]
        payload = b''.join((json.dumps({'jsonrpc': '2.0', 'id': i, 'method': method,
                                        'params': params}) + '\n').encode()
                           for i, (method, params) in enumerate(messages))
        with patch('sys.stdin', io.TextIOWrapper(io.BytesIO(payload))), patch('sys.stdout', io.StringIO()) as out:
            research.serve_mcp(self.summary, 'ja')
        listing, rejected, accepted = map(json.loads, out.getvalue().splitlines())
        tools = listing['result']['tools']
        self.assertEqual([tool['name'] for tool in tools], ['get_qc_summary'])
        self.assertTrue(tools[0]['annotations']['readOnlyHint'])
        self.assertEqual(rejected['error']['code'], -32602)
        self.assertEqual(json.loads(accepted['result']['content'][0]['text']), self.summary)

    def test_model_requests_and_notes_keep_aggregate_scope_and_provenance(self):
        responses = {
            'gemini': {'candidates': [{'content': {'parts': [{'text': 'note'}]}}]},
            'openai': {'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'note'}]}]},
            'local': {'choices': [{'message': {'content': 'note'}}]},
        }
        keys = {'GEMINI_API_KEY': 'test-key', 'OPENAI_API_KEY': 'test-key'}
        for provider, response in responses.items():
            with self.subTest(provider=provider), patch.dict('os.environ', keys, clear=True), \
                    patch.object(research, 'build_opener') as opener:
                opener.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
                note = research.research(provider, 'test', 'Check QC', self.summary, 'en',
                                         'http://127.0.0.1:11434/v1', 5)
                request = opener.return_value.open.call_args.args[0]
                self.assertNotIn(b'private', request.data)
                self.assertNotIn(b'test-key', request.data)
                self.assertIn(b'partial', request.data)
                self.assertEqual(note['kind'], 'unvalidated_research_notes')
                self.assertEqual(note['origin'], 'synthetic')
                self.assertEqual(note['savedQc'], self.summary['savedQc'])
                self.assertEqual(note['sourceSha256'], self.summary['sourceSha256'])
                self.assertEqual(note['answer'], 'note')
