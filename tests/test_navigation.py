"""Offline bookmark lookup across verified editions and older task receipts."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from kindletool.comics.bundles import read_json, write_json
from kindletool.tasks.errors import Problem
from kindletool.tasks.navigation import locate, match_chapter, write_reading_page


class Navigation(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.job = self.root / 'job'
        self.index = self.job / 'reading-index.json'
        self.book = self.root / 'ready' / '星 #1.pdf'
        self.book.parent.mkdir()
        self.book.write_bytes(b'fixture')
        self.task = dict(task_id='fixture', job=str(self.job), pipeline_job=str(self.job / 'pipeline'),
                         index_file=str(self.index), title='星港 & 航向', source_hash='fixture', receipts={})
        self.add_edition('pdf', self.book, ['卷180', '第176-184话', '第184.5話', '<番外>'])

    def add_edition(self, edition, file, names):
        path = self.job / f'verify-{edition}.json'
        self.task['receipts'][edition] = dict(path=str(path), count=1, files=[str(file)], pages=12)
        book = dict(file=str(file), pages=12, title='星港', sha256=sha256(file.read_bytes()).hexdigest())
        write_json(path, dict(state='passed', target=edition, series=self.task['title'], source_hash='fixture',
                              pages=12, chapters=len(names), books=[book]))
        work = Path(self.task['pipeline_job'])
        index = read_json(self.index) if self.index.exists() else {}
        rows = {name: dict(entry=i, volume=1, file=str(file)) for i, name in enumerate(names, 1)}
        if edition == 'pdf':
            toc = [[1, name, i * 3 + 1] for i, name in enumerate(names)]
            write_json(work / 'desktop.json', dict(books=[dict(book, toc=toc)]))
            for _, name, page in toc:
                rows[name]['page'] = page
        else:
            write_json(work / 'build-results.json', [dict(book, native_chapters=names)])
        index[edition] = rows
        write_json(self.index, index)

    def test_custom_pipeline_in_library_requires_matching_pdf_proof(self):
        from kindletool.library import audit
        self.job = self.root / 'reading/jobs/actual'
        self.index = self.job / 'reading-index.json'
        self.task.update(job=str(self.job), index_file=str(self.index),
                         pipeline_job=str(self.job.parent / 'older' / 'volume01'))
        self.add_edition('pdf', self.book, ['第1话'])
        write_json(self.job / 'status.json', self.task)
        self.assertEqual(audit.collect(self.root)['counts']['indexed'], 1)
        (self.job / 'verify-pdf.json').unlink()
        stale = audit.collect(self.root)
        self.assertEqual(stale['state'], 'partial')
        self.assertEqual(stale['counts']['indexed'], 0)

    def test_custom_pipeline_must_not_follow_a_junction_even_to_another_job(self):
        from _winapi import CreateJunction
        from kindletool.library.coverage import job_directory
        jobs = self.root / 'reading/jobs'
        outside = jobs / 'different'
        outside.mkdir(parents=True)
        link = jobs / 'redirect'
        CreateJunction(str(outside), str(link))
        self.addCleanup(link.rmdir)
        with self.assertRaises(ValueError):
            job_directory(link, jobs)

    def test_ranges_and_halves_are_resolved_separately_for_each_edition(self):
        native = self.book.with_suffix('.mobi')
        native.write_bytes(b'native')
        self.add_edition('native', native, ['话180'])
        hit = locate(self.task, '第180话', root=self.root)
        self.assertEqual(hit['locations']['pdf']['page'], 4)
        self.assertEqual(hit['matches']['pdf'], dict(kind='range', label='第176-184话'))
        self.assertEqual(hit['matches']['native'], dict(kind='normalized', label='话180'))
        self.assertNotIn('page', hit['locations']['native'])
        self.assertEqual(locate(self.task, '第180卷', root=self.root)['locations']['pdf']['page'], 1)
        self.assertEqual(locate(self.task, '话184.50', root=self.root)['locations']['pdf']['page'], 7)
        for query in ('第180.5话', '180', '第185话'):
            with self.assertRaisesRegex(Problem, 'CHAPTER_NOT_FOUND'):
                locate(self.task, query, root=self.root)

    def test_exact_label_wins_and_ambiguous_ranges_return_candidates(self):
        rows = ['第1-8话', '话05-12', '第6話', '第006话']
        self.assertEqual(match_chapter(rows, '第6話', 'pdf')['kind'], 'exact')
        for query, expected in [('第5话', rows[:2]), ('话06', rows[2:])]:
            with self.assertRaises(Problem) as failure:
                match_chapter(rows, query, 'pdf')
            self.assertEqual(failure.exception.code, 'CHAPTER_AMBIGUOUS')
            self.assertEqual(failure.exception.context['candidates'], expected)

    def test_older_task_renders_outside_job_and_escapes_links(self):
        path = self.root / 'cache' / 'index.html'
        before = self.index.read_bytes()
        html = write_reading_page(self.task, path, root=self.root).read_text(encoding='utf-8')
        self.assertEqual(self.index.read_bytes(), before)
        self.assertIn('星港 &amp; 航向', html)
        self.assertIn('&lt;番外&gt;', html)
        self.assertIn(self.book.as_uri() + '#page=4', html)
        self.assertEqual(html.count('#page='), 4)

    def test_missing_or_corrupt_evidence_cannot_link_to_a_book(self):
        dest = self.root / 'unsafe.html'
        original = read_json(self.index)
        broken = read_json(self.index)
        broken['pdf']['第176-184话']['page'] = 9
        write_json(self.index, broken)
        with self.assertRaises(Problem):
            write_reading_page(self.task, dest, root=self.root)
        write_json(self.index, original)
        self.book.unlink()
        with self.assertRaises(Problem):
            locate(self.task, '卷180', root=self.root)
        outside = self.root / 'other.pdf'
        outside.write_bytes(b'outside')
        self.add_edition('pdf', outside, ['第180话'])
        with self.assertRaises(Problem):
            write_reading_page(self.task, dest, root=self.root)
        self.assertFalse(dest.exists())
        self.task['receipts'].clear()
        with self.assertRaisesRegex(Problem, 'INDEX_MISSING'):
            locate(self.task, '第180话', root=self.root)
