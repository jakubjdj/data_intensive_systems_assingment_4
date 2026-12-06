"""Read-only HTTP tests against the live, imported assignment database."""
import json
import unittest
import httpx


class LiveQueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = httpx.Client(base_url='http://127.0.0.1:8000', timeout=30)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def records(self, **params):
        response = self.client.get('/api/records', params=params)
        response.raise_for_status()
        return response.json()

    def test_every_csv_and_metadata_attribute_can_be_filtered(self):
        schema = self.client.get('/api/schema').json()
        row = self.records(group='both', size=1)['records'][0]
        for field in schema['query_fields']:
            key = field['key']
            if key == 'found_in':
                value = ', '.join(sorted(row['found_in']))
            else:
                value = row.get(key) if key in ('storage_group', 'version', 'updated_at') else row['data'][key]
            condition = {'field': key, 'operator': 'is_empty' if value is None else 'eq', 'value': value}
            with self.subTest(field=key):
                result = self.records(q=row['id'], filters=json.dumps([condition]))
                self.assertEqual(result['total'], 1)
                self.assertEqual(result['records'][0]['id'], row['id'])

    def test_sorting_precedes_pagination_and_matches_across_databases(self):
        pages = [self.records(sort_by='Profit', sort_dir='desc', size=20, page=page)
                 for page in (1, 2)]
        records = pages[0]['records'] + pages[1]['records']
        profits = [r['data']['Profit'] for r in records]
        self.assertEqual(profits, sorted(profits, reverse=True))
        self.assertEqual(len({r['id'] for r in records}), 40)
        top_sql = self.records(source='sql', sort_by='Profit', sort_dir='desc', size=1)['records'][0]
        top_mongo = self.records(source='mongo', sort_by='Profit', sort_dir='desc', size=1)['records'][0]
        self.assertEqual(profits[0], max(top_sql['data']['Profit'], top_mongo['data']['Profit']))

    def test_compound_filters_work_for_each_database(self):
        conditions = [{'field': 'Profit', 'operator': 'gt', 'value': 100},
                      {'field': 'Quantity', 'operator': 'gte', 'value': 2},
                      {'field': 'Return_Reason', 'operator': 'is_empty'}]
        for source in ('all', 'sql', 'mongo'):
            with self.subTest(source=source):
                result = self.records(source=source, filters=json.dumps(conditions), sort_by='Quantity')
                self.assertTrue(result['records'])
                for row in result['records']:
                    self.assertGreater(row['data']['Profit'], 100)
                    self.assertGreaterEqual(row['data']['Quantity'], 2)
                    self.assertIsNone(row['data']['Return_Reason'])

    def test_invalid_queries_return_422_without_touching_data(self):
        for params in [{'sort_by': 'unknown'}, {'filters': 'bad JSON'},
                       {'filters': json.dumps([{'field': 'Profit', 'operator': 'eq', 'value': 'NaN'}])}]:
            self.assertEqual(self.client.get('/api/records', params=params).status_code, 422)


if __name__ == '__main__':
    unittest.main()
