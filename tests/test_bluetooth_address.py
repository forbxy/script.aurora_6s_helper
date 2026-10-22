"""Broadcom-only host alignment, deferred activation and rollback isolation."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'resources/bluetooth'))
import bt_address as a
import bt_diagnostics as d
import bt_pairing as p
import bt_worker as w

OLD = '70:4A:0E:AC:8C:AF'
ANDROID = '22:22:B4:16:6B:F5'
PEER = '54:03:84:FD:38:DF'
ARGS = ['/usr/bin/hciattach', '-n', '-s', '115200', '/dev/ttyS1', 'bcm43xx', '2000000']


class AddressEnvironment(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name, value in {'SYSTEMD': self.root/'system.d',
                'DROPIN': self.root/'system.d'/(a.UNIT+'.d')/'90-aurora-android-bt-address.conf',
                'STATE': self.root/'cache/address-change.json', 'BLUETOOTH': self.root/'bluetooth',
                'PCI': self.root/'pci', 'PROC': self.root/'proc'}.items():
            self.enterContext(patch.object(a, name, value))
        (a.BLUETOOTH/'hci0').mkdir(parents=True)
        self.pci = a.PCI/'0000:01:00.0'
        self.pci.mkdir(parents=True)
        (self.pci/'vendor').write_text('0x14e4')
        (self.pci/'device').write_text('0x449d')
        process = a.PROC/'123'
        process.mkdir(parents=True)
        (process/'exe').symlink_to(a.ATTACH)
        (process/'cmdline').write_bytes(b'\0'.join(arg.encode() for arg in ARGS)+b'\0')
        self.hci = 'Bus: UART\nBD Address: '+OLD+'\nManufacturer: Broadcom Corporation (15)\n'
        self.commands = []
        self.effective_override = True
        self.original_args = list(ARGS)
        self.enterContext(patch.object(a, 'run', side_effect=self.command))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.backup = self.root/'backup'
        self.backup.mkdir()
        self.change = {'old_address': OLD, 'android_address': ANDROID,
                       'unit': a.UNIT, 'original_argv': list(ARGS)}

    def unit_info(self):
        args, paths = list(self.original_args), ''
        if a.DROPIN.exists() and self.effective_override:
            args = a.changed_arguments(args, ANDROID)
            paths = str(a.DROPIN)
        return {'LoadState': 'loaded', 'ActiveState': 'active', 'MainPID': '123',
            'ExecStart': '{ path=/usr/bin/hciattach ; argv[]='+' '.join(args)+' ; ignore_errors=no ; }',
            'DropInPaths': paths}

    def command(self, args, **kwargs):
        self.commands.append(list(map(str, args)))
        if args[0] == 'hciconfig':
            return self.hci.encode()
        if args[:2] == ['systemctl', 'show']:
            return '\n'.join(key+'='+value for key,value in self.unit_info().items()).encode()
        if args[:2] == ['systemctl', 'cat']:
            return ('[Service]\nExecStart='+' '.join(self.original_args)+'\n').encode()
        if args == ['systemctl', 'daemon-reload']:
            return b''
        raise AssertionError('Unexpected external command')

    def payload(self, branch='Amlogic-ng'):
        return {'host': ANDROID, 'model': 'A4111', 'branch': branch}


class BroadcomDetectionTests(AddressEnvironment):
    def test_ng_and_no_use_this_boxes_android_address(self):
        # Active links also appear in /sys/class/bluetooth on NG. They are not
        # additional adapters and must not suppress the supported configuration.
        (a.BLUETOOTH/'hci0:16').mkdir()
        for branch in ('Amlogic-ng','Amlogic-no'):
            with self.subTest(branch=branch):
                self.assertEqual(a.plan(self.payload(branch), OLD), self.change)
        other = {**self.payload(), 'host':'22:22:DF:F7:10:9E'}
        self.assertEqual(a.plan(other,OLD)['android_address'], other['host'])
        self.assertFalse(a.STATE.exists())
        self.assertFalse(a.DROPIN.exists())

    def test_address_plan_keeps_strict_failure_for_unsupported_or_multiple_adapters(self):
        with patch.object(w,'controller_addresses',return_value=[OLD]), \
             patch.object(a,'plan',side_effect=ValueError('not Broadcom')):
            with self.assertRaisesRegex(ValueError,'无法自动对齐') as caught:
                w.address_plan(self.payload())
        self.assertIn(OLD,str(caught.exception))
        with patch.object(w,'controller_addresses',return_value=[OLD,'F0:96:02:D0:A1:AB']), \
             patch.object(a,'plan') as probe:
            with self.assertRaisesRegex(ValueError,'不匹配'):
                w.address_plan(self.payload())
            probe.assert_not_called()

    def test_matching_address_skips_chip_probe_on_other_supported_hardware(self):
        with patch.object(w,'controller_addresses',return_value=[ANDROID]),patch.object(a,'plan') as probe:
            self.assertIsNone(w.address_plan(self.payload()))
        probe.assert_not_called()

    def test_multiple_adapters_realtek_and_unverified_models_are_rejected(self):
        for field,value in (('model','A4112'),('branch','Amlogic-ne')):
            with self.subTest(field=field), self.assertRaises(ValueError):
                a.plan({**self.payload(),field:value},OLD)
        (a.BLUETOOTH/'hci1').mkdir()
        with self.assertRaisesRegex(ValueError,'唯一'):
            a.plan(self.payload(),OLD)
        (a.BLUETOOTH/'hci1').rmdir()
        (self.pci/'vendor').write_text('0x10ec')
        (self.pci/'device').write_text('0xb852')
        with self.assertRaisesRegex(ValueError,'PCI ID'):
            a.plan(self.payload(),OLD)
        self.assertFalse(a.DROPIN.exists())

    def test_pci_id_alone_does_not_override_live_manufacturer_bus_or_address(self):
        for hci in (self.hci.replace('(15)','(93)'),self.hci.replace('UART','USB'),self.hci.replace(OLD,ANDROID)):
            with self.subTest(hci=hci):
                self.hci, original = hci, self.hci
                with self.assertRaisesRegex(ValueError,'同一块博通 UART'):
                    a.plan(self.payload(),OLD)
                self.hci=original

    def test_service_and_running_process_must_match(self):
        for args in (ARGS+['extra'],[ARGS[0],'-n','-s','115200','/dev/ttyUSB0','bcm43xx','2000000'],
                     ARGS+['noflow','sleep']):
            self.original_args=args
            with self.subTest(args=args), self.assertRaises(ValueError):
                a.plan(self.payload(),OLD)
        self.original_args=list(ARGS)
        process=a.PROC/'123'
        (process/'exe').unlink()
        (process/'exe').symlink_to('/usr/bin/unrelated')
        with self.assertRaisesRegex(ValueError,'实际程序'):
            a.plan(self.payload(),OLD)

    def test_short_argv_zero_is_allowed_after_real_executable_check(self):
        (a.PROC/'123/cmdline').write_bytes(b'hciattach\0'+b'\0'.join(arg.encode() for arg in ARGS[1:])+b'\0')
        self.assertEqual(a.plan(self.payload(),OLD),self.change)

    def test_argument_defaults_preserve_bcm43xx_flow_control(self):
        self.assertEqual(a.changed_arguments(ARGS,ANDROID),ARGS+['flow','nosleep',ANDROID])
        for flags in (['noflow'],['flow','sleep'],['noflow','nosleep',OLD]):
            explicit=ARGS+flags
            expected=ARGS+[flags[0],flags[1] if len(flags)>1 else 'nosleep',ANDROID]
            self.assertEqual(a.changed_arguments(explicit,ANDROID),expected)
        for value in ('01:22:33:44:55:66','00:00:00:00:00:00','FF:FF:FF:FF:FF:FF','22:22:B4:16:6B:F5\nExecStart=bad'):
            with self.subTest(value=value),self.assertRaises(ValueError):
                a.changed_arguments(ARGS,value)

    def test_foreign_or_symlinked_dropin_is_not_replaced(self):
        a.DROPIN.parent.mkdir(parents=True)
        a.DROPIN.write_text('foreign')
        with self.assertRaisesRegex(ValueError,'没有恢复记录'):
            a.plan(self.payload(),OLD)
        a.DROPIN.unlink()
        outside=self.root/'outside'
        outside.write_text('unchanged')
        a.DROPIN.symlink_to(outside)
        with self.assertRaisesRegex(ValueError,'符号链接'):
            a.plan(self.payload(),OLD)
        self.assertEqual(outside.read_text(),'unchanged')


class AddressPersistenceTests(AddressEnvironment):
    def test_install_is_deferred_and_rollback_restores_original_effective_command(self):
        a.install(self.change,self.backup)
        self.assertIn('flow nosleep '+ANDROID,a.DROPIN.read_text())
        self.assertEqual(a.state()['status'],'installed')
        self.assertTrue((self.backup/'address-change.json').is_file())
        self.assertEqual(a.DROPIN.stat().st_mode&0o777,0o600)
        self.assertFalse(any('restart' in args or 'enable' in args or 'stop' in args for args in self.commands))
        with self.assertRaisesRegex(ValueError,'先重启'):
            a.plan(self.payload(),OLD)
        result=a.rollback()
        self.assertEqual(result['old_address'],OLD)
        self.assertTrue(result['reboot_required'])
        self.assertFalse(a.DROPIN.exists())
        self.assertIsNone(a.state())

    def test_unloaded_dropin_is_automatically_rolled_back(self):
        self.effective_override=False
        with self.assertRaisesRegex(ValueError,'未加载'):
            a.install(self.change,self.backup)
        self.assertFalse(a.DROPIN.exists())
        self.assertIsNone(a.state())

    def test_daemon_reload_failure_restores_configuration(self):
        command=self.command
        first=True
        def fail(args,**kwargs):
            nonlocal first
            if args==['systemctl','daemon-reload'] and first:
                first=False
                raise ValueError('Injected reload failure')
            return command(args,**kwargs)
        with patch.object(a,'run',side_effect=fail),self.assertRaisesRegex(ValueError,'Injected'):
            a.install(self.change,self.backup)
        self.assertFalse(a.DROPIN.exists())
        self.assertIsNone(a.state())

    def test_rollback_failure_keeps_recovery_record_and_clear_instructions(self):
        command=self.command
        def fail(args,**kwargs):
            if args==['systemctl','daemon-reload']:
                raise ValueError('Injected reload failure')
            return command(args,**kwargs)
        with patch.object(a,'run',side_effect=fail),self.assertRaisesRegex(ValueError,'Injected') as caught:
            a.install(self.change,self.backup)
        self.assertTrue(a.STATE.exists())
        self.assertIn('请勿重启',d.message(caught.exception))
        self.assertIn(str(a.STATE),d.message(caught.exception))

    def test_changed_override_is_preserved_for_manual_recovery(self):
        a.install(self.change,self.backup)
        a.DROPIN.write_text(a.DROPIN.read_text()+'# changed externally\n')
        with self.assertRaisesRegex(ValueError,'其他操作修改'):
            a.rollback()
        self.assertTrue(a.DROPIN.exists())
        self.assertIsNotNone(a.state())


class AddressImportTransactionTests(AddressEnvironment):
    def setUp(self):
        super().setUp()
        self.storage=self.root/'bluetooth-storage'
        (self.storage/OLD).mkdir(parents=True)
        (self.storage/OLD/'identity').write_bytes(b'private old identity')
        (self.storage/OLD/'original-device').mkdir()
        (self.storage/OLD/'original-device/info').write_bytes(b'original pairing')
        self.job=self.root/'job'
        self.job.mkdir()
        record=p.convert(PEER,{'Name':'Synthetic remote','DevType':'1','LinkKey':'01'*16,'LinkKeyType':'8'})
        self.record=record
        (self.job/'records.json').write_text(json.dumps({**self.payload(),'records':[record]}))
        (self.job/'plan.json').write_text(json.dumps({'boot_id':'test-boot','created_unix':time.time(),
                                                  'address_change':self.change}))
        self.service_commands=[]
        for name,value in (('STORAGE',self.storage),('BACKUPS',self.root/'pairing-backups')):
            self.enterContext(patch.object(w,name,value))
        self.enterContext(patch.object(w,'job_path',side_effect=Path))
        self.enterContext(patch.object(w,'boot_id',return_value='test-boot'))
        self.enterContext(patch.object(w,'address_plan',return_value=self.change))
        self.enterContext(patch.object(w,'service_active',side_effect=lambda unit:unit=='bluetooth.service'))
        self.enterContext(patch.object(w,'run',side_effect=lambda args,**kw:self.service_commands.append(args) or b''))

    def old_files(self):
        return {str(path.relative_to(self.storage/OLD)):path.read_bytes()
                for path in (self.storage/OLD).rglob('*') if path.is_file()}

    def test_explicit_alignment_required_before_any_mutation(self):
        with self.assertRaisesRegex(ValueError,'需要先确认'):
            w.apply(self.job)
        self.assertFalse((self.storage/ANDROID).exists())
        self.assertFalse(a.DROPIN.exists())
        self.assertEqual(self.service_commands,[])

    def test_changed_adapter_state_aborts_before_writes(self):
        with patch.object(w,'address_plan',return_value=None),self.assertRaisesRegex(ValueError,'已变化'):
            w.apply(self.job,align_address=True)
        self.assertEqual(self.service_commands,[])
        self.assertFalse(a.DROPIN.exists())

    def test_new_host_created_old_bonds_retained_and_restore_only_reverts_address(self):
        old=self.old_files()
        result=w.apply(self.job,align_address=True)
        self.assertTrue(result['address_change'])
        self.assertEqual(result['imported'],1)
        new=self.storage/ANDROID/PEER/'info'
        self.assertEqual(new.read_text(),self.record['info'])
        self.assertFalse((self.storage/ANDROID/'identity').exists())
        self.assertEqual(self.old_files(),old)
        self.assertTrue(a.DROPIN.exists())
        a.rollback()
        self.assertEqual(new.read_text(),self.record['info'])
        self.assertEqual(self.old_files(),old)
        self.assertFalse(any('gremote-reconnect.service' in args for args in self.service_commands))

    def test_configuration_failure_rolls_back_pairing_and_new_adapter_directory(self):
        old=self.old_files()
        self.effective_override=False
        with self.assertRaisesRegex(ValueError,'未加载'):
            w.apply(self.job,align_address=True)
        self.assertFalse((self.storage/ANDROID).exists())
        self.assertFalse(a.DROPIN.exists())
        self.assertEqual(self.old_files(),old)
        self.assertIsNone(a.state())

    def test_service_failure_after_alignment_restores_configuration_and_pairings(self):
        old=self.old_files()
        failed=False
        def command(args,**kwargs):
            nonlocal failed
            self.service_commands.append(args)
            if args==['systemctl','start','bluetooth.service'] and not failed:
                failed=True
                raise ValueError('Injected Bluetooth failure')
            return b''
        with patch.object(w,'run',side_effect=command),self.assertRaisesRegex(ValueError,'Injected'):
            w.apply(self.job,align_address=True)
        self.assertFalse(a.DROPIN.exists())
        self.assertFalse((self.storage/ANDROID).exists())
        self.assertEqual(self.old_files(),old)
        self.assertIsNone(a.state())
