"""Local Docker fault test: real outage, durable event across app restart, recovery."""
import json
import subprocess
import time
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent.parent
client = httpx.Client(base_url='http://127.0.0.1:8000', timeout=30)


def compose(*args):
    subprocess.run(['docker', 'compose', *args], cwd=ROOT, check=True, capture_output=True, text=True)


def wait_ready():
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            state = client.get('/api/status').json()
            if state['ready'] and all(db['online'] for db in state['databases'].values()):
                return
        except (httpx.HTTPError, KeyError):
            pass
        time.sleep(1)
    raise AssertionError('Archives did not recover within 60 seconds')


row = client.get('/api/records', params={'group': 'both', 'size': 1}).json()['records'][0]
key, previous = row['id'], row['data']['Order_Status']
prior_pause = client.get('/api/status').json()['paused']
event_id = None
try:
    client.post('/api/courier', json={'paused': True}).raise_for_status()
    saved = client.patch('/api/records/' + key + '/sql', json={'version': row['version'],
        'changes': {'Order_Status': 'Outage demonstration'}})
    saved.raise_for_status()
    event_id = saved.json()['event']['id']
    compose('stop', 'mongo')
    client.post('/api/courier', json={'paused': False}).raise_for_status()
    client.post('/api/courier/retry').raise_for_status()
    failed = next(e for e in client.get('/api/events', params={'key': key}).json()['events']
                  if e['id'] == event_id)
    assert failed['status'] == 'failed', failed
    assert failed['attempts'] >= 1
    compose('start', 'mongo')
    compose('restart', 'app')
    wait_ready()
    client.post('/api/courier/retry').raise_for_status()
    recovered = next(e for e in client.get('/api/events', params={'key': key}).json()['events']
                     if e['id'] == event_id)
    assert recovered['status'] == 'synced', recovered
    assert any('failed' in h['message'].lower() for h in recovered['history'])
    assert client.get('/api/records/' + key).json()['copies_match']
    print(json.dumps({'transaction': key, 'outage': 'logged', 'event_after_restart': 'retained',
                      'recovery': 'synced', 'delivery_attempts': recovered['attempts']}))
finally:
    compose('start', 'mongo')
    wait_ready()
    client.post('/api/courier', json={'paused': False}).raise_for_status()
    client.post('/api/courier/retry').raise_for_status()
    current = client.get('/api/records/' + key).json()['copies']['sql']
    if current['data']['Order_Status'] != previous:
        client.patch('/api/records/' + key + '/sql', json={'version': current['version'],
                     'changes': {'Order_Status': previous}}).raise_for_status()
        client.post('/api/courier/retry').raise_for_status()
    client.post('/api/courier', json={'paused': prior_pause}).raise_for_status()
    client.close()
