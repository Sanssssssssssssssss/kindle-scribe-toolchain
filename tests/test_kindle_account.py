"""UK response shape and safe recovery from an uncertain collection write."""

import json
import unittest
from unittest.mock import patch

from kindletool.library.amazon import AmazonAccount
from kindletool.library.tags import account_plan, apply_account_plan


class AccountFixture:
    def __init__(self):
        self.books = [dict(asin=f'BOOK{i:06d}', title=f'试验书 {i}', collectionList=[], collectionCount=0)
                      for i in range(57)]
        self.books[38].update(collectionList=[{'collectionId': 'c1', 'collectionName': '别的收藏夹'}], collectionCount=1)
        self.books[39].pop('collectionList')
        self.books[39].pop('collectionCount')
        self.collections = [{'name': '别的收藏夹', 'collectionId': 'c1'}]
        self.posts = []

    def evaluate(self, script, request):
        form = request['form']
        if 'activity' in form:
            kind = form['activity']
            params = json.loads(form['activityInput'])
        else:
            (kind, params), = json.loads(form['data'])['param'].items()
        if kind == 'GetContentOwnershipData':
            books = self.books if params['contentType'] == 'KindlePDoc' else []
            start = params['fetchCriteria']['startIndex']
            size = params['fetchCriteria']['batchSize']
            payload = {'items': books[start:start + size], 'hasMoreItems': False,
                       'numberOfItems': len(books), 'success': False}
        elif kind == 'GetCollections':
            rows = self.collections if self.posts else self.collections[:1]
            payload = {'items': rows, 'numberOfItems': len(rows), 'success': True}
        elif kind == 'CreateCollection':
            self.collections.append({'name': params['collectionName'], 'collectionId': 'c2'})
            payload = {'newCollectionItem': self.collections[-1], 'success': True}
        elif kind == 'AddContentToCollection':
            ids = [row['asin'] for row in params['contentList']]
            self.posts.append(ids)
            for book in self.books:
                if book['asin'] in ids:
                    book['collectionList'] = [{'collectionId': 'c2', 'collectionName': '要归类的系列'}]
                    book['collectionCount'] = 1
            if len(self.posts) == 1:
                return {'status': 503, 'body': ''}
            payload = {'success': True}
        else:
            raise AssertionError(f'Method not expected in fixture: {kind}')
        return {'status': 200, 'body': json.dumps({kind: payload})}


class KindleAccountTest(unittest.TestCase):
    def test_local_only_members_allow_empty_ownership_pages(self):
        starts = []

        class LocalOnlyAccount(AmazonAccount):
            def call(self, activity, parameters, *, collection=False):
                start = parameters['startIndex']
                starts.append(start)
                return {'numberOfItems': 125, 'items': [], 'hasMoreItems': start < 100}

        account = LocalOnlyAccount(None, 'https://www.amazon.co.uk')
        content = account.collection_content('local-only')
        self.assertEqual(content, {'member_count': 125, 'items': []})
        self.assertEqual(starts, [0, 50, 100])

    def test_local_document_associations_survive_a_silent_bulk_response(self):
        members = set()

        class LocalCollectionAccount(AmazonAccount):
            def call(self, activity, parameters, *, collection=False):
                content = parameters['contentList']
                if len(content) == 1 and len(parameters['categoryList']) == 1:
                    members.add(content[0]['asin'])
                return {'success': True}

        account = LocalCollectionAccount(None, 'https://www.amazon.co.uk')
        documents = ['local-document-one', 'local-document-two', 'local-document-three']
        with patch('kindletool.library.amazon.sleep'):
            account.add_local_books('collection', documents)
        self.assertEqual(members, set(documents))

    def test_partial_write_is_confirmed_and_remainder_resumes(self):
        fixture = AccountFixture()
        account = AmazonAccount(fixture, 'https://www.amazon.co.uk')
        row_ids = list(range(36)) + [55, 38, 39]
        catalog = {'collections': {'要归类的系列': [
            {'path': f'documents/{i}.pdf', 'title': f'试验书 {i}', 'amazon_id': fixture.books[i]['asin']}
            for i in row_ids]}, 'standalone': []}
        snapshot = account.snapshot()
        self.assertEqual(len(snapshot['items']), 57)
        report, plan = account_plan(catalog, snapshot, 'session-a', 0)
        self.assertEqual(report['counts'], {'confirmed_untagged_with_series': 37, 'already_tagged': 1,
                                             'membership_missing': 1})
        with self.assertRaises(ValueError):
            apply_account_plan(account, 'session-b', plan)
        first = apply_account_plan(account, 'session-a', plan)
        self.assertEqual(len(first['confirmed']), 25)
        self.assertEqual(len(first['not_run']), 12)
        self.assertEqual(first['unverified'], [])
        second = apply_account_plan(account, 'session-a', plan)
        self.assertEqual(len(second['already_tagged']), 25)
        self.assertEqual(len(second['confirmed']), 12)
        self.assertEqual(second['not_run'], [])
        self.assertEqual(len(fixture.posts), 2)
        self.assertEqual(fixture.books[38]['collectionList'][0]['collectionId'], 'c1')
        self.assertNotIn('collectionList', fixture.books[39])
