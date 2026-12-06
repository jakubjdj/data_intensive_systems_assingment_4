"""Single-process coordinator and durable, at-least-once outbox courier."""
import copy
import threading
import time
import uuid

from app.domain import Conflict, apply_changes
from app.store import now


class Ledger:
    def __init__(self, stores):
        self.stores = stores
        self.lock = threading.RLock()
        self.paused = False
        self.errors = {}
        self.stop = threading.Event()

    def logs(self, key=None):
        rows, errors = [], {}
        for source in ('sql', 'mongo'):
            try:
                rows.extend(self.stores.events(source, key=key, limit=200))
            except Exception as exc:
                errors[source] = str(exc).splitlines()[0][:180]
        rows.sort(key=lambda r: r['created_at'], reverse=True)
        # Snapshot is internal delivery data; field-level differences remain visible.
        return [{k: v for k, v in e.items() if k != 'record'} for e in rows[:200]], errors

    def edit(self, source, key, version, changes):
        with self.lock:
            current = self.stores.get(source, key)
            if not current:
                raise KeyError(key)
            if current['version'] != version:
                raise Conflict('This copy has changed. Reload the record before saving.')
            if current['storage_group'] == 'both':
                # Check both durable outboxes and copies before admitting the next edit.
                # Fail closed if either archive is unavailable. This prevents divergent edits.
                for archive in ('sql', 'mongo'):
                    if self.stores.events(archive, pending_only=True, key=key, limit=1):
                        raise Conflict('This transaction has an undelivered edit. Synchronize it first.')
                other = self.stores.get('mongo' if source == 'sql' else 'sql', key)
                if not other or other['version'] != version or other['data'] != current['data']:
                    raise Conflict('The two copies differ. Resolve synchronization before editing.')
            data, differences = apply_changes(current['data'], changes)
            stamp = now()
            record = dict(current, data=data, version=version + 1, updated_at=stamp)
            destination = ('mongo' if source == 'sql' else 'sql') if current['storage_group'] == 'both' else None
            event = {'id': str(uuid.uuid4()), 'transaction_id': key, 'source': source,
                'destination': destination, 'base_version': version, 'version': version + 1,
                'changes': differences, 'created_at': stamp, 'updated_at': stamp,
                'status': 'pending' if destination else 'local', 'attempts': 0,
                'next_attempt': 0, 'error': None, 'record': record,
                'history': [{'at': stamp, 'message': f'{source.upper()} saved version {version + 1}.'},
                            {'at': stamp, 'message': f'Queued for {destination.upper()}.' if destination
                             else 'Local-only record; no replication required.'}]}
            self.stores.save(source, record, event, version)
            return record, {k: v for k, v in event.items() if k != 'record'}

    def tick(self, force=False):
        with self.lock:
            if self.paused:
                return
            for source in ('sql', 'mongo'):
                try:
                    events = self.stores.events(source, pending_only=True, limit=500)
                    self.errors.pop(source, None)
                except Exception as exc:
                    self.errors[source] = str(exc).splitlines()[0][:180]
                    continue
                for original in reversed(events):
                    if not force and original.get('next_attempt', 0) > time.time():
                        continue
                    event = copy.deepcopy(original)
                    event['attempts'] += 1
                    stamp = now()
                    event['history'].append({'at': stamp,
                        'message': f'Delivery attempt {event["attempts"]} to {event["destination"].upper()}.'})
                    try:
                        self.stores.deliver(event['destination'], event['record'], event['base_version'])
                        event['status'], event['error'] = 'synced', None
                        event['history'].append({'at': now(), 'message':
                            f'{event["destination"].upper()} confirmed version {event["version"]}. Both archives agree.'})
                    except Exception as exc:
                        event['status'] = 'failed'
                        event['error'] = str(exc).splitlines()[0][:300]
                        event['next_attempt'] = time.time() + min(60, 2 ** min(event['attempts'], 6))
                        event['history'].append({'at': now(), 'message': 'Delivery failed: ' + event['error']})
                    event['updated_at'] = now()
                    # Bound repeated retry history while preserving the original save/queue.
                    if len(event['history']) > 102:
                        event['history'] = event['history'][:2] + event['history'][-100:]
                    try:
                        self.stores.update_event(source, event)
                    except Exception as exc:
                        self.errors[source] = str(exc).splitlines()[0][:180]
                        # Destination may already have committed; next attempt is idempotent.

    def run(self):
        while not self.stop.wait(2):
            try:
                self.tick()
            except Exception as exc:
                self.errors['worker'] = str(exc)[:180]
