import unittest

from kindletool.library.catalog import comic_order_key
from kindletool.comics.bundles import plan_series


class ComicOrderTests(unittest.TestCase):
    def test_volumes_precede_continuing_chapters(self):
        labels = ['話120-126', '卷09', '話109-119', '卷01']
        self.assertEqual(sorted(labels, key=comic_order_key), ['卷01', '卷09', '話109-119', '話120-126'])

    def test_numbered_fan_books_follow_main_chapters(self):
        labels = ['2_醬油老師的同人', '話011-020', '話001-010']
        self.assertEqual(sorted(labels, key=comic_order_key), ['話001-010', '話011-020', '2_醬油老師的同人'])

    def test_decimal_chapter_ranges_keep_their_sequence(self):
        labels = ['話080.1-080.2', '話073.1-080', '話009-012']
        self.assertEqual(sorted(labels, key=comic_order_key), ['話009-012', '話073.1-080', '話080.1-080.2'])

    def test_page_viewports_do_not_force_extra_volumes(self):
        sources = [{'label': f'卷{index:02d}', 'pages': 180, 'resource_bytes': 30_000_000,
                    'metadata': {'original-resolution': size, 'primary-writing-mode': 'horizontal-lr'},
                    'source': {'sha256': str(index)}, 'authors': ['Author'], 'language': 'zh'}
                   for index, size in enumerate(('1264x1680', '1072x1448', '1264x1680'), 1)]
        plans = plan_series('Comic', sources)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]['pages'], 540)
        self.assertEqual(plans[0]['title'], 'Comic - 01 卷01-03')


if __name__ == '__main__':
    unittest.main()
