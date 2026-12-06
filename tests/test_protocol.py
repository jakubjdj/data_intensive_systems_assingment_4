"""Protocol tests use a deliberately small in-memory storage boundary, not fake production DBs."""
import copy
import unittest
from collections import Counter
from pathlib import Path

from app.domain import Conflict, apply_changes, load_csv, partition
from app.service import Ledger


class MemoryStores:
    def __init__(self):
        record = {'id': 'T1', 'data': {'Transaction_ID': 'T1', 'Quantity': 2,
            'Unit_Price': 10, 'Discount_Percentage': 0, 'Sales_Amount': 20,
            'Cost_Amount': 12, 'Profit': 8, 'Order_Year': 2024, 'Order_Date': '2024-01-01',
            'Order_Status': 'Completed'}, 'version': 1, 'storage_group': 'both',
            'updated_at': '2024-01-01T00:00:00+00:00'}
        self.records = {s: {'T1': dict(copy.deepcopy(record), source=s)} for s in ('sql', 'mongo')}
        self.outbox = {'sql': [], 'mongo': []}
        self.offline = set()
        self.fail_ack = False
        self.deliveries = 0

    def check(self, source):
        if source in self.offline:
            raise ConnectionError(source + ' offline')

    def get(self, source, key):
        self.check(source)
        return copy.deepcopy(self.records[source].get(key))

    def events(self, source, pending_only=False, key=None, limit=100):
        self.check(source)
        return copy.deepcopy([e for e in self.outbox[source]
            if (not key or e['transaction_id'] == key) and
            (not pending_only or e['status'] in ('pending', 'failed'))][:limit])

    def save(self, source, record, event, expected_version):
        self.check(source)
        if self.records[source][record['id']]['version'] != expected_version:
            raise Conflict('stale')
        self.records[source][record['id']] = copy.deepcopy(record)
        self.outbox[source].append(copy.deepcopy(event))

    def deliver(self, destination, record, base_version):
        self.check(destination)
        current = self.records[destination][record['id']]
        if current['version'] == record['version'] and current['data'] == record['data']:
            return
        if current['version'] != base_version:
            raise Conflict('destination diverged')
        self.records[destination][record['id']] = dict(copy.deepcopy(record), source=destination)
        self.deliveries += 1

    def update_event(self, source, event):
        if self.fail_ack:
            self.fail_ack = False
            raise ConnectionError('acknowledgement lost')
        for i, existing in enumerate(self.outbox[source]):
            if existing['id'] == event['id']:
                self.outbox[source][i] = copy.deepcopy(event)


class DomainTests(unittest.TestCase):
    def test_real_csv_partition_is_balanced_and_repeatable(self):
        _, rows = load_csv(Path(__file__).resolve().parent.parent / 'Sales_transactions_2022_2025.csv')
        placed = partition(rows)
        self.assertEqual(len(rows), 18045)
        self.assertEqual(len(placed), 18000)
        self.assertEqual(Counter(g for _, g in placed), {'sql': 6000, 'mongo': 6000, 'both': 6000})
        self.assertEqual([(r['Transaction_ID'], g) for r, g in placed],
                         [(r['Transaction_ID'], g) for r, g in partition(rows)])

    def test_financial_calculation(self):
        data = MemoryStores().records['sql']['T1']['data']
        updated, diff = apply_changes(data, {'Quantity': 3, 'Discount_Percentage': 10})
        self.assertEqual(updated['Sales_Amount'], 27)
        self.assertEqual(updated['Profit'], 15)
        self.assertIn('Profit', diff)

    def test_invalid_changes(self):
        data = MemoryStores().records['sql']['T1']['data']
        for changes in [{'Quantity': -1}, {'Quantity': 1.5}, {'Unit_Price': float('nan')},
                        {'Discount_Percentage': 101}, {'Transaction_ID': 'new'},
                        {'Profit': 123}, {'no_such_field': 1}, {'Quantity': 2}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                apply_changes(data, changes)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.stores = MemoryStores()
        self.ledger = Ledger(self.stores)

    def test_bidirectional_delivery_and_audit(self):
        for source, target in [('sql', 'mongo'), ('mongo', 'sql')]:
            version = self.stores.get(source, 'T1')['version']
            self.ledger.edit(source, 'T1', version, {'Quantity': version + 2})
            self.assertEqual(self.stores.outbox[source][-1]['status'], 'pending')
            self.ledger.tick(force=True)
            self.assertEqual(self.stores.get(source, 'T1')['data'], self.stores.get(target, 'T1')['data'])
            self.assertEqual(self.stores.outbox[source][-1]['status'], 'synced')
            self.assertIn('Quantity', self.stores.outbox[source][-1]['changes'])

    def test_failed_delivery_survives_coordinator_restart(self):
        self.ledger.edit('sql', 'T1', 1, {'Quantity': 3})
        self.stores.offline.add('mongo')
        self.ledger.tick(force=True)
        self.assertEqual(self.stores.outbox['sql'][0]['status'], 'failed')
        restarted = Ledger(self.stores)
        self.stores.offline.clear()
        restarted.tick(force=True)
        self.assertEqual(self.stores.outbox['sql'][0]['status'], 'synced')
        self.assertEqual(self.stores.get('mongo', 'T1')['version'], 2)

    def test_ack_loss_replays_idempotently(self):
        self.ledger.edit('mongo', 'T1', 1, {'Quantity': 3})
        self.stores.fail_ack = True
        self.ledger.tick(force=True)
        self.assertEqual(self.stores.outbox['mongo'][0]['status'], 'pending')
        self.ledger.tick(force=True)
        self.assertEqual(self.stores.deliveries, 1)
        self.assertEqual(self.stores.outbox['mongo'][0]['status'], 'synced')

    def test_stale_pending_and_conflicting_edits_are_rejected(self):
        self.ledger.edit('sql', 'T1', 1, {'Quantity': 3})
        with self.assertRaises(Conflict):
            self.ledger.edit('sql', 'T1', 1, {'Quantity': 4})
        with self.assertRaises(Conflict):
            self.ledger.edit('mongo', 'T1', 1, {'Quantity': 4})
        self.stores.records['mongo']['T1']['version'] = 7
        self.ledger.tick(force=True)
        self.assertEqual(self.stores.outbox['sql'][0]['status'], 'failed')
        self.assertEqual(self.stores.get('mongo', 'T1')['version'], 7)

    def test_local_only_does_not_replicate(self):
        self.stores.records['sql']['T1']['storage_group'] = 'sql'
        self.stores.records['mongo'].clear()
        self.stores.offline.add('mongo')
        self.ledger.edit('sql', 'T1', 1, {'Quantity': 3})
        self.ledger.tick(force=True)
        self.assertEqual(self.stores.outbox['sql'][0]['status'], 'local')
        self.assertEqual(self.stores.deliveries, 0)

    def test_pause_defers_delivery(self):
        self.ledger.paused = True
        self.ledger.edit('sql', 'T1', 1, {'Quantity': 3})
        self.ledger.tick(force=True)
        self.assertEqual(self.stores.get('mongo', 'T1')['version'], 1)
        self.ledger.paused = False
        self.ledger.tick(force=True)
        self.assertEqual(self.stores.get('mongo', 'T1')['version'], 2)


if __name__ == '__main__':
    unittest.main()
