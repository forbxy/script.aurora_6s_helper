"""Validate a release tag and build its Kodi ZIP and SHA256 sidecar."""
import argparse
import hashlib
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import build_package


def validate_tag(tag):
    addon_id, version = build_package.get_addon_info()
    expected = 'v' + version
    if tag != expected:
        raise ValueError('Tag must match addon.xml: expected %s, got %s' % (expected, tag))
    return addon_id, version


def build(tag):
    addon_id, version = validate_tag(tag)
    package = build_package.zip_addon(addon_id, version)
    checksum = package.with_suffix(package.suffix + '.sha256')
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    checksum.write_text('%s  %s\n' % (digest, package.name), encoding='utf-8')
    return package, checksum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag', help='Release tag, e.g. v1.10.3')
    parser.add_argument('--check', action='store_true', help='Check the version without building')
    args = parser.parse_args()
    validate_tag(args.tag)
    if args.check:
        print('Verified tag: ' + args.tag)
        return
    package, checksum = build(args.tag)
    output = ''.join('%s=%s\n' % (name, path.relative_to(ROOT).as_posix())
                     for name, path in (('package', package), ('checksum', checksum)))
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.write(output)
    print(output, end='')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
