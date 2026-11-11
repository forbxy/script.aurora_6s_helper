"""CoreELEC 22.0-Piers_rc2 boot scripts, taken verbatim from the official tag.

Source: CoreELEC/CoreELEC, projects/Amlogic-ce/devices/Amlogic-no/bootloader/scripts/.
Only the U-Boot image envelope is rebuilt locally; no block devices are used.
"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'resources/emmc'))
import boot_files
import policy
import prepare_boot
import stage_system
from prepare_boot_environment import BOOTCMD
from test_cfgload import FIXTURE, repack


FIXTURES = Path(__file__).parent / 'fixtures/cfgload'


class CoreELECRc2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (FIXTURES / 'Generic_cfgload_no_22.0-Piers_rc2.src').read_text(encoding='utf-8')
        cls.raw = repack(FIXTURE.read_bytes(), cls.text)
        autoscript = (FIXTURES / 'aml_autoscript_no_22.0-Piers_rc2.src').read_text(encoding='utf-8')
        line = next(line for line in autoscript.splitlines() if line.startswith('setenv cfgloademmc '))
        cls.scanner = line.split("'", 2)[1]

    def test_official_scanner_install_and_remove_preserve_other_environment(self):
        self.assertEqual(policy.scanner(self.scanner), (35, True))
        env = dict(bootcmd=BOOTCMD, bootfromemmc='run cfgloademmc', bootfromnand='0',
                   active_slot='_b', storeboot='get_valid_slot; imgread kernel ${boot_part}',
                   cfgloademmc=self.scanner)
        before = copy.deepcopy(env)
        for action, count in (('install', 29), ('remove', 24)):
            with self.subTest(action=action):
                self.assertEqual(policy.scanner(policy.environment_change(env, action)), (count, True))
                self.assertEqual(env, before)

    def test_custom_scanners_are_still_rejected(self):
        for changed in (self.scanner + ' run custom',
                        self.scanner.replace('20 21 22 23', '20 22 23'),
                        self.scanner.replace('22 23;', '22 23 24;'),
                        self.scanner.replace('source ${loadaddr}; autoscr ${loadaddr}', 'source ${loadaddr}')):
            with self.subTest(scanner=changed), self.assertRaisesRegex(ValueError, '未知 eMMC'):
                policy.scanner(changed)

    def test_official_cfgload_is_accepted_without_modification(self):
        self.assertEqual(prepare_boot.validate_stock_cfgload(self.raw), self.raw)

    def test_config_overrides_all_root_defaults_before_boot_arguments(self):
        lines = self.text.splitlines()
        config = next(i for i, line in enumerate(lines) if ' config.ini; then env import -t ' in line)
        defaults = [i for i, line in enumerate(lines) if 'setenv rootopt ' in line]
        self.assertEqual(len(defaults), 3)
        self.assertTrue(all(i < config for i in defaults))
        for command in ('setenv initargs "${rootopt}', 'setenv bootargs "${bootargs}'):
            self.assertLess(config, next(i for i, line in enumerate(lines) if line.startswith(command)))

    def test_reordered_config_with_valid_crcs_is_still_rejected(self):
        config = next(line for line in self.text.splitlines(keepends=True)
                      if ' config.ini; then env import -t ' in line)
        changed = repack(self.raw, self.text.replace(config, '') + config)
        prepare_boot.decode_cfgload(changed)
        with self.assertRaisesRegex(ValueError, 'Unreviewed stock cfgload'):
            prepare_boot.validate_stock_cfgload(changed)

    def test_staging_preserves_official_script_and_internal_boot_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'flash'
            source.mkdir()
            stage = root / 'stage'
            stage.mkdir()
            for name in boot_files.BOOT_REQUIRED:
                (source / name).write_bytes(name.encode())
            config = b'# existing settings\ncec_func_config=7f\n'
            (source / 'config.ini').write_bytes(config)
            stock = root / 'Generic_cfgload'
            stock.write_bytes(self.raw)
            with patch.object(prepare_boot, 'STOCK_CFGLOAD', stock), \
                    patch.object(stage_system, 'STOCK_CFGLOAD', stock), \
                    patch.object(stage_system, 'private_external', lambda path: Path(path)):
                entries, directories = prepare_boot.stage_files(source, stage)
                manifest = dict(schema=3, boot_strategy='stock-cfgload-config-rootopt',
                                boot_files=entries, boot_directories=directories,
                                boot_excludes=boot_files.BOOT_EXCLUDES)
                (stage / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
                stage_system.validate_boot(stage, source)
            self.assertEqual((stage / 'boot/cfgload').read_bytes(), self.raw)
            self.assertEqual((stage / 'boot/config.ini').read_bytes(),
                             prepare_boot.configure_rootopt(config))
            self.assertEqual((source / 'config.ini').read_bytes(), config)


if __name__ == '__main__':
    unittest.main()
