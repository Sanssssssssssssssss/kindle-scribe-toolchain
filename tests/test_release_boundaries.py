"""Portable marketplace metadata is allowed; runtime files and credentials are not."""

import unittest
from scripts.validate_package import README_ART, ROOT, validate_member


class ReleaseBoundaryTest(unittest.TestCase):
    def test_only_reviewed_artwork_can_ship_as_binary(self):
        illustration = (ROOT / README_ART).read_bytes()
        validate_member(README_ART, illustration)
        for name, data in ((README_ART, illustration + b'private metadata'),
                           (README_ART, b'replaced with a text file'),
                           ('docs/assets/other.webp', illustration)):
            with self.subTest(name=name, size=len(data)), self.assertRaises(ValueError):
                validate_member(name, data)

    def test_plugin_metadata_and_skill_resources_are_releasable(self):
        for name in ('.agents/plugins/marketplace.json', '.codex-plugin/plugin.json',
                     'skills/kindle-scribe/references/library.md', 'vendor/copymanga/LICENSE'):
            validate_member(name,b'public source')

    def test_private_runtime_paths_and_books_are_rejected(self):
        for name in ('reading/state.json','.tools/session.json','recovery/book.mobi',
                     '.preview/report.json','library/metadata.db','ready/book.pdf','plugins/old-plugin.json'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_member(name,b'data')

    def test_credential_material_is_rejected_even_in_a_code_file(self):
        token='ghp_'+'a'*32
        with self.assertRaises(ValueError):
            validate_member('kindle_example.py',token.encode())


if __name__=='__main__':
    unittest.main()
