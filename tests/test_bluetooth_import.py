"""Android ABI fixtures, native overwrite, isolation, rollback and privacy."""
import configparser
import copy
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'resources/bluetooth'))
import bt_pairing as p
import bt_worker as w

HOST = 'F0:96:02:D0:A1:AB'
PEER = '54:03:84:FD:38:DF'
OTHER = '11:22:33:44:55:66'
KEY = bytes(range(1, 17))
IRK = bytes(range(17, 33))


def ble(name='Any vendor remote', peer=PEER, pid=True):
    result = {'Name': name, 'DevType': '2', 'AddrType': '0',
              'LE_KEY_PENC': struct.pack('<16sQHBB', KEY, 0xfedcba9876543210, 0x1234, 4, 16).hex(),
              'Service': '00001812-0000-1000-8000-00805f9b34fb 180f'}
    if pid:
        result['LE_KEY_PID'] = (IRK+b'\0'+bytes.fromhex(peer.replace(':', ''))).hex()
    return result


def classic():
    return {'Name': 'Headset', 'DevType': '1', 'LinkKey': KEY.hex(),
            'LinkKeyType': '8', 'PinLength': '0', 'Service': '110b;110e'}


def android(rows):
    conf = configparser.ConfigParser(interpolation=None)
    conf.optionxform = str
    conf['Adapter'] = {'Address': HOST, 'LE_LOCAL_KEY_IR': 'aa'*16}
    for address, row in rows.items():
        conf[address] = row
    return p.render(conf)


class ConversionTests(unittest.TestCase):
    def test_arbitrary_ble_public_device_and_hid_service(self):
        result = p.parse_android(android({PEER: ble()}))
        self.assertEqual(result['host'], HOST)
        record = result['records'][0]
        self.assertEqual(record['name'], 'Any vendor remote')
        conf = p.ini(record['info'])
        self.assertEqual(conf['LongTermKey']['Key'], KEY.hex().upper())
        self.assertEqual(conf['IdentityResolvingKey']['Key'], IRK.hex().upper())
        self.assertEqual(int(conf['LongTermKey']['Rand']), 0xfedcba9876543210)
        self.assertEqual(int(conf['LongTermKey']['EDiv']), 0x1234)
        self.assertIn('00001812-0000-1000-8000-00805f9b34fb;', conf['General']['Services'])

    def test_classic_link_key_and_dual_mode(self):
        one = p.ini(p.convert(PEER, classic())['info'])
        self.assertEqual(one['General']['SupportedTechnologies'], 'BR/EDR;')
        self.assertEqual(dict(one['LinkKey']), {'Key': KEY.hex().upper(), 'Type': '8', 'PINLength': '0'})
        row = {**ble(), **classic(), 'DevType': '3'}
        two = p.ini(p.convert(PEER, row)['info'])
        self.assertIn('LinkKey', two)
        self.assertIn('LongTermKey', two)
        self.assertEqual(two['General']['SupportedTechnologies'], 'BR/EDR;LE;')

    def test_public_peer_without_irk_and_secure_connections_zero_rand_ediv(self):
        row = ble(pid=False)
        row['LE_KEY_PENC'] = struct.pack('<16sQHBB', KEY, 0, 0, 1, 16).hex()
        conf = p.ini(p.convert(PEER, row)['info'])
        self.assertNotIn('IdentityResolvingKey', conf)
        self.assertEqual(conf['LongTermKey']['Rand'], '0')
        self.assertEqual(conf['LongTermKey']['Authenticated'], '0')

    def test_six_remote_records_include_public_identity_with_zero_optional_irk(self):
        # Reproduce the inspected Android layouts with synthetic encryption keys.
        names = {PEER: 'XiaoPaiRC_173', 'A4:C1:38:9D:08:BD': 'UR02',
                 'E8:DF:24:94:41:B1': 'B25', '0C:F3:72:30:3F:43': 'CMCC_Voice_Remote',
                 'F0:63:F9:00:9D:9D': 'R22-IBLV2', '26:10:30:11:2E:AC': 'Remote-V12'}
        rows = {}
        for peer, name in names.items():
            row = ble(name, peer)
            if name in ('CMCC_Voice_Remote', 'R22-IBLV2', 'Remote-V12'):
                row['LE_KEY_PID'] = (bytes(16)+b'\0'+bytes.fromhex(peer.replace(':', ''))).hex()
            rows[peer] = row
        result = p.parse_android(android(rows))
        self.assertEqual(result['saved_peer_count'], 6)
        self.assertEqual(result['skipped'], [])
        self.assertCountEqual([record['name'] for record in result['records']], names.values())
        for record in result['records']:
            conf = p.ini(record['info'])
            self.assertEqual(conf['LongTermKey']['Key'], KEY.hex().upper())
            self.assertEqual('IdentityResolvingKey' in conf,
                             record['name'] in ('XiaoPaiRC_173', 'UR02', 'B25'))

    def test_zero_optional_irk_still_requires_valid_stable_identity_and_ltk(self):
        row = ble()
        row['LE_KEY_PID'] = (bytes(16)+b'\0'+bytes.fromhex(PEER.replace(':', ''))).hex()
        row['LE_KEY_PENC'] = struct.pack('<16sQHBB', bytes(16), 0, 0, 1, 16).hex()
        result = p.parse_android(android({PEER: row}))
        self.assertEqual(result['records'], [])
        self.assertEqual(result['skipped'][0]['name'], row['Name'])
        row = ble()
        row['LE_KEY_PID'] = (bytes(16)+b'\1'+bytes.fromhex(PEER.replace(':', ''))).hex()
        with self.assertRaisesRegex(ValueError, '静态身份'):
            p.convert(PEER, row)

    def test_zero_optional_irk_allows_static_identity_but_not_corrupt_nonzero_irk(self):
        peer = 'C1:22:33:44:55:66'
        row = ble(peer=peer)
        row['LE_KEY_PID'] = (bytes(16)+b'\1'+bytes.fromhex(peer.replace(':', ''))).hex()
        record = p.convert(PEER, row)
        self.assertEqual(record['peer'], peer)
        conf = p.ini(record['info'])
        self.assertEqual(conf['General']['AddressType'], 'static')
        self.assertNotIn('IdentityResolvingKey', conf)
        row['LE_KEY_PID'] = (b'\xff'*16+b'\1'+bytes.fromhex(peer.replace(':', ''))).hex()
        with self.assertRaises(ValueError):
            p.convert(PEER, row)

    def test_rpa_record_resolves_to_static_identity_and_unresolvable_is_skipped(self):
        identity = 'C1:22:33:44:55:66'
        row = ble(peer=identity)
        row['AddrType'] = '1'
        row['LE_KEY_PID'] = (IRK+b'\1'+bytes.fromhex(identity.replace(':', ''))).hex()
        result = p.convert(PEER, row)
        self.assertEqual(result['peer'], identity)
        self.assertEqual(p.ini(result['info'])['General']['AddressType'], 'static')
        del row['LE_KEY_PID']
        with self.assertRaisesRegex(ValueError, '静态身份'):
            p.convert(PEER, row)

    def test_signed_write_key_abi_counter_and_direction(self):
        row = ble()
        row['LE_KEY_PCSRK'] = struct.pack('<I16sB3x', 123456, IRK, 4).hex()
        row['LE_KEY_LCSRK'] = struct.pack('<I16sB3x', 9, KEY, 1).hex()
        conf = p.ini(p.convert(PEER, row)['info'])
        self.assertEqual(conf['RemoteSignatureKey']['Key'], IRK.hex().upper())
        self.assertEqual(conf['RemoteSignatureKey']['Counter'], '123456')
        self.assertEqual(conf['LocalSignatureKey']['Authenticated'], 'false')
        self.assertEqual(conf['RemoteSignatureKey']['Authenticated'], 'true')

    def test_local_reproduction_key_is_never_mistaken_for_peer_ltk(self):
        row = ble()
        del row['LE_KEY_PENC']
        row['LE_KEY_LENC'] = struct.pack('<16sHBB', KEY, 3, 16, 4).hex()
        result = p.parse_android(android({PEER: row}))
        self.assertEqual(result['records'], [])
        self.assertEqual(len(result['skipped']), 1)

    def test_corrupt_and_unpaired_records_are_skipped_without_secret_output(self):
        row = ble()
        row['LE_KEY_PENC'] = KEY.hex()
        result = p.parse_android(android({PEER: row, OTHER: {'Name': 'Unpaired'}}))
        self.assertEqual(result['records'], [])
        self.assertEqual(len(result['skipped']), 2)
        self.assertNotIn(KEY.hex(), json.dumps(result))
        broken = '[Adapter]\nAddress='+HOST+'\n[bad\n'+KEY.hex()
        with self.assertRaises(ValueError) as error:
            p.parse_android(broken)
        self.assertNotIn(KEY.hex(), str(error.exception))

    def test_duplicate_identity_records_are_all_rejected(self):
        result = p.parse_android(android({PEER: ble(), OTHER: ble()}))
        self.assertEqual(result['records'], [])
        self.assertEqual(len(result['skipped']), 2)

    def test_merge_android_auth_wins_and_preserves_alias_other_transport(self):
        incoming = p.convert(PEER, ble(pid=False))['info']
        old = p.ini(p.convert(PEER, classic())['info'])
        old['General']['Alias'] = 'My alias'
        old['General']['Blocked'] = 'true'
        old['IdentityResolvingKey'] = {'Key': IRK.hex()}
        result = p.ini(p.merged_info(p.render(old), incoming))
        self.assertEqual(result['General']['Alias'], 'My alias')
        self.assertEqual(result['General']['Blocked'], 'true')
        self.assertIn('LinkKey', result)
        self.assertNotIn('IdentityResolvingKey', result)
        self.assertEqual(result['LongTermKey']['Key'], KEY.hex().upper())

    def test_idempotent_merge_ignores_native_service_order_and_key_hex_case(self):
        incoming = p.convert(PEER, ble())['info']
        existing = p.ini(incoming)
        existing['General']['Services'] = ';'.join(reversed(existing['General']['Services'].split(';')[:-1]))+';'
        existing['LongTermKey']['Key'] = KEY.hex().lower()
        text = p.render(existing)
        self.assertTrue(p.same_info(text, p.merged_info(text, incoming)))


class TransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.storage, self.backups, self.job = self.root/'native', self.root/'backups', self.root/'job'
        self.directory = self.storage/HOST
        self.directory.mkdir(parents=True)
        (self.directory/'identity').write_text('CE identity remains private')
        self.job.mkdir()
        self.payload = p.parse_android(android({PEER: ble()}))
        (self.job/'records.json').write_text(json.dumps(self.payload))
        (self.job/'plan.json').write_text(json.dumps({'boot_id': 'test-boot', 'created_unix': time.time()}))
        self.calls = []
        for name, value in (('STORAGE', self.storage), ('BACKUPS', self.backups)):
            patcher = patch.object(w, name, value)
            patcher.start(); self.addCleanup(patcher.stop)
        patches = [patch.object(w, 'job_path', side_effect=Path), patch.object(w, 'boot_id', return_value='test-boot'),
                   patch.object(w, 'adapter_present'), patch.object(w, 'service_active', side_effect=lambda unit: unit=='bluetooth.service'),
                   patch.object(w, 'run', side_effect=self.command)]
        for patcher in patches:
            patcher.start(); self.addCleanup(patcher.stop)

    def command(self, args, **kwargs):
        self.calls.append(args)
        return b''

    def native(self):
        return {str(path.relative_to(self.storage)): path.read_bytes()
                for path in self.storage.rglob('*') if path.is_file()}

    def old_pairing(self):
        target = self.directory/PEER
        target.mkdir()
        conf = p.ini(self.payload['records'][0]['info'])
        conf['LongTermKey']['Key'] = 'AA'*16
        (target/'info').write_text(p.render(conf))
        (target/'attributes').write_text('Old GATT')
        (target/'ccc').write_text('Old CCC')
        cache = self.directory/'cache'
        cache.mkdir()
        (cache/PEER).write_text('Old device cache')
        other = self.directory/OTHER
        other.mkdir()
        (other/'info').write_text('CE-only pairing must stay')

    def test_automatically_overwrites_existing_ce_keys_and_backs_up(self):
        self.old_pairing()
        before = self.native()
        result = w.apply(self.job)
        conf = p.ini((self.directory/PEER/'info').read_text())
        self.assertEqual(conf['LongTermKey']['Key'], KEY.hex().upper())
        self.assertEqual((self.directory/'identity').read_bytes(), before['%s/identity'%HOST])
        self.assertEqual((self.directory/OTHER/'info').read_bytes(), before['%s/%s/info'%(HOST,OTHER)])
        self.assertFalse((self.directory/PEER/'attributes').exists())
        backup = Path(result['backup'])
        self.assertEqual((backup/PEER/'device/info').read_bytes(), before['%s/%s/info'%(HOST,PEER)])
        self.assertEqual((backup/PEER/'cache').read_text(), 'Old device cache')
        self.assertNotIn(KEY.hex().upper(), json.dumps(result))
        self.assertFalse(any('gremote-reconnect.service' in args for args in self.calls))
        self.assertFalse(any('enable' in args or 'disable' in args for args in self.calls))

    def test_identical_credentials_do_not_restart_bluetooth(self):
        target = self.directory/PEER
        target.mkdir()
        (target/'info').write_text(self.payload['records'][0]['info'])
        before = self.native()
        result = w.apply(self.job)
        self.assertEqual(result['unchanged'], 1)
        self.assertFalse(result['bluetooth_restarted'])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.native(), before)

    def test_restart_failure_rolls_back_old_bond_and_all_cache_files(self):
        self.old_pairing()
        before = self.native()
        failed = False
        def command(args, **kwargs):
            nonlocal failed
            self.calls.append(args)
            if args == ['systemctl', 'start', 'bluetooth.service'] and not failed:
                failed = True
                raise ValueError('Injected start failure')
            return b''
        with patch.object(w, 'run', side_effect=command):
            with self.assertRaisesRegex(ValueError, 'Injected'):
                w.apply(self.job)
        self.assertEqual(self.native(), before)
        self.assertEqual(json.loads(next(self.backups.glob('*/manifest.json')).read_text())['status'], 'rolled_back')

    def test_second_device_write_failure_removes_new_device_and_restores_first(self):
        self.old_pairing()
        self.payload['records'].append(p.convert('22:33:44:55:66:77', classic()))
        (self.job/'records.json').write_text(json.dumps(self.payload))
        before = self.native()
        real_write = w.write_info
        count = 0
        def write(path, content):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('Injected second write failure')
            real_write(path, content)
        with patch.object(w, 'write_info', side_effect=write):
            with self.assertRaises(OSError):
                w.apply(self.job)
        self.assertEqual(self.native(), before)

    def test_existing_active_helper_is_resumed_without_changing_enable_state(self):
        with patch.object(w, 'service_active', return_value=True):
            w.apply(self.job)
        self.assertIn(['systemctl', 'stop', 'gremote-reconnect.service'], self.calls)
        self.assertIn(['systemctl', 'start', 'gremote-reconnect.service'], self.calls)
        self.assertFalse(any('enable' in args or 'disable' in args for args in self.calls))

    def test_expired_or_foreign_selection_never_writes_or_stops_services(self):
        for plan, peers in (({'boot_id':'other-boot','created_unix':time.time()},None),
                            ({'boot_id':'test-boot','created_unix':time.time()-901},None),
                            ({'boot_id':'test-boot','created_unix':time.time()},[OTHER])):
            (self.job/'plan.json').write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                w.apply(self.job, peers)
        self.assertEqual(self.calls, [])

    def test_symlinked_device_cannot_redirect_an_import(self):
        outside = self.root/'outside'
        outside.mkdir()
        (self.directory/PEER).symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            w.apply(self.job)
        self.assertEqual(self.calls, [])
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
