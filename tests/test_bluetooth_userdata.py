"""Both firmware formats, real plaintext extent reads, and encrypted-path refusal."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'resources/bluetooth'))
import bt_android as a
import bt_diagnostics as d
import bt_fscrypt as f


TEXT = '''[Adapter]
Address = F0:96:02:D0:A1:AB
[54:03:84:FD:38:DF]
Name = Synthetic test remote
DevType = 1
LinkKey = 0102030405060708090a0b0c0d0e0f10
LinkKeyType = 8
PinLength = 0
Service = 1124
'''


def directory(inode, children):
    return {'inode': inode, 'mode': stat.S_IFDIR | 0o700, 'flags': 0,
            'entries': [[child, 1, name.encode().hex()] for name, child in children]}


def rows(folder='bluedroid', filename='bt_config.conf'):
    return {2: directory(2, [('misc', 10)]),
            10: directory(10, [(folder, 11)]),
            11: directory(11, [(filename, 12)]),
            12: {'inode': 12, 'mode': stat.S_IFREG | 0o600, 'flags': 0,
                 'size': len(TEXT.encode()), 'extents': [[0, 2, 1, 0]], 'blocks': [[0, 2, 1]]}}


class PlainDataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.raw = self.root/'userdata'
        contents = bytearray(4*4096)
        contents[1080:1082] = b'\x53\xef'
        contents[8192:8192+len(TEXT)] = TEXT.encode()
        self.raw.write_bytes(contents)
        self.job = self.root/'job'
        self.job.mkdir(mode=0o700)
        self.reader = a.Reader(self.job, {})
        self.log = io.StringIO()
        self.enterContext(contextlib.redirect_stderr(self.log))
        self.enterContext(patch.object(self.reader, 'region',
                                      side_effect=lambda name: contextlib.nullcontext(self.raw)))

    def read(self, entries):
        with patch.object(self.reader, 'index', return_value=entries), \
             patch.object(self.reader, 'mounted', side_effect=AssertionError('Must not mount data')), \
             patch.object(a, 'factory_keymaster', side_effect=AssertionError('Must not use TEE')):
            return self.reader.plain_pairings()

    def test_ext4_probe_uses_raw_data_and_does_not_require_metadata_keys(self):
        self.assertTrue(self.reader.plain_data())
        entries = [json.loads(line[len(d.PREFIX):]) for line in self.log.getvalue().splitlines()]
        detected = next(row for row in entries if row['event'] == 'format')
        self.assertEqual(detected['read_mode'], 'plain-ext4')
        self.assertNotIn(TEXT, self.log.getvalue())

    def test_no_ext4_header_selects_existing_encrypted_reader(self):
        self.raw.write_bytes(bytes(4096))
        self.assertFalse(self.reader.plain_data())
        self.assertIn('metadata-encrypted', self.log.getvalue())

    def test_short_header_is_an_error_instead_of_an_encryption_guess(self):
        self.raw.write_bytes(bytes(1080))
        with self.assertRaisesRegex(ValueError, '读取不完整') as caught:
            self.reader.plain_data()
        self.assertEqual(d.details(caught.exception)['stage'], 'data.detect')

    def test_plain_extents_convert_pairing_in_both_supported_locations(self):
        original = self.raw.read_bytes()
        for folder in ('bluedroid', 'bluetooth'):
            with self.subTest(folder=folder):
                result = self.read(rows(folder))
                self.assertEqual(result['source'], '/data/misc/'+folder+'/bt_config.conf')
                self.assertEqual(result['records'][0]['name'], 'Synthetic test remote')
                self.assertEqual(result['saved_peer_count'], 1)
                self.assertEqual(result['skipped'], [])
        self.assertEqual(self.raw.read_bytes(), original)

    def test_file_encryption_on_any_path_component_is_explicitly_rejected(self):
        for inode in (2, 10, 11, 12):
            with self.subTest(inode=inode):
                entries = rows()
                entries[inode]['flags'] |= 0x800
                with patch.object(f, 'cipher', side_effect=AssertionError('No guessed key')), \
                     self.assertRaisesRegex(ValueError, '文件级加密') as caught:
                    self.read(entries)
                self.assertEqual(d.details(caught.exception)['stage'], 'bluetooth.read')

    def test_missing_current_config_never_uses_backup_pairing(self):
        with self.assertRaisesRegex(ValueError, '当前蓝牙配对配置不存在'):
            self.read(rows(filename='bt_config.conf.bak'))

    def test_non_encrypted_firmware_properties_do_not_require_vendor_ta(self):
        mounted = self.root/'system-volume'
        (mounted/'system').mkdir(parents=True)
        for model in ('A4111', 'A4112'):
            with self.subTest(model=model):
                (mounted/'system/build.prop').write_text(
                    'ro.product.system.model='+model+'\nro.build.version.release=11\n')
                with patch.object(a, 'run', return_value=b'active_slot=_a\n'), \
                     patch.object(a, 'size', return_value=16*4096), \
                     patch.object(a, 'metadata_geometry', return_value=(4096, 2, 0)), \
                     patch.object(a, 'vendor_extents', return_value=[(8, 0)]) as extents, \
                     patch.object(a, 'validate_vendor_filesystem'), \
                     patch.object(self.reader, 'mapping', return_value=contextlib.nullcontext(self.raw)), \
                     patch.object(self.reader, 'mounted', return_value=contextlib.nullcontext(mounted)), \
                     patch.object(a.shutil, 'copyfile', side_effect=AssertionError('No Keymaster TA needed')):
                    props = self.reader.android_files(keymaster=False)
                self.assertEqual(props['ro.product.system.model'], model)
                self.assertEqual([call.kwargs['partition_prefix'] for call in extents.call_args_list], ['system'])
                self.assertFalse((self.job/'keymaster.ta').exists())


class FirmwareSelectionTests(unittest.TestCase):
    def test_all_models_and_ce_branches_select_by_data_not_platform(self):
        with tempfile.TemporaryDirectory() as temporary, contextlib.redirect_stderr(io.StringIO()):
            root = Path(temporary)
            source = root/'secure-source'
            source.write_bytes(b'unchanged-synthetic-secure-store')
            for branch in ('Amlogic-ng', 'Amlogic-no'):
                for model in ('A4111', 'A4112'):
                    for plain in (False, True):
                        with self.subTest(branch=branch, model=model, plain=plain):
                            reader = MagicMock()
                            reader.plain_data.return_value = plain
                            reader.android_files.return_value = {'ro.product.system.model': model}
                            reader.plain_pairings.return_value = {}
                            reader.pairings.return_value = {}
                            reader.key_copies.return_value = {'metadata': hashlib.sha256(source.read_bytes()).hexdigest()}
                            reader.region.side_effect = lambda name: contextlib.nullcontext(source)
                            with patch.object(a, 'preflight', return_value={'branch': branch}), \
                                 patch.object(a, 'Reader', return_value=reader), \
                                 patch.object(a, 'run') as command, \
                                 patch.object(a, 'factory_keymaster', return_value=contextlib.nullcontext()) as tee:
                                result = a.acquire(root)
                            self.assertEqual(result['model'], model)
                            self.assertEqual(result['branch'], branch)
                            self.assertTrue(result['android_unchanged'])
                            self.assertEqual(result['data_format'], 'plain-ext4' if plain else 'metadata-encrypted')
                            reader.android_files.assert_called_once_with(keymaster=not plain)
                            if plain:
                                reader.plain_pairings.assert_called_once_with()
                                reader.key_copies.assert_not_called()
                                reader.pairings.assert_not_called()
                                reader.region.assert_not_called()
                                tee.assert_not_called()
                                command.assert_not_called()
                            else:
                                reader.pairings.assert_called_once_with(reader.android_files.return_value)
                                reader.plain_pairings.assert_not_called()
                                reader.key_copies.assert_called_once_with()
                                reader.region.assert_called_once_with('metadata')
                                tee.assert_called_once_with(root)
                                command.assert_called_once_with(['modprobe', 'dm-crypt'])

    def test_plaintext_failure_does_not_fall_back_to_tee_or_missing_metadata(self):
        reader = MagicMock()
        reader.plain_data.return_value = True
        reader.plain_pairings.side_effect = ValueError('文件级加密')
        with patch.object(a, 'preflight', return_value={'branch': 'Amlogic-no'}), \
             patch.object(a, 'Reader', return_value=reader), \
             patch.object(a, 'factory_keymaster') as tee, patch.object(a, 'run') as command:
            with self.assertRaisesRegex(ValueError, '文件级加密'):
                a.acquire(Path('/run/synthetic-job'))
        reader.key_copies.assert_not_called()
        tee.assert_not_called()
        command.assert_not_called()

    def test_encrypted_firmware_still_checks_partition_hashes_on_failure(self):
        reader = MagicMock()
        reader.plain_data.return_value = False
        reader.key_copies.return_value = {'metadata': 'before'}
        reader.region.return_value = contextlib.nullcontext(Path('/dev/loop9'))
        reader.pairings.side_effect = ValueError('synthetic read failed')
        with contextlib.redirect_stderr(io.StringIO()), \
             patch.object(a, 'preflight', return_value={'branch': 'Amlogic-ng'}), \
             patch.object(a, 'Reader', return_value=reader), \
             patch.object(a, 'factory_keymaster', return_value=contextlib.nullcontext()), \
             patch.object(a, 'run'), patch.object(a, 'digest', return_value='after') as digest:
            with self.assertRaisesRegex(ValueError, '分区发生变化'):
                a.acquire(Path('/run/synthetic-job'))
        digest.assert_called_once_with(Path('/dev/loop9'))


class UserspaceIndexTests(unittest.TestCase):
    def run_index(self, *, block_size=4096, block_count=4, entries=None, returncode=0):
        entries = [directory(2, [])] if entries is None else entries
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            reader = a.Reader(job, {})
            def native(args, **kwargs):
                kwargs['stdout'].write((json.dumps({'super': {'block_size': block_size,
                    'block_count': block_count, 'features': [0, 0x20000, 0]}})+'\n').encode())
                for entry in entries:
                    kwargs['stdout'].write((json.dumps(entry)+'\n').encode())
                return types.SimpleNamespace(returncode=returncode)
            with patch.object(a, 'size', return_value=4*4096), \
                 patch.object(subprocess, 'run', side_effect=native), \
                 patch.object(reader, 'mounted', side_effect=AssertionError('No kernel data mount')):
                return reader.index(Path('/dev/loop9'))

    def test_casefold_index_is_read_and_logged_without_kernel_mount(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            self.assertIn(2, self.run_index())
        entries = [json.loads(line[len(d.PREFIX):]) for line in output.getvalue().splitlines()]
        filesystem = next(entry for entry in entries if entry['event'] == 'filesystem')
        self.assertTrue(filesystem['casefold'])
        self.assertEqual(filesystem['reader'], 'userspace-ext4')

    def test_tool_failure_bounds_duplicates_and_missing_root_are_rejected(self):
        cases = [({'returncode': 3}, '退出码 3'), ({'block_size': 1024}, '块大小'),
                 ({'block_count': 5}, '分区边界'), ({'block_count': 0}, '分区边界'),
                 ({'entries': [directory(2, []), directory(2, [])]}, '重复 inode'),
                 ({'entries': []}, '根目录')]
        with contextlib.redirect_stderr(io.StringIO()):
            for kwargs, reason in cases:
                with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, reason):
                    self.run_index(**kwargs)
