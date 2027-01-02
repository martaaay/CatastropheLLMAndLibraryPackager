import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import assistants, paths


class Assistants(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / 'sys').mkdir()
        self.log = io.StringIO()
        for target in (patch.object(paths, 'HOME', str(self.home)),
                       patch.object(assistants, 'env', lambda extra=None: {
                           'HOME': str(self.home), 'PATH': f"{self.home / 'sys'}:/usr/bin:/bin", **(extra or {})}),
                       patch.object(assistants, 'online', return_value=True),
                       contextlib.redirect_stdout(self.log)):
            target.__enter__()
            self.addCleanup(target.__exit__, None, None, None)

    def serve(self, body, rc=0):
        """A stand-in curl that records its arguments and writes the installer."""
        (self.home / 'body').write_text(body)
        curl = self.home / 'sys/curl'
        curl.write_text(f'#!/bin/sh\necho "$@" > "$HOME/args"\nwhile [ "$1" != -o ]; do shift; done\ncp "$HOME/body" "$2"\nexit {rc}\n')
        curl.chmod(0o755)

    def good(self, name):
        return f'#!/bin/sh\nmkdir -p "$HOME/.local/bin"\nprintf "#!/bin/sh\\n" > "$HOME/.local/bin/{name}"\nchmod +x "$HOME/.local/bin/{name}"\n'

    def test_installs_each_from_its_maker_over_https(self):
        for aid, a in assistants.ASSISTANTS.items():
            self.assertIsNone(assistants.find(aid))
            self.serve(self.good(a['bin']))
            self.assertEqual(assistants.install(aid), 0, self.log.getvalue())
            self.assertEqual(assistants.find(aid), str(self.home / '.local/bin' / a['bin']))
            args = (self.home / 'args').read_text()
            self.assertIn('--proto =https --proto-redir =https', args)
            self.assertTrue(args.strip().endswith(a['installer']))

    def test_sign_in_page_is_not_run(self):
        self.serve('<html>touch "$HOME/ran"</html>')
        self.assertEqual(assistants.install('claude'), 1)
        self.assertIn('sign-in page', self.log.getvalue())

    def test_partial_download_is_not_run(self):
        self.serve('#!/bin/sh\ntouch "$HOME/ran"\n', rc=18)
        self.assertEqual(assistants.install('claude'), 1)
        self.assertFalse((self.home / 'ran').exists())

    def test_installer_that_installs_nothing_is_a_failure(self):
        self.serve('#!/bin/sh\nexit 0\n')
        self.assertEqual(assistants.install('grok'), 1)

    def test_offline_downloads_nothing(self):
        self.serve(self.good('claude'))
        with patch.object(assistants, 'online', return_value=False):
            self.assertEqual(assistants.start('claude'), 1)
        self.assertFalse((self.home / 'args').exists())

    def test_starts_in_the_project_folder_without_extra_permissions(self):
        self.serve(self.good('codex'))
        with patch.object(os, 'execve') as execve, patch.object(os, 'chdir') as chdir:
            assistants.start('openai')
        chdir.assert_called_once_with(paths.ROOT)
        self.assertEqual(execve.call_args.args[1], ['codex'])

    def test_unknown_and_docker_are_refused(self):
        self.assertEqual(assistants.cli(['x; rm -rf /']), 2)
        with patch.dict(os.environ, LOCALLLM_COMPOSE='1'):
            self.assertEqual(assistants.cli(['claude']), 1)


if __name__ == '__main__':
    unittest.main()
