"""Local Chrome QA. Run with the app serving on port 8000."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
artifacts = ROOT / 'artifacts'
artifacts.mkdir(exist_ok=True)
errors = []

with sync_playwright() as p:
    browser = p.chromium.launch(channel='chrome', headless=True)
    page = browser.new_page(viewport={'width': 1512, 'height': 1100}, device_scale_factor=1)
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto('http://127.0.0.1:8000', wait_until='networkidle')
    page.get_by_role('heading', name='The transaction ledger.').wait_for()
    page.screenshot(path=str(artifacts / 'ledger-desktop.png'), full_page=True, animations='disabled')
    page.get_by_role('button', name='Examine archives').click()
    page.get_by_role('heading', name='Examine the archives.').wait_for()
    page.get_by_role('button', name='Courier’s log').click()
    page.get_by_role('heading', name='The courier’s log.').wait_for()
    page.get_by_role('button', name='Pause courier').click()
    page.get_by_role('button', name='Resume courier').wait_for()
    page.get_by_role('button', name='Resume courier').click()
    page.get_by_role('button', name='Pause courier').wait_for()
    page.get_by_role('button', name='Transaction ledger').click()
    page.set_viewport_size({'width': 390, 'height': 844})
    page.locator('#toast').evaluate('(el) => { el.hidden = true; }')
    page.screenshot(path=str(artifacts / 'ledger-mobile.png'), full_page=True, animations='disabled')
    overflow = page.evaluate('document.documentElement.scrollWidth > window.innerWidth')
    if overflow:
        print(page.evaluate("""Array.from(document.querySelectorAll('body *')).map(e => ({
            tag: e.tagName, cls: e.className, right: e.getBoundingClientRect().right,
            width: e.getBoundingClientRect().width,
            overflow: getComputedStyle(e).overflowX
        })).filter(e => e.right > 391)"""))
    assert not overflow, 'Mobile page overflows horizontally'
    assert not errors, errors
    print(json.dumps({'javascript_errors': errors, 'mobile_overflow': overflow,
                      'screenshots': ['artifacts/ledger-desktop.png', 'artifacts/ledger-mobile.png']}))
    browser.close()
