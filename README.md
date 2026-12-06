# The Merchant’s Ledger

A tavern-themed sales ledger for the SQL + NoSQL assignment. The app searches real PostgreSQL rows and MongoDB documents, edits either copy, and replicates shared amendments through a durable outbox. The databases are not simulated.

The interface is an open parchment ledger on a wooden table in an illustrated fantasy tavern, framed by coin sacks and a candle. Ribbon bookmarks switch between the ledger, database inspection, and courier log. `app/static/tavern.css` contains the scene and book styling; the original generated backdrop and its full prompt are in `app/static/assets/`.

## Run

Install and start **Docker Desktop with Linux containers**, then open PowerShell in this folder. Make sure `Sales_transactions_2022_2025.csv` is in the project root (place the assignment's provided CSV there if it is not included in your checkout). Create your local configuration:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set `POSTGRES_PASSWORD` to a unique password containing URL-safe characters (letters and numbers work). The real `.env` is ignored by Git. Then start the app:

```powershell
docker compose up --build -d
```

Open **http://localhost:8000**. Initial startup downloads images, creates database structures, and imports the CSV automatically. The screen reports progress and connection failures. The databases use named Docker volumes, so edits and logs survive restarts.

```powershell
docker compose logs -f app
docker compose down
```

`down` stops the project and keeps its data. Do not add `-v` unless you intend to delete the database volumes and start over.

Only the app is exposed on the host, bound to loopback. The database password is loaded from your ignored local `.env`, not stored in the repository. This is a local, single-user teaching project without authentication.

## What to try

1. Browse **All records**, **Royal Archive · SQL**, and **Guild Records · MongoDB**. Search by transaction ID, order ID, customer, product, country, or city. Filter by year, category, or storage group.
2. Select **Examine archives** to inspect SQL column types, MongoDB document structure, placement counts, and the CSV import report. The API explorer is at `/docs`.
3. Filter the ledger to **Shared in both**, then **Inspect** a transaction. Compare all fields side by side, including versions. **View raw record** displays a SQL row or a MongoDB document.
4. Choose **Amend this copy** on the SQL side, change an order status or quantity, and save. Observe the source version advance and the audit event enter **Pending delivery**. Within the next courier cycle, the MongoDB copy changes and the event becomes **Synced**.
5. Edit the MongoDB copy to demonstrate the reverse direction. Expand the log to see old/new values, the event ID, delivery attempts, and confirmation timestamps.
6. Edit an SQL-only or MongoDB-only entry. Its audit event says **Local edit**, and it stays in its assigned database.

### Filter, choose columns, and sort

- Expand **Filter any attribute**, then **Add condition**. Choose any of the 36 CSV fields, or storage group, version, updated timestamp, or the databases where the record was found. Text conditions ignore capitalization and support equals, contains, prefixes, suffixes, and exclusions. Numeric/date/time fields support comparisons and inclusive ranges. Every field supports **is empty** and **is not empty**. **Apply filters** combines all conditions with AND, along with the quick filters and search. **Clear conditions** removes the advanced conditions.
- Select **Columns** to add or remove displayed attributes. Use **Earlier** and **Later** to arrange selected columns. **Apply columns** saves the layout in this browser; this changes the list presentation, not the database schema. Horizontal scrolling keeps the book usable when many columns are selected.
- Select a column heading to sort it ascending; select it again for descending. **Order by** also offers every attribute, including columns currently hidden. Sorting is numeric for numbers, chronological for dates/times, and case-insensitive for text. Empty values appear last in either direction; transaction ID breaks ties. The selected sort order is remembered in this browser.
- Advanced filtering and sorting happen after merging/deduplicating database results and **before pagination**, so they apply to the entire matching result set. A shared record uses its newest available matching copy. Filters are not saved across page reloads. Times entered for **Updated at (UTC)** use UTC.

### Make the courier easy to demonstrate

Pause the courier from **Courier’s log**, edit a shared record, and inspect its two copies. One has the new values; the other is still at the previous version. Resume the courier and watch them converge. Another edit to that shared record is blocked until delivery succeeds.

To demonstrate a real outage:

1. Pause the courier and save a shared SQL edit while both archives are online.
2. Run `docker compose stop mongo`.
3. Resume the courier. The SQL outbox retains the event and records failed delivery attempts.
4. Run `docker compose start mongo`, then **Retry deliveries**, or wait for automatic retry.
5. Verify the MongoDB version matches and the log retains the failure and later success.

The importer uses **18,000 distinct transaction IDs** from **18,045 CSV rows**. It keeps the first CSV occurrence of each ID and reports 45 duplicate rows skipped. SHA-256 ordering followed by round-robin assignment gives exactly **6,000 SQL-only, 6,000 MongoDB-only, and 6,000 shared** transactions. Each database stores 12,000 sales records. The combined view displays 18,000 unique transactions.

## Replication protocol

```mermaid
sequenceDiagram
    participant UI as Ledger interface
    participant API as FastAPI coordinator
    participant S as Source database
    participant W as Courier worker
    participant D as Destination database
    UI->>API: Edit transaction at version N
    API->>API: Validate changes, copies, pending events
    API->>S: Atomically save version N+1 and audit/outbox event
    S-->>UI: Saved, pending delivery
    W->>S: Read durable pending event
    W->>D: Apply snapshot if destination is at version N
    D-->>W: Confirm N+1, or identical prior delivery
    W->>S: Mark synced and append delivery history
```

- PostgreSQL has a typed column for every CSV field, a transaction ID primary key, placement/version metadata, an `events` table, and import metadata.
- MongoDB has `transactions` and `events` collections with unique transaction identities. Docker configures a single-member replica set so a source edit and its outbox event can commit in one MongoDB transaction.
- SQL source edits and their outbox events also commit in a single transaction.
- The worker polls every two seconds. Failed events remain durable and retry with exponential backoff up to 60 seconds. **Retry deliveries** bypasses the delay.
- Delivery is **at least once**. A repeated delivery of the identical version and contents is acknowledged without another update. A destination with an unexpected version is left untouched and the failure is logged.
- Destination writes do not create new outbox events, preventing replication loops.
- A version check rejects stale browser edits. A single-process lock serializes app edits and courier delivery. Shared edits require both archives to be reachable and equal, with no pending event for that transaction. Local-only edits need only their own archive. A destination can fail after a shared edit commits; the durable courier then retries it.
- Logs persist in the source database. Before/after values and delivery history are available in the UI. Repeated retry history is bounded to the initial two entries plus the latest 100; events themselves are retained.
- Transaction IDs and placement never change. Shared search results are deduplicated by ID and prefer the higher-version matching copy. If an archive is unavailable, the UI explicitly labels partial results.

### Edit rules and scope

All original CSV fields are visible. All except `Transaction_ID` and derived `Sales_Amount`, `Profit`, and `Order_Year` are editable. New numeric values are checked for finite nonnegative values, quantities must be positive whole numbers, discounts are 0–100, and customer ratings are 1–5. Changing the order date derives its year. Changing quantity, price, or discount recalculates sales; changing these or total cost recalculates profit. **Cost amount is the total transaction cost and is not automatically scaled with quantity.** Original imported values are preserved until edited, apart from numeric parsing, blank-to-null conversion, and ID deduplication. No currency is assumed because the CSV does not specify one.

Edits must go through the app for replication and auditing. Direct database writes are outside this protocol. Run exactly **one app process / one app replica**: its coordination lock is in memory. Multi-process writers would require distributed coordination. The app detects divergent copies but intentionally does not silently resolve conflicts. Record creation/deletion, authentication, and multi-user deployment are outside this assignment implementation.

Search merges filtered results in memory; this is appropriate for the supplied 18,000 transactions. The courier status badge reflects pending events among the latest 200 log entries. For a substantially larger dataset, add indexed search, server-side union pagination, distributed locking, and separate queue metrics.

## Tests

Protocol and real-CSV tests (no running databases required):

```powershell
docker compose run --rm app python -m unittest tests.test_protocol -v
docker compose run --rm app python -m unittest tests.test_query -v
```

Live integration tests against the running containers:

```powershell
docker compose exec app python -m unittest tests.test_integration -v
docker compose exec app python -m unittest tests.test_query_integration -v
```

The integration test amends existing records in both directions and then restores the changed values through the normal protocol, leaving a deliberate audit trail. It checks placement counts, versioning, local-only behavior, and deduplicated searches. Run it on this local assignment database.

Optional browser and outage checks from a host virtual environment with `requirements-dev.txt` installed:

```powershell
.venv\Scripts\python.exe tests\browser_check.py
.venv\Scripts\python.exe tests\browser_edit.py
.venv\Scripts\python.exe tests\browser_query.py
.venv\Scripts\python.exe tests\outage_check.py
```

Run these sequentially. The outage check briefly stops this project's MongoDB service and restarts the app, verifies that a failed event survives and is delivered after recovery, then restores the edited field. Browser checks use installed Chrome and save screenshots in `artifacts/`.

For host-side development, create a Python 3.11+ virtual environment and install `requirements.txt`. PostgreSQL and a MongoDB replica set must be reachable through `SQL_DSN` and `MONGO_URI`. The default Compose configuration only exposes the web app, so the simplest supported setup is to run everything through Compose. Browser QA additionally uses `requirements-dev.txt` and an installed Chrome browser.

## Files

- `app/domain.py`: CSV parsing, placement, validation, financial calculations.
- `app/query.py`: attribute definitions, typed conditions, global sorting.
- `app/store.py`: PostgreSQL and MongoDB adapters and atomic writes.
- `app/service.py`: edit coordination, audit events, retrying courier.
- `app/main.py`: HTTP API, automatic initial import, worker lifecycle.
- `app/static/`: HTML, CSS, and JavaScript frontend.
- `tests/`: protocol, integration, and browser checks.

Driver transaction references: [Psycopg transactions](https://www.psycopg.org/psycopg3/docs/basic/transactions.html), [PyMongo transactions](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/crud/transactions/).
