"""Exercise reviewed boot scripts and staging without touching block devices."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'resources/emmc'))
import boot_files
import prepare_boot
import stage_system


FIXTURE = Path(__file__).parent / 'fixtures/cfgload/Generic_cfgload_no_20261014'


def repack(raw, text):
    """Keep a valid U-Boot envelope when testing an unreviewed script body."""
    header = bytearray(raw[:64])
    body = text.encode('utf-8')
    payload = struct.pack('>II', len(body), 0) + body
    struct.pack_into('>I', header, 12, len(payload))
    struct.pack_into('>I', header, 24, zlib.crc32(payload))
    header[4:8] = b'\0' * 4
    struct.pack_into('>I', header, 4, zlib.crc32(header))
    return bytes(header) + payload


class CfgloadTests(unittest.TestCase):
    def test_reviewed_no_avb_script_is_accepted_unchanged(self):
        raw = FIXTURE.read_bytes()
        self.assertEqual(prepare_boot.validate_stock_cfgload(raw), raw)

    def test_config_override_precedes_normal_and_avb_boot_arguments(self):
        text = prepare_boot.decode_cfgload(FIXTURE.read_bytes())
        config = text.index(' config.ini; then env import -t ')
        root_options = [i for i, line in enumerate(text.splitlines())
                        if 'setenv rootopt ' in line]
        self.assertEqual(len(root_options), 2)
        for line in root_options:
            self.assertLess(text.index(text.splitlines()[line]), config)
        self.assertLess(config, text.index('setenv initargs "${rootopt}'))
        self.assertLess(config, text.index('setenv avb_bootargs "${avb_bootargs} ${rootopt}"'))

    def test_unknown_script_with_valid_crcs_is_still_rejected(self):
        raw = FIXTURE.read_bytes()
        text = prepare_boot.decode_cfgload(raw)
        config = next(line for line in text.splitlines(keepends=True)
                      if ' config.ini; then env import -t ' in line)
        changed = repack(raw, text.replace(config, '') + config)
        prepare_boot.decode_cfgload(changed)
        with self.assertRaisesRegex(ValueError, 'Unreviewed stock cfgload'):
            prepare_boot.validate_stock_cfgload(changed)

    def test_corrupt_header_and_payload_are_still_rejected(self):
        raw = FIXTURE.read_bytes()
        for offset, message in ((8, 'header CRC'), (len(raw) - 1, 'data CRC')):
            with self.subTest(offset=offset):
                changed = bytearray(raw)
                changed[offset] ^= 1
                with self.assertRaisesRegex(ValueError, message):
                    prepare_boot.validate_stock_cfgload(bytes(changed))

    def test_stage_and_validate_preserve_reviewed_script_and_internal_paths(self):
        raw = FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'flash'
            source.mkdir()
            stage = root / 'stage'
            stage.mkdir()
            for name in boot_files.BOOT_REQUIRED:
                (source / name).write_bytes(name.encode())
            original_config = b'# user settings\r\nfoo=bar\r\n'
            (source / 'config.ini').write_bytes(original_config)
            # The installation must select the reviewed system script even
            # when /flash/cfgload contains a different script.
            (source / 'cfgload').write_bytes(b'old external boot script')
            stock = root / 'Generic_cfgload'
            stock.write_bytes(raw)
            with patch.object(prepare_boot, 'STOCK_CFGLOAD', stock), \
                    patch.object(stage_system, 'STOCK_CFGLOAD', stock), \
                    patch.object(stage_system, 'private_external', lambda path: Path(path)):
                entries, directories = prepare_boot.stage_files(source, stage)
                manifest = dict(schema=3, boot_strategy='stock-cfgload-config-rootopt',
                                boot_files=entries, boot_directories=directories,
                                boot_excludes=boot_files.BOOT_EXCLUDES)
                (stage / 'manifest.json').write_text(json.dumps(manifest))
                stage_system.validate_boot(stage, source)
            self.assertEqual((stage / 'boot/cfgload').read_bytes(), raw)
            config = (stage / 'boot/config.ini').read_bytes()
            self.assertTrue(config.startswith(original_config))
            self.assertIn(('rootopt=' + prepare_boot.ROOTOPT + '\r\n').encode(), config)
            self.assertEqual((source / 'config.ini').read_bytes(), original_config)


if __name__ == '__main__':
    unittest.main()
