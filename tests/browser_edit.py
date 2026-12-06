"""Exercise the complete edit UI and real API; restore values, retaining its audit trail."""
import json
from pathlib import Path
import httpx
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parent.parent
artifacts = ROOT / 'artifacts'
artifacts.mkdir(exist_ok=True)
client = httpx.Client(base_url='http://127.0.0.1:8000', timeout=20)
row = client.get('/api/records', params={'group': 'both', 'size': 1}).json()['records'][0]
key = row['id']
previous = row['data']['Order_Status']
replacement = 'Tavern browser check' if previous != 'Tavern browser check' else 'Completed'
previously_paused = client.get('/api/status').json()['paused']
errors = []

try:
    client.post('/api/courier', json={'paused': True}).raise_for_status()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page(viewport={'width': 1512, 'height': 1100})
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://127.0.0.1:8000', wait_until='networkidle')
        page.get_by_role('searchbox').fill(key)
        page.get_by_role('button', name='Inspect ' + key, exact=True).click()
        expect(page.get_by_text('Both archives agree', exact=True)).to_be_visible()
        page.locator('[data-json="mongo"]').click()
        expect(page.locator('#raw-mongo')).to_contain_text('"_id"')
        page.locator('[data-edit="sql"]').click()
        page.get_by_label('Order Status', exact=True).fill(replacement)
        page.get_by_role('button', name='Save amendment & queue delivery').click()
        expect(page.get_by_text('Amendment awaiting delivery', exact=True)).to_be_visible()
        detail = client.get('/api/records/' + key).json()
        assert detail['copies']['sql']['data']['Order_Status'] == replacement
        assert detail['copies']['mongo']['data']['Order_Status'] == previous
        page.screenshot(path=str(artifacts / 'inspector-pending.png'), full_page=True)
        page.get_by_role('button', name='Close inspector').click()
        page.get_by_role('button', name='Courier’s log').click()
        page.get_by_role('button', name='Resume courier').click()
        page.get_by_role('button', name='Retry deliveries').click()
        expect(page.get_by_role('button', name='Retry deliveries')).to_be_enabled(timeout=15000)
        expect(page.locator('#event-list .event-card').first).to_contain_text('Synced')
        detail = client.get('/api/records/' + key).json()
        assert detail['copies_match']
        assert detail['copies']['mongo']['data']['Order_Status'] == replacement
        page.locator('#event-list .event-card').first.locator('summary').click()
        page.screenshot(path=str(artifacts / 'courier-synced.png'), full_page=True)
        assert not errors, errors
        browser.close()
        print(json.dumps({'transaction': key, 'sql_edit': 'saved', 'mongo_delivery': 'confirmed',
                          'javascript_errors': errors}))
finally:
    # Resume and settle any pending event before restoring the original value.
    client.post('/api/courier', json={'paused': False}).raise_for_status()
    client.post('/api/courier/retry').raise_for_status()
    current = client.get('/api/records/' + key).json()['copies']['sql']
    if current['data']['Order_Status'] != previous:
        client.patch('/api/records/' + key + '/sql', json={'version': current['version'],
                     'changes': {'Order_Status': previous}}).raise_for_status()
        client.post('/api/courier/retry').raise_for_status()
    client.post('/api/courier', json={'paused': previously_paused}).raise_for_status()
    client.close()
