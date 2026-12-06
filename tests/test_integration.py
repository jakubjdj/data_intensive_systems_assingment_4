"""Run explicitly inside Compose against the real, initialized local databases."""
import unittest
from pathlib import Path
import httpx

from app.domain import load_csv
from app.service import Ledger
from app.store import Stores


class LiveDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = httpx.Client(base_url='http://127.0.0.1:8000', timeout=20)
        cls.previously_paused = cls.http.get('/api/status').json()['paused']
        cls.http.post('/api/courier', json={'paused': True}).raise_for_status()
        cls.stores = Stores()
        fields, _ = load_csv(Path(__file__).resolve().parent.parent / 'Sales_transactions_2022_2025.csv')
        cls.stores.fields = fields
        if not cls.stores.metadata():
            raise RuntimeError('Start the app and wait for initial CSV import before testing')
        cls.ledger = Ledger(cls.stores)

    @classmethod
    def tearDownClass(cls):
        cls.http.post('/api/courier', json={'paused': cls.previously_paused}).raise_for_status()
        cls.http.close()
        cls.stores.client.close()

    def test_exact_placement_counts(self):
        self.assertEqual(self.stores.counts(), {'sql': 12000, 'mongo': 12000,
            'sql_only': 6000, 'mongo_only': 6000, 'shared': 6000})

    def test_bidirectional_atomic_edit_and_delivery(self):
        key = self.stores.search('sql', group='both')[0]['id']
        for source, target in [('sql', 'mongo'), ('mongo', 'sql')]:
            original = self.stores.get(source, key)
            previous = original['data']['Order_Status']
            replacement = 'Processing' if previous != 'Processing' else 'Completed'
            try:
                _, event = self.ledger.edit(source, key, original['version'], {'Order_Status': replacement})
                self.assertEqual(event['status'], 'pending')
                self.assertNotEqual(self.stores.get(source, key)['version'], self.stores.get(target, key)['version'])
                self.ledger.tick(force=True)
                self.assertEqual(self.stores.get(source, key)['data'], self.stores.get(target, key)['data'])
                event = next(e for e in self.stores.events(source, key=key) if e['id'] == event['id'])
                self.assertEqual(event['status'], 'synced')
                # Repeated delivery is an acknowledged no-op.
                self.stores.deliver(target, event['record'], event['base_version'])
            finally:
                current = self.stores.get(source, key)
                if current['data']['Order_Status'] != previous:
                    self.ledger.tick(force=True)
                    self.ledger.edit(source, key, current['version'], {'Order_Status': previous})
                    self.ledger.tick(force=True)

    def test_local_edit_stays_local(self):
        original = self.stores.search('sql', group='sql')[0]
        previous = original['data']['Order_Status']
        try:
            _, event = self.ledger.edit('sql', original['id'], original['version'],
                                      {'Order_Status': 'Integration test'})
            self.assertEqual(event['status'], 'local')
            self.ledger.tick(force=True)
            self.assertIsNone(self.stores.get('mongo', original['id']))
        finally:
            current = self.stores.get('sql', original['id'])
            if current['data']['Order_Status'] != previous:
                self.ledger.edit('sql', original['id'], current['version'], {'Order_Status': previous})

    def test_search_copy_identity_and_literal_input(self):
        key = self.stores.search('sql', group='both')[0]['id']
        sql_rows = self.stores.search('sql', q=key)
        mongo_rows = self.stores.search('mongo', q=key)
        self.assertEqual({r['id'] for r in sql_rows + mongo_rows}, {key})
        self.assertEqual(len(sql_rows + mongo_rows), 2)
        self.assertEqual(self.stores.search('sql', q="' OR 1=1 --"), [])
        self.assertEqual(self.stores.search('mongo', q='.*'), [])


if __name__ == '__main__':
    unittest.main()
