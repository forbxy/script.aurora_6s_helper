"""NG/NO loader recognition and recovery without touching a real TEE."""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'resources/bluetooth'))
import bt_tee as t
import bt_tee_restore as r


class LayoutTests(unittest.TestCase):
    @contextlib.contextmanager
    def runtime(self, branch, android=False):
        with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as stack:
            base = Path(temporary)
            paths = {name: base/name for name in ('NATIVE', 'PIDFILE', 'PROC', 'RELEASE', 'NG_LINK',
                                                 'NO_LINK', 'NO_LIBRARY', 'STOCK_TAS')}
            paths['NATIVE'] = base/'tee-supplicant'
            for name, path in paths.items():
                stack.enter_context(patch.object(t, name, path))
            paths['NATIVE'].write_bytes(b'fixture')
            paths['PIDFILE'].write_text('123')
            paths['STOCK_TAS'].mkdir()
            paths['NG_LINK'].symlink_to(paths['STOCK_TAS'])
            paths['NO_LIBRARY'].symlink_to(paths['NO_LINK'])
            paths['RELEASE'].write_text('DISTRO_DEVICE="'+branch+'"\n')
            proc = paths['PROC']/'123'
            proc.mkdir(parents=True)
            argv = [str(paths['NATIVE'])]
            executable = paths['NATIVE']
            if android:
                executable = base/'linker'
                executable.write_bytes(b'fixture')
                vendor = base/'vendor-supplicant'
                vendor.write_bytes(b'fixture')
                argv = ['/system/bin/bootstrap/linker', '/vendor/bin/tee-supplicant']
                def redirected(value, *args):
                    return {'/system/bin/bootstrap/linker': executable,
                            '/vendor/bin/tee-supplicant': vendor}.get(value, Path(value, *args))
                stack.enter_context(patch.object(t, 'Path', side_effect=redirected))
            (proc/'exe').symlink_to(executable)
            (proc/'cmdline').write_bytes(b'\0'.join(value.encode() for value in argv)+b'\0')
            (proc/'environ').write_bytes(b'LD_LIBRARY_PATH=/system/lib:/vendor/lib\0PRIVATE_TOKEN=excluded\0')
            yield paths, proc, argv

    def test_ng_native_layout_preserves_library_environment_only(self):
        with self.runtime('Amlogic-ng') as (paths, proc, argv):
            result = t.configuration()
            self.assertEqual(result['mode'], 'ng')
            self.assertEqual(result['link'], paths['NG_LINK'])
            self.assertEqual(result['original_argv'], argv)
            self.assertEqual(result['original_env'], {'LD_LIBRARY_PATH': '/system/lib:/vendor/lib'})

    def test_no_android_linker_allows_initially_absent_ta_link(self):
        with self.runtime('Amlogic-no', android=True) as (paths, proc, argv):
            result = t.configuration()
            self.assertEqual(result['mode'], 'no')
            self.assertEqual(result['link'], paths['NO_LINK'])
            self.assertFalse(paths['NO_LINK'].exists())
            self.assertEqual(result['original_argv'], argv)

    def test_no_native_layout_allows_stock_ta_link(self):
        with self.runtime('Amlogic-no') as (paths, proc, argv):
            paths['NO_LINK'].symlink_to(paths['STOCK_TAS'])
            self.assertEqual(t.configuration()['mode'], 'no')

    def test_native_short_argv_is_accepted_on_ng_and_no(self):
        for branch in ('Amlogic-ng', 'Amlogic-no'):
            with self.subTest(branch=branch), self.runtime(branch) as (paths, proc, argv):
                (proc/'cmdline').write_bytes(b'tee-supplicant\0')
                result = t.configuration()
                self.assertEqual(result['mode'], branch.removeprefix('Amlogic-'))
                self.assertEqual(result['original_argv'], ['tee-supplicant'])
                self.assertEqual(result['original_executable'], str(paths['NATIVE']))

    def test_native_extra_arguments_remain_rejected(self):
        for branch in ('Amlogic-ng', 'Amlogic-no'):
            with self.subTest(branch=branch), self.runtime(branch) as (paths, proc, argv):
                (proc/'cmdline').write_bytes(b'tee-supplicant\0--unexpected\0')
                with self.assertRaisesRegex(ValueError, '启动'):
                    t.configuration()

    def test_short_argv_never_bypasses_the_executable_check(self):
        for branch in ('Amlogic-ng', 'Amlogic-no'):
            with self.subTest(branch=branch), self.runtime(branch) as (paths, proc, argv):
                (proc/'cmdline').write_bytes(b'tee-supplicant\0')
                (proc/'exe').unlink()
                (proc/'exe').symlink_to('/unrelated/program')
                with self.assertRaisesRegex(ValueError, '启动'):
                    t.configuration()

    def test_no_rejects_unrecognized_android_command(self):
        with self.runtime('Amlogic-no', android=True) as (paths, proc, argv):
            (proc/'cmdline').write_bytes(b'/system/bin/bootstrap/linker\0/vendor/bin/other\0')
            with self.assertRaisesRegex(ValueError, '启动方式'):
                t.configuration()

    def test_no_rejects_external_ta_directory(self):
        with self.runtime('Amlogic-no') as (paths, proc, argv):
            paths['NO_LINK'].symlink_to('/unexpected/private-tas')
            with self.assertRaisesRegex(ValueError, '已被修改'):
                t.configuration()


class RecoveryTests(unittest.TestCase):
    def test_no_removes_only_the_private_link_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            link = Path(temporary)/'optee_armtz'
            link.symlink_to('/private/job/tas')
            r.restore_link(link, None, '/private/job/tas')
            self.assertFalse(link.is_symlink())
            r.restore_link(link, None, '/private/job/tas')

    def test_ng_restores_original_stock_link(self):
        with tempfile.TemporaryDirectory() as temporary:
            link = Path(temporary)/'teetz'
            link.symlink_to('/private/job/tas')
            r.restore_link(link, '/usr/lib/ta/S905X4', '/private/job/tas')
            self.assertEqual(os.readlink(link), '/usr/lib/ta/S905X4')

    def test_recovery_refuses_foreign_link_or_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            link = Path(temporary)/'optee_armtz'
            link.symlink_to('/external/change')
            with self.assertRaises(ValueError):
                r.restore_link(link, None, '/private/job/tas')
            self.assertEqual(os.readlink(link), '/external/change')
            link.unlink()
            link.mkdir()
            with self.assertRaises(ValueError):
                r.restore_link(link, None, '/private/job/tas')
            self.assertTrue(link.is_dir())

    def exercise_watchdog(self, argv, executable):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            job = base/'job'
            job.mkdir(mode=0o700)
            link, pidfile = base/'optee_armtz', base/'native.pid'
            link.symlink_to(job/'tas')
            state = {'ta_link': str(link), 'original_link': None, 'original_pid': 100,
                     'original_executable': executable,
                     'original_argv': argv, 'original_env': {'LD_LIBRARY_PATH': '/system/lib:/vendor/lib'},
                     'store_alias': None}
            (job/'tee-state.json').write_text(json.dumps(state))
            original_stat = Path.stat
            def owned_root(path, *args, **kwargs):
                actual = original_stat(path, *args, **kwargs)
                return types.SimpleNamespace(st_uid=0, st_mode=actual.st_mode) if path == job else actual
            process = MagicMock(pid=200)
            process.poll.return_value = None
            with patch.object(r, 'JOB_BASE', base), patch.object(r, 'TA_LINKS', (link,)), \
                 patch.object(r, 'PIDFILE', pidfile), patch.object(Path, 'stat', owned_root), \
                 patch.object(r, 'matches', side_effect=[False, True]), patch.object(r.time, 'sleep'), \
                 patch.object(r.subprocess, 'Popen', return_value=process) as popen, \
                 patch.dict(os.environ, {'LD_PRELOAD': '/unrelated/preload'}):
                r.restore(job)
                r.restore(job)
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0], argv)
            self.assertEqual(popen.call_args.kwargs['executable'], executable)
            self.assertEqual(popen.call_args.kwargs['env']['LD_LIBRARY_PATH'], '/system/lib:/vendor/lib')
            self.assertNotIn('LD_PRELOAD', popen.call_args.kwargs['env'])
            self.assertEqual(pidfile.read_text().strip(), '200')
            self.assertTrue((job/'tee-restored').is_file())
            self.assertFalse(link.is_symlink())

    def test_no_watchdog_restores_linker_environment_pid_and_marks_completion(self):
        self.exercise_watchdog(['/system/bin/bootstrap/linker', '/vendor/bin/tee-supplicant'],
                               '/android/system/system/bin/bootstrap/linker')

    def test_native_short_name_restoration_uses_the_verified_absolute_executable(self):
        self.exercise_watchdog(['tee-supplicant'], '/usr/sbin/tee-supplicant')
