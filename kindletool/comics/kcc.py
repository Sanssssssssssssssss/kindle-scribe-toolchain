"""Run the pinned KCC image converter in isolated, reusable Windows workers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory



if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

def batch_images(job, pending, kcc, workers):
    """Use separate processes because KCC's options and temporary paths are global."""
    if not pending or len(kcc) != 2:
        return 0
    cpus = os.process_cpu_count() or 1
    count = min(len(pending), workers, 4, cpus)
    threads = min(4, max(1, cpus // count))

    def run(numbers):
        with TemporaryDirectory(dir=job, prefix='.kcc-') as scratch:
            env = {**os.environ, 'TEMP': scratch, 'TMP': scratch, 'TMPDIR': scratch,
                   'PYTHONIOENCODING': 'utf-8'}
            subprocess.run([kcc[0], str(Path(__file__).resolve()), str(job), str(threads)],
                           input=json.dumps(numbers), encoding='utf-8', env=env, check=True)

    with ThreadPoolExecutor(max_workers=count) as pool:
        list(pool.map(run, [pending[index::count] for index in range(count)]))
    return count


def worker(job, threads):
    from multiprocessing.pool import ThreadPool
    from kindletool.paths import TOOLS
    from kindletool.comics.workflow import IMAGES, convert_chapter, read_profile
    sys.path.insert(0, str(TOOLS / 'kcc-13.0.4'))
    from kindlecomicconverter import comic2ebook as kcc
    from PIL import ImageFile

    # These overrides are confined to this process and to numbered image folders.
    # KCC otherwise starts one Python process per CPU per chapter and two 7z
    # processes per EPUB. Use its built-in ZIP writer and a small Pillow pool.
    kcc.Pool = lambda maxtasksperchild: ThreadPool(threads)
    kcc.available_archive_tools = lambda: ()
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    profile = read_profile(job)

    def render(options, log):
        with redirect_stdout(log), redirect_stderr(log):
            if kcc.main(options):
                raise ValueError('KCC failed. See ' + log.name)

    for number in json.load(sys.stdin):
        chapter = profile['chapters'][number - 1]
        if (chapter['number'] != number or
                any(Path(row['file']).suffix.lower() not in IMAGES for row in chapter['files'])):
            raise ValueError('Expected a chapter of source images.')
        convert_chapter(job, profile, chapter, render=render)
        print(json.dumps({'converted_chapter': number, 'total': len(profile['chapters'])}), flush=True)


if __name__ == '__main__':
    worker(Path(sys.argv[1]), int(sys.argv[2]))
