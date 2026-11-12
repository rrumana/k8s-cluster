"""Protect the one-writer application's original data during path migration."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('migration', ROOT / 'cluster/apps/media/jellyfin/configure-transcoding.py')
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config, self.cache = self.root / 'config', self.root / 'cache'
        self.config.mkdir()
        self.cache.mkdir()
        self.original = '<EncodingOptions><HardwareAccelerationType>nvenc</HardwareAccelerationType><DownMixAudioBoost>2</DownMixAudioBoost></EncodingOptions>'
        (self.config / 'encoding.xml').write_text(self.original)
        for name in ['cache', 'data/metadata', 'data/data/subtitles', 'data/data/attachments', 'data/data/trickplay']:
            path = self.config / name
            path.mkdir(parents=True, exist_ok=True)
            (path / 'retained').write_text(name)
        self.database = self.config / 'data/data/jellyfin.db'
        self.database.write_bytes(b'unchanged database fixture')

    def tearDown(self):
        self.temp.cleanup()

    def run_migration(self):
        with patch.object(migration.os, 'chown'):
            migration.main(self.config, self.cache)

    def test_preserves_original_trees_database_and_unrelated_settings(self):
        self.run_migration()
        self.assertEqual(self.database.read_bytes(), b'unchanged database fixture')
        self.assertFalse(list(self.cache.rglob('jellyfin.db')))
        self.assertEqual((self.cache / 'shared/metadata/retained').read_text(), 'data/metadata')
        self.assertEqual((self.config / 'data/metadata/retained').read_text(), 'data/metadata')
        self.assertEqual((self.config / 'encoding.xml.pre-eva').read_text(), self.original)
        tree = ET.parse(self.config / 'encoding.xml')
        self.assertEqual(tree.findtext('HardwareAccelerationType'), 'vaapi')
        self.assertEqual(tree.findtext('DownMixAudioBoost'), '2')
        (self.cache / 'shared/metadata/retained').write_text('new live cache data')
        self.run_migration()
        self.assertEqual((self.cache / 'shared/metadata/retained').read_text(), 'new live cache data')
        self.assertEqual((self.config / 'encoding.xml.pre-eva').read_text(), self.original)

    def test_failed_copy_keeps_original_configuration_and_is_retryable(self):
        with patch.object(migration.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, ['cp'])):
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_migration()
        self.assertFalse((self.cache / 'shared/.jellyfin-state-imported').exists())
        self.assertEqual((self.config / 'encoding.xml').read_text(), self.original)
        self.assertEqual(self.database.read_bytes(), b'unchanged database fixture')
        self.run_migration()
        self.assertTrue((self.cache / 'shared/.jellyfin-state-imported').exists())


if __name__ == '__main__':
    unittest.main()
