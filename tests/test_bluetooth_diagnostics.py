"""Readable phases and original errors without key bytes or command payloads."""
import contextlib
import errno
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'resources/bluetooth'))
import bt_android as android
import bt_diagnostics as d
import bt_support as support
import bt_worker as worker


SECRET = '1234567890abcdef'*2


class DiagnosticTests(unittest.TestCase):
    def test_nested_stage_retains_the_missing_metadata_path_and_errno(self):
        stream = io.StringIO()
        path = '/run/aurora-android-bluetooth/example/mount/vold/metadata_encryption/key'
        with contextlib.redirect_stderr(stream):
            try:
                with d.stage('prepare', '读取配对'), d.stage('android.metadata.key', '读取安卓元数据密钥目录'):
                    raise FileNotFoundError(errno.ENOENT, 'missing', path)
            except FileNotFoundError as error:
                value, message = d.details(error), d.message(error)
        self.assertEqual(value['stage'], 'android.metadata.key')
        self.assertEqual(value['errno'], errno.ENOENT)
        self.assertEqual(value['filename'], path)
        self.assertIn('ENOENT', message)
        self.assertIn('加密布局', message)
        self.assertIn(path, message)
        entries = [json.loads(line[len(d.PREFIX):]) for line in stream.getvalue().splitlines()]
        self.assertEqual(len([row for row in entries if row['event'] == 'error']), 1)
        self.assertEqual(d.CURRENT.get(), ('worker', '蓝牙导入'))

    def test_timeout_never_logs_command_arguments_or_captured_buffers(self):
        stream = io.StringIO()
        error = subprocess.TimeoutExpired(['dmsetup', 'crypt '+SECRET], 1,
                                          output=SECRET.encode(), stderr=SECRET.encode())
        with contextlib.redirect_stderr(stream):
            try:
                with d.stage('data.decrypt', '解密 data'):
                    raise error
            except subprocess.TimeoutExpired:
                message = d.message(error)
        self.assertNotIn(SECRET, stream.getvalue()+message)
        self.assertNotIn('crypt ', stream.getvalue())
        self.assertIn('TimeoutExpired', stream.getvalue())
        self.assertTrue(all(set(frame) == {'file', 'line', 'function'} for frame in d.details(error)['frames']))

    def test_oserror_message_and_key_like_path_segments_are_not_disclosed(self):
        stream = io.StringIO()
        error = OSError(errno.EIO, 'sensitive-buffer:'+SECRET, '/run/aurora-android-bluetooth/'+SECRET)
        with contextlib.redirect_stderr(stream):
            d.failure(error)
        output = stream.getvalue()+d.message(error)
        self.assertNotIn(SECRET, output)
        self.assertNotIn('sensitive-buffer', output)
        self.assertIn('<redacted>', output)

    def test_failed_command_records_only_tool_and_returncode(self):
        result = types.SimpleNamespace(returncode=7, stdout=SECRET.encode(), stderr=SECRET.encode())
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream), patch.object(support.subprocess, 'run', return_value=result):
            try:
                with d.stage('data.decrypt', '解密 data'):
                    support.run(['dmsetup', 'create', SECRET], data=SECRET.encode())
            except ValueError as error:
                value = d.details(error)
                message = d.message(error)
        self.assertEqual(value['tool'], 'dmsetup')
        self.assertEqual(value['returncode'], 7)
        self.assertNotIn(SECRET, stream.getvalue()+message)

    def test_tee_status_codes_survive_but_unknown_runtime_buffers_do_not(self):
        safe = RuntimeError('TEE open failed: ffff000e, origin 4')
        unsafe = RuntimeError('unexpected response buffer: '+SECRET)
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream):
            d.failure(safe)
            d.failure(unsafe)
        self.assertIn('ffff000e', d.message(safe))
        self.assertIn('origin 4', stream.getvalue())
        self.assertNotIn(SECRET, stream.getvalue()+d.message(unsafe))

    def test_os_command_failure_keeps_original_exception_and_errno(self):
        error = FileNotFoundError(errno.ENOENT, 'missing', '/usr/bin/not-installed')
        with patch.object(support.subprocess, 'run', side_effect=error):
            with self.assertRaises(FileNotFoundError) as caught:
                support.run(['/usr/bin/not-installed', SECRET])
        self.assertIs(caught.exception, error)
        self.assertEqual(d.details(error)['tool'], 'not-installed')

    def test_real_missing_metadata_copy_is_identified_and_detached(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job, mount, raw = root/'job', root/'mounted-metadata', root/'source'
            job.mkdir(mode=0o700)
            mount.mkdir()
            raw.write_bytes(b'fake-readonly-partition')
            reader = android.Reader(job, {})
            def command(args, **kwargs):
                return b'/dev/loop9\n' if '--find' in args else b''
            with patch.object(reader, 'region', return_value=contextlib.nullcontext(raw)), \
                 patch.object(reader, 'mounted', return_value=contextlib.nullcontext(mount)), \
                 patch.object(android, 'readonly'), patch.object(android, 'run', side_effect=command) as run, \
                 contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(FileNotFoundError) as caught:
                    reader.key_copies()
            self.assertEqual(d.details(caught.exception)['stage'], 'android.metadata.key')
            self.assertEqual(d.details(caught.exception)['filename'], str(mount/'vold/metadata_encryption/key'))
            self.assertFalse((job/'metadata.img').exists())
            self.assertIn(['losetup', '-d', '/dev/loop9'], [call.args[0] for call in run.call_args_list])
            self.assertEqual(raw.read_bytes(), b'fake-readonly-partition')

    def test_main_reports_original_error_in_json_and_safe_frames_in_stderr(self):
        out, err = io.StringIO(), io.StringIO()
        def missing():
            with d.stage('android.metadata.key', '读取安卓元数据密钥目录'):
                raise FileNotFoundError(errno.ENOENT, SECRET, '/run/example/vold/metadata_encryption/key')
        with patch.object(sys, 'argv', ['bt_worker.py', 'prepare']), \
             patch.object(worker, 'locked', return_value=contextlib.nullcontext()), \
             patch.object(worker, 'prepare', side_effect=missing), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = worker.main()
        self.assertEqual(status, 1)
        value = json.loads(out.getvalue())
        self.assertEqual(value['diagnostic']['exception'], 'FileNotFoundError')
        self.assertEqual(value['diagnostic']['stage'], 'android.metadata.key')
        self.assertIn('ENOENT', value['error'])
        self.assertNotIn(SECRET, out.getvalue()+err.getvalue())

    def test_prepare_preserves_primary_failure_when_cleanup_also_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)/'jobs'
            original = FileNotFoundError(errno.ENOENT, 'missing', '/metadata/vold/metadata_encryption/key')
            with patch.object(worker, 'BASE', base), patch.object(worker, 'run'), \
                 patch.object(android, 'acquire', side_effect=original), \
                 patch.object(worker, 'discard', side_effect=OSError(errno.ENOSPC, 'cleanup failed')), \
                 contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(FileNotFoundError) as caught:
                    worker.prepare()
            self.assertIs(caught.exception, original)
            self.assertEqual(original._bt_cleanup_error['errno'], errno.ENOSPC)
            self.assertIn('清理也未完成', d.message(original))
            self.assertTrue(next(base.iterdir()).joinpath('runtime/bt_diagnostics.py').is_file())

    def test_address_mismatch_names_both_addresses_without_relaxing_validation(self):
        output = b'Controller D4:9C:DD:DD:D2:63 CoreELEC [default]\n'
        with patch.object(worker, 'run', return_value=output), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(ValueError) as caught:
                worker.adapter_present('22:22:DF:F7:10:9E')
        value = d.details(caught.exception)
        self.assertEqual(value['stage'], 'adapter.check')
        self.assertEqual(value['android_address'], '22:22:DF:F7:10:9E')
        self.assertEqual(value['ce_addresses'], ['D4:9C:DD:DD:D2:63'])
        self.assertIn('D4:9C:DD:DD:D2:63', d.message(caught.exception))
