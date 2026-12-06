"""Read-only browser test for filters, column arrangement, sort order and persistence."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parent.parent
artifacts = ROOT / 'artifacts'
artifacts.mkdir(exist_ok=True)
errors = []


def wait_query(page, action):
    with page.expect_response(lambda response: '/api/records?' in response.url) as received:
        action()
    response = received.value
    assert response.status == 200, response.text()
    result = response.json()
    if result['records']:
        expect(page.locator('#records-body tr').first.locator('[data-column="Transaction_ID"]')).to_have_text(result['records'][0]['id'])
    return result


with sync_playwright() as p:
    browser = p.chromium.launch(channel='chrome', headless=True)
    page = browser.new_page(viewport={'width': 1512, 'height': 1100})
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto('http://127.0.0.1:8000', wait_until='networkidle')
    page.get_by_role('button', name='Columns', exact=True).click()
    expect(page.get_by_role('heading', name='Choose columns')).to_be_visible()
    page.get_by_label('Profit', exact=True).check()
    page.get_by_label('Payment Method', exact=True).check()
    page.get_by_label('Country', exact=True).check()
    page.get_by_role('button', name='Move Profit earlier', exact=True).click()
    page.get_by_role('button', name='Apply columns', exact=True).click()
    expect(page.locator('#records-head')).to_contain_text('Profit')
    expect(page.locator('#records-head')).to_contain_text('Payment Method')
    expected_order = ['Transaction_ID', 'Customer_Name', 'Product_Name', 'Sales_Amount',
                      'Profit', 'storage_group', 'Payment_Method', 'Country']
    assert page.evaluate('ui.columns') == expected_order

    page.locator('#attribute-filters > summary').click()
    page.get_by_role('button', name='Add condition', exact=True).click()
    page.get_by_label('Attribute for condition 1', exact=True).select_option('Country')
    page.get_by_label('Value for condition 1', exact=True).fill('united states')
    page.get_by_role('button', name='Add condition', exact=True).click()
    page.get_by_label('Attribute for condition 2', exact=True).select_option('Profit')
    page.get_by_label('Operator for condition 2', exact=True).select_option('gt')
    page.get_by_label('Value for condition 2', exact=True).fill('100')
    filtered = wait_query(page, lambda: page.get_by_role('button', name='Apply filters', exact=True).click())
    assert filtered['total'] > 0
    assert all(r['data']['Country'].casefold() == 'united states' and r['data']['Profit'] > 100
               for r in filtered['records'])

    wait_query(page, lambda: page.get_by_role('button', name='Sort by Profit', exact=True).click())
    descending = wait_query(page, lambda: page.get_by_role('button', name='Sort by Profit', exact=True).click())
    values = [r['data']['Profit'] for r in descending['records']]
    assert values == sorted(values, reverse=True)
    expect(page.get_by_role('button', name='Change sort direction')).to_have_text('Descending')
    page.screenshot(path=str(artifacts / 'ledger-query-desktop.png'), full_page=True, animations='disabled')

    for source in ('sql', 'mongo'):
        result = wait_query(page, lambda source=source: page.locator('[data-source="' + source + '"]').click())
        assert all(r['found_in'] == [source] for r in result['records'])
        assert all(r['data']['Profit'] > 100 for r in result['records'])

    page.reload(wait_until='networkidle')
    assert page.evaluate('ui.columns') == expected_order
    expect(page.get_by_role('button', name='Change sort direction')).to_have_text('Descending')
    expect(page.locator('#sort-field')).to_have_value('Profit')
    # Check the larger controls at narrow widths, including the open filter builder and dialog.
    page.set_viewport_size({'width': 390, 'height': 844})
    page.locator('#attribute-filters > summary').click()
    page.get_by_role('button', name='Add condition', exact=True).click()
    page.get_by_label('Attribute for condition 1', exact=True).select_option('Order_Date')
    page.get_by_label('Operator for condition 1', exact=True).select_option('between')
    page.get_by_label('Value for condition 1', exact=True).fill('2024-01-01')
    page.get_by_label('Upper bound for condition 1', exact=True).fill('2024-12-31')
    date_result = wait_query(page, lambda: page.get_by_role('button', name='Apply filters', exact=True).click())
    assert all('2024-01-01' <= r['data']['Order_Date'] <= '2024-12-31' for r in date_result['records'])
    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
    page.screenshot(path=str(artifacts / 'ledger-query-mobile.png'), full_page=True, animations='disabled')
    page.get_by_role('button', name='Columns', exact=True).click()
    expect(page.get_by_role('heading', name='Choose columns')).to_be_visible()
    assert page.locator('#columns-dialog').evaluate('(el) => el.scrollWidth <= el.clientWidth')
    page.get_by_role('button', name='Close columns', exact=True).click()
    wait_query(page, lambda: page.get_by_role('button', name='Clear conditions', exact=True).click())
    assert not errors, errors
    print(json.dumps({'columns': 'added, reordered, persisted', 'compound_filters': 'passed',
                      'numeric_sort': 'passed', 'date_range': 'passed', 'sources': 'both verified',
                      'mobile_overflow': False, 'javascript_errors': errors}))
    browser.close()
