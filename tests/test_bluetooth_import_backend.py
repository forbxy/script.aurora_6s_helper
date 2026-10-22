"""Backend range checks and user menu cleanup, without using real hardware."""
import contextlib
import importlib.util
from pathlib import Path
import struct
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'resources/bluetooth'))
import bt_android as a
import bt_worker as w


class RangeTests(unittest.TestCase):
    def test_bounded_readonly_loop_works_without_named_kernel_partitions(self):
        row = {'offset': 123456*512, 'size': 32*1024**2}
        reader = a.Reader(Path('/run/unit-job'), {'parts': {'userdata': row}})
        status = struct.pack('=5Q', 0, 0, 123, row['offset'], row['size'])+bytes(192)
        calls = []
        def command(args, **kwargs):
            calls.append(list(map(str, args)))
            return b'/dev/loop9\n' if '--find' in args else b''
        disk = MagicMock()
        disk.stat.return_value.st_rdev = 123
        with patch.object(a, 'DISK', disk), patch.object(a, 'run', side_effect=command), \
             patch.object(Path, 'open', return_value=MagicMock()), \
             patch.object(a.fcntl, 'ioctl', return_value=status), \
             patch.object(a, 'size', return_value=row['size']), patch.object(a, 'readonly') as readonly:
            with reader.region('userdata') as mapped:
                self.assertEqual(mapped, Path('/dev/loop9'))
                readonly.assert_called_once_with(mapped)
        self.assertIn('--read-only', calls[0])
        self.assertEqual(calls[0][calls[0].index('--offset')+1], str(row['offset']))
        self.assertEqual(calls[-1], ['losetup', '--detach', '/dev/loop9'])

    def test_wrong_loop_backing_range_is_rejected_and_detached(self):
        reader = a.Reader(Path('/run/unit-job'), {'parts': {'metadata': {'offset': 4096, 'size': 8192}}})
        status = struct.pack('=5Q', 0, 0, 123, 0, 8192)+bytes(192)
        disk = MagicMock()
        disk.stat.return_value.st_rdev = 123
        with patch.object(a, 'DISK', disk), patch.object(a, 'run', return_value=b'/dev/loop9') as run, \
             patch.object(Path, 'open', return_value=MagicMock()), \
             patch.object(a.fcntl, 'ioctl', return_value=status), \
             patch.object(a, 'size', return_value=8192), patch.object(a, 'readonly'):
            with self.assertRaisesRegex(ValueError, '边界'):
                with reader.region('metadata'):
                    self.fail('Invalid range must not be consumed')
            self.assertEqual(run.call_args.args[0], ['losetup', '--detach', Path('/dev/loop9')])

    def test_stock_ce_does_not_require_a_reconnect_helper(self):
        result = types.SimpleNamespace(returncode=1, stdout='LoadState=not-found\nActiveState=inactive\n')
        with patch.object(w.subprocess, 'run', return_value=result):
            self.assertFalse(w.service_active('gremote-reconnect.service'))


class UITests(unittest.TestCase):
    def load(self):
        path = Path(__file__).resolve().parents[1]/'resources/lib/bluetooth_import_ui.py'
        spec = importlib.util.spec_from_file_location('bt_import_test_ui', path)
        ui = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'xbmcgui': types.SimpleNamespace(), 'xbmc': MagicMock()}):
            spec.loader.exec_module(ui)
        return ui

    def test_worker_diagnostics_reach_kodi_and_utf8_mode_is_explicit(self):
        ui = self.load()
        entry = {'event': 'error', 'stage': 'android.metadata.key', 'exception': 'FileNotFoundError', 'errno': 2}
        result = types.SimpleNamespace(returncode=1, stdout='{"error":"metadata missing"}',
            stderr=ui.LOG_PREFIX+__import__('json').dumps(entry)+'\nprivate-unstructured-output\n')
        with patch.object(ui.subprocess, 'run', return_value=result) as run:
            with self.assertRaisesRegex(ValueError, 'metadata missing'):
                ui.call('prepare')
        self.assertEqual(run.call_args.kwargs['env']['PYTHONUTF8'], '1')
        message = ui.xbmc.log.call_args.args[0]
        self.assertIn('android.metadata.key', message)
        self.assertNotIn('private-unstructured-output', message)

    def test_invalid_worker_response_reports_the_exit_code(self):
        ui = self.load()
        result = types.SimpleNamespace(returncode=-9, stdout='', stderr='private-unstructured-output')
        with patch.object(ui.subprocess, 'run', return_value=result):
            with self.assertRaisesRegex(ValueError, '退出码 -9'):
                ui.call('prepare')
        self.assertNotIn('private-unstructured-output', str(ui.xbmc.log.call_args_list))

    def test_cancel_discards_ram_bonds_without_apply(self):
        ui = self.load()
        dialog, progress = MagicMock(), MagicMock()
        dialog.multiselect.return_value = None
        plan = {'job': '/run/example', 'devices': [{'name': 'Any Remote', 'peer': '11:22:33:44:55:66',
                'technology': 'LE', 'action': 'replace'}], 'skipped': []}
        with patch.object(ui.xbmcgui, 'Dialog', return_value=dialog, create=True), \
             patch.object(ui.xbmcgui, 'DialogProgressBG', return_value=progress, create=True), \
             patch.object(ui, 'call', side_effect=[plan, {}]) as call:
            ui.main()
        self.assertEqual([item.args[0] for item in call.call_args_list], ['prepare', 'discard'])

    def test_accepting_selection_overwrites_without_a_conflict_prompt(self):
        ui = self.load()
        dialog, progress = MagicMock(), MagicMock()
        dialog.multiselect.return_value = [0]
        plan = {'job': '/run/example', 'devices': [{'name': 'Any Remote', 'peer': '11:22:33:44:55:66',
                'technology': 'LE', 'action': 'replace'}], 'skipped': []}
        with patch.object(ui.xbmcgui, 'Dialog', return_value=dialog, create=True), \
             patch.object(ui.xbmcgui, 'DialogProgressBG', return_value=progress, create=True), \
             patch.object(ui, 'call', side_effect=[plan, {'imported': 1, 'unchanged': 0, 'backup': '/safe/backup'}]) as call:
            ui.main()
        self.assertEqual([item.args[0] for item in call.call_args_list], ['prepare', 'apply'])
        dialog.yesno.assert_not_called()
        self.assertIn('--confirm', call.call_args.args)

    def test_broadcom_mismatch_requires_explicit_address_confirmation(self):
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                ui = self.load()
                dialog, progress = MagicMock(), MagicMock()
                dialog.multiselect.return_value = [0]
                dialog.yesno.return_value = accepted
                plan = {'job':'/run/example','devices':[{'name':'Remote','peer':'11:22:33:44:55:66',
                    'technology':'LE','action':'add'}], 'skipped':[],
                    'address_change':{'old_address':'70:4A:0E:AC:8C:AF','android_address':'22:22:B4:16:6B:F5'}}
                results = [plan, {'imported':1,'unchanged':0,'address_change':True}] if accepted else [plan,{}]
                with patch.object(ui.xbmcgui,'Dialog',return_value=dialog,create=True), \
                     patch.object(ui.xbmcgui,'DialogProgressBG',return_value=progress,create=True), \
                     patch.object(ui,'call',side_effect=results) as call:
                    ui.main()
                self.assertIn('原 CE 配对会保留',dialog.yesno.call_args.args[1])
                if accepted:
                    self.assertEqual([item.args[0] for item in call.call_args_list],['prepare','apply'])
                    self.assertIn('--align-address',call.call_args.args)
                    self.assertIn('重启后使用安卓',dialog.ok.call_args.args[1])
                else:
                    self.assertEqual([item.args[0] for item in call.call_args_list],['prepare','discard'])

    def test_address_restore_shows_addresses_and_requires_confirmation(self):
        ui = self.load()
        dialog = MagicMock()
        dialog.yesno.return_value=True
        saved={'old_address':'70:4A:0E:AC:8C:AF','android_address':'22:22:B4:16:6B:F5'}
        with patch.object(ui.xbmcgui,'Dialog',return_value=dialog,create=True), \
             patch.object(ui,'call',side_effect=[saved,{}]) as call:
            ui.restore_address()
        self.assertEqual(call.call_args.args,('restore-address','--confirm'))
        self.assertIn('70:4A:0E:AC:8C:AF',dialog.yesno.call_args.args[1])
        self.assertIn('重启系统',dialog.ok.call_args.args[1])

    def test_unavailable_record_is_visible_named_and_not_selected_by_default(self):
        ui = self.load()
        dialog, progress = MagicMock(), MagicMock()
        dialog.multiselect.return_value = [0, 1]
        plan = {'job': '/run/example', 'devices': [{'name': 'Supported', 'peer': '11:22:33:44:55:66',
                'technology': 'LE', 'action': 'replace'}],
                'skipped': [{'name': 'Named unsupported', 'peer': '22:33:44:55:66:77', 'reason': '没有长期密钥'}]}
        with patch.object(ui.xbmcgui, 'Dialog', return_value=dialog, create=True), \
             patch.object(ui.xbmcgui, 'DialogProgressBG', return_value=progress, create=True), \
             patch.object(ui, 'call', side_effect=[plan, {'imported': 1, 'unchanged': 0}]) as call:
            ui.main()
        self.assertEqual(dialog.multiselect.call_args.kwargs['preselect'], [0])
        self.assertIn('Named unsupported', dialog.multiselect.call_args.args[1][1])
        self.assertIn('没有长期密钥', dialog.multiselect.call_args.args[1][1])
        self.assertEqual(call.call_args.args[3], '["11:22:33:44:55:66"]')
        self.assertIn('Named unsupported', dialog.ok.call_args_list[0].args[1])

    def test_selecting_only_unavailable_record_does_not_import(self):
        ui = self.load()
        dialog, progress = MagicMock(), MagicMock()
        dialog.multiselect.return_value = [1]
        plan = {'job': '/run/example', 'devices': [{'name': 'Supported', 'peer': '11:22:33:44:55:66',
                'technology': 'LE', 'action': 'replace'}],
                'skipped': [{'name': 'Cannot import', 'peer': '22:33:44:55:66:77', 'reason': '缺少认证'}]}
        with patch.object(ui.xbmcgui, 'Dialog', return_value=dialog, create=True), \
             patch.object(ui.xbmcgui, 'DialogProgressBG', return_value=progress, create=True), \
             patch.object(ui, 'call', side_effect=[plan, {}]) as call:
            ui.main()
        self.assertEqual([item.args[0] for item in call.call_args_list], ['prepare', 'discard'])
