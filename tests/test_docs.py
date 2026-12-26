"""Exercise offline link resolution in a clean folder without Git metadata."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.check_docs import TOP_LEVEL, check


class DocumentationTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'unpacked plugin'
        (self.root / 'docs').mkdir(parents=True)
        for name in TOP_LEVEL:
            (self.root / name).touch()
        self.write('README.en.md', '[中文](./README.md)')
        self.write('docs/使用 手册.md', '## Read PDF\n\n## Read PDF\n\n## 第 1 册\n')

    def write(self, name, text):
        (self.root / name).write_text(text, encoding='utf-8')

    def test_local_links_in_mixed_html_and_markdown(self):
        self.write('README.md', """<a href="./README.en.md">English</a>
![diagram](docs/image.webp)
[section](docs/使用%20手册.md#read-pdf-1)
[section](<docs/使用 手册.md#第-1-册>)
`[example](absent.md)`
````md
```sh
[example](missing)
```
<img src="absent.png">
````
""")
        (self.root / 'docs/image.webp').touch()
        self.assertEqual(check(self.root), [])

    def test_bad_links_are_localized_and_code_examples_cannot_supply_language_switch(self):
        self.write('README.md', """~~~md
[English](README.en.md)
~~~
<img src="docs/not-found.webp">
[heading](docs/使用%20手册.md#typo)
[case-sensitive](docs/使用%20手册.MD)
[outside](%2e%2e/outside.md)
""")
        (self.root.parent / 'outside.md').touch()
        errors = check(self.root)
        for line in (4, 5, 6, 7):
            self.assertTrue(any(f'README.md:{line}:' in row for row in errors), errors)
        self.assertTrue(any('language link' in row for row in errors), errors)
