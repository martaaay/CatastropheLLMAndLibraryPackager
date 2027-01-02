import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from core import card, paths, share


class Components(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.file = self.state / 'components.json'
        self.enterContext(patch.object(paths, 'STATE', str(self.state)))

    def test_roundtrip_all_combinations(self):
        from core import components
        for values in itertools.product((False, True), repeat=3):
            selection = dict(zip(('coding', 'terminal', 'desktop'), values))
            with self.subTest(selection=selection):
                components.save(selection)
                self.assertEqual(components.load(), selection)
                self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
                result = subprocess.check_output([
                    sys.executable, '-B', '-c',
                    'import json; from core import components; print(json.dumps(components.load()))',
                ], cwd=self.root, env={'PYTHONPATH': paths.ROOT, 'LOCALLLM_STATE': str(self.state)})
                self.assertEqual(json.loads(result), selection)

    def test_defaults_and_independent_settings(self):
        from core import components
        settings = self.state / 'settings.json'
        settings.write_text('{"coding":false}')
        from core.cli import component_choices
        with patch.object(sys, 'platform', 'darwin'):
            self.assertEqual(component_choices(), {'coding': True, 'terminal': True, 'desktop': True})
        self.assertEqual(components.load(), {'coding': True, 'terminal': True, 'desktop': True})
        self.assertFalse(self.file.exists())
        partial = {'coding': False, 'terminal': True, 'desktop': True}
        self.assertEqual(components.validate({'coding': False}), partial)
        components.save({'coding': False})
        self.assertEqual(settings.read_text(), '{"coding":false}')
        settings.write_text('{}')
        self.assertEqual(components.load(), partial)

    def test_invalid_state_never_enables(self):
        from core import components
        invalid = [None, [], 'true', {'other': True}]
        invalid.extend({'terminal': value} for value in (0, 1, 'false', None, [], {}))
        components.save({'desktop': False})
        before = self.file.read_bytes()
        for data in invalid:
            with self.subTest(data=data):
                with self.assertRaises(components.ComponentError):
                    components.save(data)
                self.assertEqual(self.file.read_bytes(), before)
        malformed = [b'{', b'\xff', b'{"coding":false,"coding":true}']
        for raw in malformed + [json.dumps(data).encode() for data in invalid]:
            with self.subTest(raw=raw):
                self.file.write_bytes(raw)
                with self.assertRaises(components.ComponentError):
                    components.load()
        self.file.unlink()
        self.file.symlink_to('missing')
        with self.assertRaises(components.ComponentError):
            components.load()
        self.file.unlink()
        self.file.mkdir()
        with self.assertRaises(components.ComponentError):
            components.load()

    @unittest.skipIf(os.geteuid() == 0, 'root bypasses file permissions')
    def test_unreadable_file(self):
        from core import components
        self.file.write_text('{}')
        self.file.chmod(0)
        with self.assertRaises(components.ComponentError):
            components.load()

    def test_exports_omit_private_state(self):
        for name in ('components.json', 'terminal-state.json', '.components.json.tmp123',
                     '.terminal-state.json.tmp123', 'keep.txt'):
            (self.state / name).write_text('fixture')
        documents = self.state / 'documents'
        documents.mkdir()
        (documents / 'components.json').write_text('fixture')
        (documents / 'public.txt').write_text('fixture')
        archive = self.root / 'pack.zip'
        with patch.object(paths, 'ROOT', str(self.state)), contextlib.redirect_stdout(io.StringIO()):
            share.make_share(str(archive))
            card.copy_localllm(str(self.root), data=('documents',))
        self.assertEqual(os.listdir(self.root / 'LocalLLM' / 'documents'), ['public.txt'])
        with zipfile.ZipFile(archive) as pack:
            self.assertEqual(set(pack.namelist()), {'LocalLLM/keep.txt', 'LocalLLM/allowed-folders.txt',
                                                    'LocalLLM/START HERE.txt'})
        self.assertEqual(set(os.listdir(self.root / 'LocalLLM')), {'keep.txt', 'documents'})
