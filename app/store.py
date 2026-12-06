"""Real PostgreSQL and MongoDB storage; atomic source edits and outbox writes."""
import copy
import os
import re
from datetime import datetime, timezone

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pymongo import MongoClient

from app.domain import NUMBERS, INTEGERS, Conflict


def now():
    return datetime.now(timezone.utc).isoformat()


class Stores:
    def __init__(self):
        self.dsn = os.getenv('SQL_DSN', 'postgresql://ledger@localhost:5432/tavern')
        self.client = MongoClient(os.getenv('MONGO_URI', 'mongodb://localhost:27017/?replicaSet=rs0'),
                                  serverSelectionTimeoutMS=2500, connectTimeoutMS=2500,
                                  socketTimeoutMS=5000, tz_aware=True)
        self.mongo = self.client.tavern
        self.fields = []

    def sql(self):
        return psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=3)

    def setup(self, fields):
        self.fields = fields
        columns = [sql.SQL('{} {}').format(sql.Identifier(f), sql.SQL(
            'BIGINT' if f in INTEGERS else 'DOUBLE PRECISION' if f in NUMBERS else 'TEXT'))
            for f in fields]
        with self.sql() as conn:
            conn.execute(sql.SQL('CREATE TABLE IF NOT EXISTS transactions ({}, '
                'storage_group TEXT NOT NULL CHECK (storage_group IN (\'sql\',\'both\')), '
                'version INTEGER NOT NULL, updated_at TEXT NOT NULL, '
                'PRIMARY KEY ("Transaction_ID"))').format(sql.SQL(',').join(columns)))
            conn.execute('CREATE TABLE IF NOT EXISTS events ('
                'id TEXT PRIMARY KEY, transaction_id TEXT NOT NULL, '
                'status TEXT NOT NULL, created_at TEXT NOT NULL, payload JSONB NOT NULL)')
            conn.execute('CREATE INDEX IF NOT EXISTS events_status ON events(status)')
            conn.execute('CREATE INDEX IF NOT EXISTS events_transaction ON events(transaction_id)')
            conn.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value JSONB NOT NULL)')
        self.mongo.transactions.create_index('data.Transaction_ID', unique=True)
        self.mongo.events.create_index('status')
        self.mongo.events.create_index('transaction_id')

    def health(self):
        result = {}
        for source in ('sql', 'mongo'):
            try:
                if source == 'sql':
                    with self.sql() as conn:
                        conn.execute('SELECT 1')
                else:
                    self.client.admin.command('ping')
                result[source] = {'online': True}
            except Exception as exc:
                result[source] = {'online': False, 'error': str(exc).splitlines()[0][:180]}
        return result

    def metadata(self):
        with self.sql() as conn:
            row = conn.execute("SELECT value FROM metadata WHERE key='import'").fetchone()
        return row['value'] if row else None

    def seed(self, placed, report):
        # Upserts make interrupted initial import safe to resume. Never reset later edits.
        if self.metadata():
            return
        stamp = now()
        columns = self.fields + ['storage_group', 'version', 'updated_at']
        query = sql.SQL('INSERT INTO transactions ({}) VALUES ({}) ON CONFLICT DO NOTHING').format(
            sql.SQL(',').join(map(sql.Identifier, columns)),
            sql.SQL(',').join(sql.Placeholder() for _ in columns))
        with self.sql() as conn:
            with conn.cursor() as cur:
                cur.executemany(query, [tuple(data.get(k) for k in self.fields) + (group, 1, stamp)
                                       for data, group in placed if group in ('sql', 'both')])
        from pymongo import UpdateOne
        batch = [UpdateOne({'_id': data['Transaction_ID']}, {'$setOnInsert': {
            'data': data, 'storage_group': group, 'version': 1, 'updated_at': stamp}}, upsert=True)
            for data, group in placed if group in ('mongo', 'both')]
        if batch:
            self.mongo.transactions.bulk_write(batch, ordered=False)
        with self.sql() as conn:
            conn.execute("INSERT INTO metadata VALUES ('import', %s) ON CONFLICT DO NOTHING", (Jsonb(report),))

    def _sql_record(self, row):
        if not row:
            return None
        return {'id': row['Transaction_ID'], 'data': {f: row[f] for f in self.fields},
                'storage_group': row['storage_group'], 'version': row['version'],
                'updated_at': row['updated_at'], 'source': 'sql'}

    @staticmethod
    def _mongo_record(row):
        if not row:
            return None
        return {'id': row['_id'], 'data': row['data'], 'storage_group': row['storage_group'],
                'version': row['version'], 'updated_at': row['updated_at'], 'source': 'mongo'}

    def get(self, source, key):
        if source == 'mongo':
            return self._mongo_record(self.mongo.transactions.find_one({'_id': key}))
        with self.sql() as conn:
            return self._sql_record(conn.execute('SELECT * FROM transactions WHERE "Transaction_ID"=%s',
                                                (key,)).fetchone())

    def search(self, source, q='', group='', year='', category=''):
        fields = ['Transaction_ID', 'Order_ID', 'Customer_Name', 'Product_Name', 'Country', 'City']
        if source == 'mongo':
            query = {}
            if q:
                query['$or'] = [{f'data.{f}': {'$regex': re.escape(q), '$options': 'i'}} for f in fields]
            if group:
                query['storage_group'] = group
            if year:
                query['data.Order_Year'] = int(year)
            if category:
                query['data.Product_Category'] = {'$regex': '^' + re.escape(category) + '$', '$options': 'i'}
            return [self._mongo_record(r) for r in self.mongo.transactions.find(query)]
        conditions, params = [], []
        if q:
            conditions.append(sql.SQL('({})').format(sql.SQL(' OR ').join(
                sql.SQL('{} ILIKE %s').format(sql.Identifier(f)) for f in fields)))
            literal = q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            params.extend(['%' + literal + '%'] * len(fields))
        for name, value in [('storage_group', group), ('Order_Year', int(year) if year else ''),
                            ('Product_Category', category)]:
            if value != '':
                conditions.append(sql.SQL('LOWER({})=LOWER(%s)' if name == 'Product_Category'
                                          else '{}=%s').format(sql.Identifier(name)))
                params.append(value)
        query = sql.SQL('SELECT * FROM transactions')
        if conditions:
            query += sql.SQL(' WHERE ') + sql.SQL(' AND ').join(conditions)
        with self.sql() as conn:
            return [self._sql_record(r) for r in conn.execute(query, params).fetchall()]

    def counts(self):
        with self.sql() as conn:
            groups = conn.execute('SELECT storage_group, count(*) AS n FROM transactions '
                                  'GROUP BY storage_group').fetchall()
        mongo = list(self.mongo.transactions.aggregate([
            {'$group': {'_id': '$storage_group', 'n': {'$sum': 1}}}]))
        return {'sql': sum(r['n'] for r in groups), 'mongo': sum(r['n'] for r in mongo),
                'sql_only': sum(r['n'] for r in groups if r['storage_group'] == 'sql'),
                'mongo_only': sum(r['n'] for r in mongo if r['_id'] == 'mongo'),
                'shared': sum(r['n'] for r in groups if r['storage_group'] == 'both')}

    def save(self, source, record, event, expected_version):
        if source == 'sql':
            with self.sql() as conn:
                values = [(k, record['data'][k]) for k in self.fields if k != 'Transaction_ID']
                sets = [sql.SQL('{}=%s').format(sql.Identifier(k)) for k, _ in values]
                query = sql.SQL('UPDATE transactions SET {}, version=%s, updated_at=%s '
                                'WHERE "Transaction_ID"=%s AND version=%s').format(sql.SQL(',').join(sets))
                result = conn.execute(query, [v for _, v in values] + [record['version'],
                                     record['updated_at'], record['id'], expected_version])
                if result.rowcount != 1:
                    raise Conflict('Record changed. Reload before editing.')
                conn.execute('INSERT INTO events VALUES (%s,%s,%s,%s,%s)',
                             (event['id'], record['id'], event['status'], event['created_at'], Jsonb(event)))
        else:
            # Source data and durable outbox event commit together in a Mongo transaction.
            with self.client.start_session() as session:
                with session.start_transaction():
                    result = self.mongo.transactions.update_one(
                        {'_id': record['id'], 'version': expected_version},
                        {'$set': {k: record[k] for k in ('data', 'version', 'updated_at')}}, session=session)
                    if result.modified_count != 1:
                        raise Conflict('Record changed. Reload before editing.')
                    self.mongo.events.insert_one(dict(event, _id=event['id']), session=session)

    def events(self, source, pending_only=False, key=None, limit=100):
        if source == 'mongo':
            query = {}
            if pending_only:
                query['status'] = {'$in': ['pending', 'failed']}
            if key:
                query['transaction_id'] = key
            rows = list(self.mongo.events.find(query, {'_id': 0}).sort('created_at', -1).limit(limit))
        else:
            clauses, values = [], []
            if pending_only:
                clauses.append("status IN ('pending','failed')")
            if key:
                clauses.append('transaction_id=%s')
                values.append(key)
            where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
            with self.sql() as conn:
                rows = [r['payload'] for r in conn.execute('SELECT payload FROM events' + where +
                    ' ORDER BY created_at DESC LIMIT %s', values + [limit]).fetchall()]
        return rows

    def update_event(self, source, event):
        if source == 'mongo':
            self.mongo.events.update_one({'_id': event['id']}, {'$set': copy.deepcopy(event)})
        else:
            with self.sql() as conn:
                conn.execute('UPDATE events SET status=%s, payload=%s WHERE id=%s',
                             (event['status'], Jsonb(event), event['id']))

    def deliver(self, destination, record, base_version):
        current = self.get(destination, record['id'])
        if not current:
            raise Conflict('Shared destination record is missing; manual investigation required')
        if current['version'] == record['version'] and current['data'] == record['data']:
            return  # Idempotent replay after destination success / acknowledgement failure.
        if current['version'] != base_version:
            raise Conflict('Destination version differs; refusing to overwrite newer data')
        if destination == 'mongo':
            result = self.mongo.transactions.update_one({'_id': record['id'], 'version': base_version},
                {'$set': {k: record[k] for k in ('data', 'version', 'updated_at')}})
            if result.modified_count != 1:
                raise Conflict('Destination changed during replication')
        else:
            values = [(k, record['data'][k]) for k in self.fields if k != 'Transaction_ID']
            with self.sql() as conn:
                result = conn.execute(sql.SQL('UPDATE transactions SET {},version=%s,updated_at=%s '
                    'WHERE "Transaction_ID"=%s AND version=%s').format(sql.SQL(',').join(
                        sql.SQL('{}=%s').format(sql.Identifier(k)) for k, _ in values)),
                    [v for _, v in values] + [record['version'], record['updated_at'], record['id'], base_version])
                if result.rowcount != 1:
                    raise Conflict('Destination changed during replication')

    def overview(self):
        return {'sql': {'engine': 'PostgreSQL', 'database': 'tavern',
            'tables': {'transactions': [{'name': f, 'type': 'BIGINT' if f in INTEGERS else
                'DOUBLE PRECISION' if f in NUMBERS else 'TEXT'} for f in self.fields] +
                [{'name': 'storage_group', 'type': 'TEXT'}, {'name': 'version', 'type': 'INTEGER'},
                 {'name': 'updated_at', 'type': 'TEXT'}],
                'events': [{'name': k, 'type': t} for k, t in [('id', 'TEXT'),
                    ('transaction_id', 'TEXT'), ('status', 'TEXT'), ('created_at', 'TEXT'), ('payload', 'JSONB')]],
                'metadata': [{'name': 'key', 'type': 'TEXT'}, {'name': 'value', 'type': 'JSONB'}]}},
            'mongo': {'engine': 'MongoDB', 'database': 'tavern', 'collections': {
                'transactions': ['_id (transaction ID)', 'data (all CSV fields)', 'storage_group',
                                 'version', 'updated_at'],
                'events': ['_id', 'transaction_id', 'source', 'destination', 'changes', 'record',
                           'status', 'attempts', 'history']}}}
