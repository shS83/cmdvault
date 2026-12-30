import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_cmdvault import vault
from src.models import SyncState
from src.security.secrets import CommandSecretScanner
from src.sync.store import LocalStore

OLD = 'cmake --build build -j'
NEW = OLD + '"$(nproc)"'


class EditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, XDG_DATA_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(tmp.name) / "history"
        self.path.write_bytes((OLD + '\r\n#123\nkeep\n#456\n' + OLD).encode())
        self.fav = vault.favorites_path()

    def test_exact_timestamp_and_literal(self):
        self.assertEqual(vault.edit_entry(self.path, OLD, NEW), 2)
        self.assertEqual(self.path.read_bytes(), (NEW + '\r\n#123\nkeep\n#456\n' + NEW).encode())

    def test_favorite_and_tag(self):
        vault.toggle_priority_favorite(OLD)
        vault.toggle_priority_favorite('pwd')
        db = vault.FavoritesBridge(self.fav).database_path
        with LocalStore(db) as store:
            uid = next(r.uuid for r in store.records('command') if r.data['command'] == OLD)
            link = store.link_tag(uid, store.put_tag("build").uuid)
            store.set_sync_state(uid, SyncState.ELIGIBLE, scanner=CommandSecretScanner())
        vault.edit_entry(self.path, OLD, NEW)
        self.assertEqual(vault.read_favorites(self.fav), [NEW, 'pwd'])
        self.assertEqual(vault.read_priorities(), ['pwd', NEW])
        with LocalStore(db) as store:
            self.assertEqual(store.get(uid).data['command'], NEW)
            self.assertEqual(store.get(link.uuid).data['command_uuid'], uid)
            self.assertEqual(store.get(uid).sync_state, SyncState.LOCAL_ONLY)
            self.assertEqual(store.connection.execute(
                "SELECT operation FROM cv_outbox WHERE record_uuid=?", (uid,)).fetchone()[0], 'delete')

    def test_reject_invalid_or_duplicate(self):
        before = self.path.read_bytes()
        for bad in ('', ' ', '#123', 'keep', 'a\nb', 'a\0b'):
            with self.assertRaises(ValueError):
                vault.edit_entry(self.path, OLD, bad)
        self.assertEqual(before, self.path.read_bytes())

    def test_only_favorite(self):
        vault.update_favorite(self.fav, 'ls')
        self.assertEqual(vault.edit_entry(self.path, 'ls', 'ls -la'), 0)
        self.assertEqual(vault.read_favorites(self.fav), ['ls -la'])

    def test_picker_does_not_run_on_save_or_cancel(self):
        for result in (None, NEW):
            entries = vault.entries_from(self.path.read_text(), [])
            responses = [subprocess.CompletedProcess([], 0, 'cmake\nctrl-e\n0\trow\n'),
                         subprocess.CompletedProcess([], 130, '')]
            with patch.object(vault, 'prompt_edit', return_value=result), \
                 patch.object(vault.shutil, 'which', return_value='fzf'), \
                 patch.object(vault.sys.stdin, 'isatty', return_value=False), \
                 patch.object(vault.subprocess, 'run', side_effect=responses) as run:
                self.assertIsNone(vault.pick(entries, 'cmake', False, history_path=self.path))
                self.assertIn('--query=cmake', run.call_args.args[0])
                self.assertIn(result or OLD, [e.command for e in entries])
