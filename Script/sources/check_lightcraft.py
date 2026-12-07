"""Run a native acceptance check against an isolated LightCraft library."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import importer as i
from dng import inspect_dng

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path, help="Scratch directory printed by the default benchmark")
    parser.add_argument("--port", type=int, default=17983)
    args = parser.parse_args()
    sample = args.sample.resolve()
    root = Path(tempfile.mkdtemp(prefix='lightcraft-integration-', dir='/private/tmp'))
    app = '/Applications/LightCraft.app/Contents/MacOS/LightCraft'
    library = root / 'library'
    profile = root / 'config'
    i.PORT = args.port
    i.INPUT = root / 'ORF'
    i.OUTPUT = root / 'DNG'
    i.ARCHIVE = root / 'IMPORTED'
    i.JOBS = root / 'Jobs'
    i.LOGS = root / 'Logs'
    i.MANIFEST = i.JOBS / 'smoke.json'
    i.DELETE_NON_ORF = False
    i.RESTORE_DELETED = False
    originals = library / 'Originals'
    folder = Path('2024/2024-12-06')
    dest = originals / folder
    for directory in [i.INPUT / folder, i.OUTPUT, i.ARCHIVE, i.JOBS, i.LOGS, dest, profile]:
        directory.mkdir(parents=True, exist_ok=True)
    assert i.PORT != 7980 and not i.port_open()

    paths = sorted((sample / '07-1w-mp1-p0/0').glob('*.dng'))
    initial = []
    for path in paths[:3]:
        source = i.INPUT / folder / path.with_suffix('.ORF').name
        from_sample = next(p for p in (sample / 'inputs').iterdir() if p.stem == path.stem)
        shutil.copyfile(from_sample, source)
        shutil.copyfile(path, i.OUTPUT / path.name)
        initial.append(source)
    entries = i.add_to_plan({source: i.fingerprint(source) for source in initial})
    for entry, path in zip(entries, paths):
        entry['temporary'] = str(i.OUTPUT / path.name)
        assert i.hash_entry(entry)
    # A different RAW occupies the first name. The third is a prior full-preview
    # conversion of the same RAW, already on disk in its correct folder.
    occupied = dest / paths[0].name
    shutil.copyfile(paths[4], occupied)
    occupied_hash = i.sha256(occupied)
    prior = dest / paths[2].name
    shutil.copyfile(sample / '01-1w-mp1-p2/0' / paths[2].name, prior)
    assert inspect_dng(prior, identity=True) == entries[2]['raw_identity']
    assert i.sha256(prior) != entries[2]['sha256']

    with (root / 'app.log').open('w') as stream:
        command = [app, '--no-demo', '--library', str(library),
                   '--control', str(i.PORT)]
        app_env = {**os.environ, 'LIGHTCRAFT_CONFIG_DIR': str(profile)}
        print('scratch', root, flush=True)
        for reopen in (False, True):
            process = subprocess.Popen(command, env=app_env, stdout=stream, stderr=subprocess.STDOUT)
            try:
                assert i.wait_until(i.port_open, 35)
                i.verified_listener()
                assert i.rpc('library.info')['path'] == str(library)
                if not reopen:
                    i.import_batch(str(folder), entries, originals)
                    print([(entry['status'], entry.get('transfer'), entry.get('error'),
                            entry.get('destination')) for entry in entries], flush=True)
                    assert [entry['status'] for entry in entries] == ['ARCHIVED'] * 3
                    assert i.sha256(occupied) == occupied_hash
                    assert i.rpc('library.info')['unsavedOps'] == 0
                    assert not any(path.exists() for path in initial)
                    assert all(Path(entry['archive']).is_file() for entry in entries)
                    assert (i.OUTPUT / paths[2].name).is_file()
                    assert all(not Path(entry['temporary']).exists() for entry in entries[:2])
                records = i.catalog_records({Path(entry['destination']) for entry in entries})
                assert len(records) == 3 and not any(photo['deleted'] for photo in records.values())
                folders = i.rpc('library.folders')
                assert str(dest) in str(folders)
                if reopen:
                    rendered = root / 'rendered.jpg'
                    result = i.rpc('app.export', {'path': str(rendered), 'ids': [entries[0]['catalog_id']],
                                                 'longEdge': 1024})
                    print('export', result, 'folders verified, persisted after reopen', flush=True)
                    assert rendered.is_file() and rendered.stat().st_size > 1000

                    # Restore a single matching RAW through the importer; other deleted
                    # photos in the scratch catalog must stay deleted.
                    i.rpc('library.removeFolder', {'path': str(dest)})
                    entry = entries[2]
                    source = Path(entry['source'])
                    shutil.copyfile(entry['archive'], source)
                    entry.update(status='HASHED', fingerprint=i.fingerprint(source))
                    i.RESTORE_DELETED = True
                    i.import_batch(str(folder), [entry], originals)
                    assert entry['status'] == 'ARCHIVED'
                    observed = i.catalog_records({Path(item['destination']) for item in entries})
                    assert len(observed) == 3 and sum(not row['deleted'] for row in observed.values()) == 1
                    assert not observed[Path(entry['destination'])]['deleted']
            finally:
                if process.poll() is None and i.port_open():
                    try:
                        i.rpc('app.quit', timeout=10)
                    except (OSError, RuntimeError):
                        pass
                process.wait(timeout=20)
                assert not i.port_open()
    print('PASS native isolated import, collision, prior RAW, persistence, rendering, targeted restore and graceful shutdown')


if __name__ == "__main__":
    main()
