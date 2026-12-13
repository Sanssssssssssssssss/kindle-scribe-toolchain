"""Archive a clean Git commit, excluding library data and checking every member."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from validate_package import ROOT, validate, validate_member


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    metadata = validate()
    tracked_changes = subprocess.check_output(['git','status','--porcelain','--untracked-files=no'], cwd=ROOT, text=True)
    if tracked_changes:
        raise ValueError('Commit the reviewed source before producing a release archive.')
    commit = subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    prefix = 'kindle-scribe-' + metadata['version'] + '/'
    target = output / ('kindle-scribe-' + metadata['version'] + '.zip')
    temporary = target.with_suffix('.partial')
    subprocess.run(['git','archive','--format=zip','--prefix='+prefix,'--output='+str(temporary),commit],
                   cwd=ROOT, check=True)
    hashes = {}
    with ZipFile(temporary) as archive:
        if archive.testzip() is not None:
            raise ValueError('The source archive failed its CRC check.')
        for row in archive.infolist():
            if row.is_dir():
                continue
            name = row.filename.removeprefix(prefix)
            content = archive.read(row)
            validate_member(name, content)
            hashes[name] = sha256(content).hexdigest()
    manifest = {**metadata, 'commit':commit, 'files':hashes, 'runtime_data_included':False}
    with ZipFile(temporary, 'a', compression=ZIP_DEFLATED) as archive:
        # Reuse the Git commit timestamp so packaging twice does not change the digest.
        entry = ZipInfo(prefix + 'SOURCE-MANIFEST.json', archive.infolist()[0].date_time)
        archive.writestr(entry, json.dumps(manifest, indent=2)+'\n', compress_type=ZIP_DEFLATED)
    with ZipFile(temporary) as archive:
        assert all(sha256(archive.read(prefix+name)).hexdigest() == value for name,value in hashes.items())
    temporary.replace(target)
    digest = sha256(target.read_bytes()).hexdigest()
    (output/'SHA256SUMS').write_text(digest+'  '+target.name+'\n', encoding='utf-8')
    (output/'release-manifest.json').write_text(json.dumps({**manifest,'archive':target.name,
        'archive_sha256':digest},indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'archive':str(target),'sha256':digest,'source_files':len(hashes),
                      'commit':commit,'runtime_data_included':False}))


if __name__ == '__main__':
    main()
