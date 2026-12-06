import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.domain import Conflict, IMMUTABLE, load_csv, partition
from app.service import Ledger
from app.store import Stores
from app.query import query_fields, parse_filters, filter_and_sort

ROOT = Path(__file__).resolve().parent.parent
stores = Stores()
ledger = Ledger(stores)
state = {'ready': False, 'error': None}
log = logging.getLogger('uvicorn.error')


def initialize():
    while not ledger.stop.is_set():
        try:
            fields, rows = load_csv(ROOT / 'Sales_transactions_2022_2025.csv')
            stores.setup(fields)
            placed = partition(rows)
            report = {'csv_rows': len(rows), 'unique_transactions': len(placed),
                      'duplicates_skipped': len(rows) - len(placed),
                      'duplicate_policy': 'First CSV occurrence per Transaction_ID wins.',
                      'groups': {g: sum(group == g for _, group in placed) for g in ('sql', 'mongo', 'both')}}
            stores.seed(placed, report)
            state.update(ready=True, error=None)
            log.info('Ledger ready: %s', report)
            return
        except Exception as exc:
            state['error'] = str(exc).splitlines()[0][:250]
            log.warning('Waiting for archives: %s', state['error'])
            ledger.stop.wait(5)


@asynccontextmanager
async def lifespan(app):
    boot = threading.Thread(target=initialize, daemon=True)
    worker = threading.Thread(target=ledger.run, daemon=True)
    boot.start()
    worker.start()
    yield
    ledger.stop.set()
    boot.join(timeout=3)
    worker.join(timeout=3)
    stores.client.close()


app = FastAPI(title="The Merchant's Ledger", lifespan=lifespan)
app.mount('/static', StaticFiles(directory=ROOT / 'app' / 'static'), name='static')


@app.exception_handler(Conflict)
async def conflict_handler(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409, content={'detail': str(exc)})


@app.exception_handler(Exception)
async def unexpected_handler(request, exc):
    from fastapi.responses import JSONResponse
    log.exception('Archive operation failed')
    return JSONResponse(status_code=503, content={'detail': 'Archive unavailable. The edit or delivery '
        'could not be confirmed; refresh the record and inspect the Courier’s Log before retrying.'})


def ready():
    if not state['ready']:
        raise HTTPException(503, 'Archives are initializing. Check database connections below.')


@app.get('/')
def index():
    return FileResponse(ROOT / 'app' / 'static' / 'index.html')


@app.get('/api/status')
def status():
    health = stores.health()
    result = dict(state, databases=health, paused=ledger.paused, worker_errors=ledger.errors)
    if state['ready'] and all(h['online'] for h in health.values()):
        try:
            result.update(counts=stores.counts(), import_report=stores.metadata())
        except Exception as exc:
            result['error'] = str(exc).splitlines()[0][:180]
    return result


@app.get('/api/schema')
def schema():
    ready()
    return dict(stores.overview(), immutable=sorted(IMMUTABLE), fields=stores.fields,
                query_fields=query_fields(stores.fields))


@app.get('/api/records')
def records(source: Literal['all', 'sql', 'mongo'] = 'all', q: str = Query('', max_length=120),
            group: Literal['', 'sql', 'mongo', 'both'] = '',
            year: Literal['', '2022', '2023', '2024', '2025'] = '',
            category: str = Query('', max_length=80),
            filters: str = Query('[]', max_length=20000),
            sort_by: str = Query('Transaction_ID', max_length=80),
            sort_dir: Literal['asc', 'desc'] = 'asc',
            page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)):
    ready()
    try:
        conditions = parse_filters(filters, stores.fields)
        filter_and_sort([], conditions, sort_by, sort_dir, stores.fields)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    results, errors = {}, {}
    for archive in ('sql', 'mongo') if source == 'all' else (source,):
        try:
            for row in stores.search(archive, q, group, year, category):
                if row['id'] in results:
                    existing = results[row['id']]
                    existing['found_in'].append(archive)
                    if row['version'] > existing['version']:
                        row['found_in'] = existing['found_in']
                        results[row['id']] = row
                else:
                    results[row['id']] = dict(row, found_in=[archive])
        except Exception as exc:
            errors[archive] = str(exc).splitlines()[0][:180]
    rows = filter_and_sort(results.values(), conditions, sort_by, sort_dir, stores.fields)
    total = len(rows)
    return {'records': rows[(page - 1) * size:page * size], 'total': total, 'page': page,
            'size': size, 'errors': errors, 'partial': bool(errors)}


@app.get('/api/records/{key}')
def detail(key: str):
    ready()
    copies, errors = {}, {}
    for source in ('sql', 'mongo'):
        try:
            copies[source] = stores.get(source, key)
        except Exception as exc:
            copies[source] = None
            errors[source] = str(exc).splitlines()[0][:180]
    if not any(copies.values()) and not errors:
        raise HTTPException(404, 'Transaction not found')
    events, log_errors = ledger.logs(key)
    same = bool(copies['sql'] and copies['mongo'] and
        copies['sql']['data'] == copies['mongo']['data'] and
        copies['sql']['version'] == copies['mongo']['version'])
    return {'copies': copies, 'errors': errors, 'events': events,
            'log_errors': log_errors, 'copies_match': same}


class Edit(BaseModel):
    version: int = Field(ge=1)
    changes: dict = Field(min_length=1, max_length=36)


@app.patch('/api/records/{key}/{source}')
def edit(key: str, source: Literal['sql', 'mongo'], body: Edit):
    ready()
    try:
        record, event = ledger.edit(source, key, body.version, body.changes)
        return {'record': record, 'event': event}
    except KeyError:
        raise HTTPException(404, 'Transaction not found')
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc))


@app.get('/api/events')
def events(key: str | None = None):
    ready()
    rows, errors = ledger.logs(key)
    return {'events': rows, 'errors': errors, 'paused': ledger.paused}


class CourierControl(BaseModel):
    paused: bool


@app.post('/api/courier')
def control(body: CourierControl):
    with ledger.lock:
        ledger.paused = body.paused
    return {'paused': ledger.paused}


@app.post('/api/courier/retry')
def retry():
    ready()
    if ledger.paused:
        raise HTTPException(409, 'Resume the courier before retrying.')
    ledger.tick(force=True)
    return {'message': 'Delivery attempts completed. Inspect the Courier’s Log.'}
