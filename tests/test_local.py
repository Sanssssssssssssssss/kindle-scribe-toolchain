"""Boundaries that should hold even if the reader is connected or jobs are resumed."""
from argparse import ArgumentParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from kindletool.comics.bundles import write_json
from kindletool.comics.verification import tag_evidence, verify
from kindletool.comics.workflow import main, selected_chapters
from kindletool.library.reading import add_commands, run_reading


class LocalTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_local_queue_stays_on_hold_across_implicit_retry_and_explicit_sync(self):
        parser = ArgumentParser()
        add_commands(parser.add_subparsers())
        source = self.root / 'book.pdf'
        source.write_bytes(b'sample')
        device = Mock(side_effect=[{'books': [], 'device_id': 'reader'}, {'books': [], 'device_id': 'reader'},
                                   {'verified': True, 'device_id': 'reader', 'sent': 'book.pdf', 'bytes': 6}])

        def prepare(origin, path, item):
            path.parent.mkdir(parents=True)
            path.write_bytes(origin.read_bytes())

        def call(*args):
            with patch('builtins.print'):
                run_reading(parser.parse_args(['reading', *args]), self.root, device, Mock(), prepare)
            state = json.loads((self.root / 'reading/state.json').read_text('utf-8'))
            return state['want'][0]['status']

        self.assertEqual(call('want', 'Book', '--local-only', '--file', str(source)), 'ready_local')
        call('find', 'Book', '--local-only')
        call('want', 'Book')
        device.assert_not_called()
        self.assertEqual(call('sync'), 'ready_local')
        self.assertEqual([r.args[0] for r in device.call_args_list], ['inventory'])
        self.assertEqual(call('want', 'Book', '--allow-send'), 'sent')
        self.assertEqual([r.args[0] for r in device.call_args_list], ['inventory', 'inventory', 'send'])

    def test_selection_resumes_with_exact_ranges_and_no_outside_or_repeated_inputs(self):
        root = self.root / 'pages'
        (root / 'vol').mkdir(parents=True)
        (root / 'serial').mkdir()
        for name in ('vol/1', 'vol/2', 'vol/10', 'serial/1'):
            (root / (name + '.png')).touch()
        first = {'folder': 'vol', 'first': 2, 'last': 3, 'label': 'end'}
        selected = selected_chapters(root, [first, {'folder': 'serial', 'label': 'next'}])
        self.assertEqual([[p.name for p in files] for _, files in selected], [['2.png', '10.png'], ['1.png']])
        for bad in ({'first': 3}, {'folder': '../other'}, {'first': 0}, {'last': 4}, {'last': True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                selected_chapters(root, [first, {**first, **bad, 'label': 'another'}])

    def test_releasing_local_hold_rechecks_the_source_and_staged_copy(self):
        parser = ArgumentParser()
        add_commands(parser.add_subparsers())
        source = self.root / 'book.txt'
        source.write_bytes(b'old')
        sent = []

        def device(action, *args):
            if action == 'inventory':
                return {'device_id': 'reader', 'books': []}
            self.assertEqual(action, 'send')
            sent.append(Path(args[0]).read_bytes())
            return {'verified': True, 'device_id': 'reader', 'sent': 'book.txt', 'bytes': len(sent[-1])}

        def prepare(origin, destination, _item):
            destination.parent.mkdir(parents=True)
            destination.write_bytes(origin.read_bytes())

        def want(*extra):
            args = parser.parse_args(['reading', 'want', 'Book', *extra])
            with patch('builtins.print'):
                run_reading(args, self.root, device, Mock(), prepare)
            state = json.loads((self.root / 'reading/state.json').read_text('utf8'))
            return Path(state['want'][0]['staged_file'])

        want('--local-only', '--file', str(source))
        source.write_bytes(b'new')
        staged = want('--local-only', '--file', str(source))
        self.assertEqual(staged.read_bytes(), b'new')
        staged.write_bytes(b'bad')
        want('--allow-send')
        self.assertEqual(sent, [b'new'])
        self.assertEqual(source.read_bytes(), b'new')

    def test_pdf_replay_recovers_between_publication_steps_and_protects_other_files(self):
        pages, job = self.root / 'images', self.root / 'job'
        pages.mkdir()
        Image.new('L', (100, 160), 85).save(pages / '1.png')
        command = ['prepare', '--input', str(pages), '--title', 'Replay', '--author', 'A', '--job', str(job)]
        with patch('kindletool.comics.desktop.ROOT', self.root), patch('builtins.print'):
            with patch('kindletool.comics.desktop.write_json', side_effect=OSError('interrupted')):
                with self.assertRaisesRegex(OSError, 'interrupted'):
                    main(command)
            with patch.object(Path, 'rename', side_effect=OSError('offline')):
                with self.assertRaisesRegex(OSError, 'offline'):
                    main(command)
            self.assertEqual(main(command), 0)
            book = Path(verify(job, 'pdf')['books'][0]['file'])
            original = book.read_bytes()
            with self.assertRaisesRegex(ValueError, 'occupies'):
                main([*command[:-1], str(self.root / 'other')])
            self.assertEqual(book.read_bytes(), original)

    def test_pdf_volume_budget_discards_a_partial_chapter_and_preserves_next_book(self):
        source, job = self.root / 'input', self.root / 'job'
        for chapter in ('first', 'second'):
            (source / chapter).mkdir(parents=True)
            for n in range(2):
                img = Image.effect_noise((620, 620), 75)
                img.save(source / chapter / f'{n}.png')
        with patch('kindletool.comics.desktop.ROOT', self.root), patch('builtins.print'):
            main(['prepare', '--input', str(source), '--title', 'Book', '--author', 'Author',
                  '--job', str(job), '--max-mib', '1'])
            verified = verify(job, 'pdf')
            self.assertEqual([b['pages'] for b in verified['books']], [2, 2])
            receipt = json.loads((job / 'desktop.json').read_text('utf-8'))
            receipt['books'].pop()
            write_json(job / 'desktop.json', receipt)
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                verify(job, 'pdf')

    def test_wrong_series_assignment_fails_even_when_account_counts_match(self):
        books = [{'id': 'a', 'sha256': 's1'}, {'id': 'b', 'sha256': 's2'}]
        registry = [{**b, 'collection_ids': [b['id']]} for b in books]
        write_json(self.root / 'tags-complete.json', {'books': 2, 'collections': 2,
                   'state': 'account_associations_verified'})
        write_json(self.root / 'tag-results.json', [
            {'collection_id': k, 'document_ids': [k], 'account_member_count': 1,
             'account_associations_verified': True} for k in ('a', 'b')])
        plan = {'books': registry, 'groups': {'a': ['a'], 'b': ['b']}}
        write_json(self.root / 'local-tag-plan.json', plan)
        tag_evidence(self.root, books)
        registry[0]['collection_ids'] = ['b']
        write_json(self.root / 'local-tag-plan.json', plan)
        with self.assertRaisesRegex(ValueError, 'assignment changed'):
            tag_evidence(self.root, books)
