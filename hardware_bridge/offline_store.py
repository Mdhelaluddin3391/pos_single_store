"""
Zero-dependency local SQLite offline store for ExiDash Local POS Service.
Provides:
  - Fast local catalog cache (barcode/SKU/extra-GTIN indexed + FTS5 full-text search for <1ms offline lookup)
  - Idempotent offline bill queue keyed by client_bill_id (UUID) with local stock deduction & DEAD_LETTER cap
  - Full-drain cloud sync push helper using stdlib urllib (works on Windows/Linux/macOS)
"""
from datetime import datetime, timezone
import json
import os
import sqlite3
import threading
import urllib.error
import urllib.request
import uuid

_DB_LOCK = threading.Lock()
_INITIALIZED_DBS: set[str] = set()
MAX_SYNC_ATTEMPTS = 5

DEFAULT_DB_PATH = os.environ.get(
    'POS_OFFLINE_DB_PATH',
    os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pos_offline.db'),
)


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _resolve_path(db_path=None):
    return os.path.abspath(db_path or DEFAULT_DB_PATH)


def _connect(db_path=None):
    path = _resolve_path(db_path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
    except Exception:
        pass
    return conn


def init_db(db_path=None, force=False):
    path = _resolve_path(db_path)
    if not force and path in _INITIALIZED_DBS and os.path.exists(path):
        return
    with _DB_LOCK:
        if not force and path in _INITIALIZED_DBS and os.path.exists(path):
            return
        conn = _connect(path)
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                CREATE TABLE IF NOT EXISTS catalog_items (
                    barcode TEXT NOT NULL,
                    source TEXT NOT NULL,
                    pos_item_id INTEGER,
                    product_id INTEGER,
                    name TEXT NOT NULL,
                    sku TEXT DEFAULT '',
                    plu_code TEXT DEFAULT '',
                    extra_gtins TEXT DEFAULT '',
                    selling_price REAL DEFAULT 0,
                    mrp REAL DEFAULT 0,
                    purchase_cost REAL DEFAULT 0,
                    stock_quantity REAL DEFAULT 0,
                    unit TEXT DEFAULT 'pcs',
                    is_loose_item INTEGER DEFAULT 0,
                    gst_rate REAL DEFAULT 0,
                    hsn_code TEXT DEFAULT '',
                    search_keywords TEXT DEFAULT '',
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (source, barcode, name)
                );
                CREATE INDEX IF NOT EXISTS idx_catalog_barcode ON catalog_items(barcode);
                CREATE INDEX IF NOT EXISTS idx_catalog_sku ON catalog_items(sku);
                CREATE INDEX IF NOT EXISTS idx_catalog_name ON catalog_items(name);
                CREATE INDEX IF NOT EXISTS idx_catalog_pos_id ON catalog_items(pos_item_id);
                CREATE INDEX IF NOT EXISTS idx_catalog_prod_id ON catalog_items(product_id);

                CREATE TABLE IF NOT EXISTS offline_bills (
                    client_bill_id TEXT PRIMARY KEY,
                    terminal_code TEXT DEFAULT 'POS1',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    cloud_order_id TEXT,
                    cloud_invoice_number TEXT,
                    total_amount REAL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    last_error TEXT,
                    attempts INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    synced_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_offline_bills_status ON offline_bills(status);
                """
            )
            # Safe additive column upgrades on existing SQLite files
            cols = {r['name'] for r in conn.execute("PRAGMA table_info(catalog_items)").fetchall()}
            if 'plu_code' not in cols:
                conn.execute("ALTER TABLE catalog_items ADD COLUMN plu_code TEXT DEFAULT ''")
            if 'extra_gtins' not in cols:
                conn.execute("ALTER TABLE catalog_items ADD COLUMN extra_gtins TEXT DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_catalog_plu ON catalog_items(plu_code)")
            # Optional FTS5 full-text search index (gracefully skipped if SQLite built without FTS5)
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS catalog_fts USING fts5(
                        name, barcode, sku, extra_gtins, search_keywords,
                        content='catalog_items', content_rowid='rowid'
                    )
                    """
                )
            except Exception:
                pass
            conn.commit()
            _INITIALIZED_DBS.add(path)
        finally:
            conn.close()


def _set_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value) if value is not None else ''),
    )


def _get_meta(conn, key, default=''):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row['value'] if row else default


def cache_catalog(payload, db_path=None):
    init_db(db_path)
    items = payload.get('items') if isinstance(payload, dict) else []
    if not isinstance(items, list):
        raise ValueError('items must be a list')
    store = payload.get('store') or {}
    synced_at = payload.get('synced_at') or _now_iso()

    rows_to_insert = []
    for it in items:
        ex_list = it.get('extra_gtins') or []
        ex_str = ' '.join(str(x).strip() for x in ex_list if str(x).strip()) if isinstance(ex_list, list) else str(ex_list or '')
        rows_to_insert.append((
            str(it.get('barcode') or '').strip(),
            str(it.get('source') or 'POS_ITEM'),
            it.get('pos_item_id'),
            it.get('product_id'),
            str(it.get('name') or ''),
            str(it.get('sku') or ''),
            str(it.get('plu_code') or ''),
            ex_str,
            float(it.get('selling_price') or 0),
            float(it.get('mrp') or 0),
            float(it.get('purchase_cost') or 0),
            float(it.get('stock_quantity') or 0),
            str(it.get('unit') or 'pcs'),
            1 if it.get('is_loose_item') else 0,
            float(it.get('gst_rate') or 0),
            str(it.get('hsn_code') or ''),
            str(it.get('search_keywords') or ''),
            json.dumps(it),
        ))

    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute("DELETE FROM catalog_items")
            conn.executemany(
                """
                INSERT OR REPLACE INTO catalog_items (
                    barcode, source, pos_item_id, product_id, name, sku, plu_code, extra_gtins,
                    selling_price, mrp, purchase_cost, stock_quantity, unit,
                    is_loose_item, gst_rate, hsn_code, search_keywords, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            try:
                conn.execute("INSERT INTO catalog_fts(catalog_fts) VALUES('rebuild')")
            except Exception:
                pass
            _set_meta(conn, 'store_json', json.dumps(store))
            _set_meta(conn, 'last_catalog_sync', synced_at)
            conn.commit()
        finally:
            conn.close()
    return {'cached_items': len(items), 'last_catalog_sync': synced_at}


def lookup_catalog(query, limit=30, db_path=None):
    init_db(db_path)
    q = str(query or '').strip()
    lim = max(1, min(10000, int(limit or 30)))
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            if not q:
                rows = conn.execute(
                    "SELECT payload_json FROM catalog_items ORDER BY name ASC LIMIT ?",
                    (lim,),
                ).fetchall()
                return [json.loads(r['payload_json']) for r in rows]

            # Exact barcode / SKU / extra_gtins match first (<1ms indexed)
            like = f"%{q}%"
            exact_rows = conn.execute(
                """
                SELECT payload_json FROM catalog_items
                WHERE barcode = ? OR sku = ? OR plu_code = ? OR extra_gtins LIKE ?
                ORDER BY CASE WHEN barcode = ? THEN 0 WHEN sku = ? THEN 1 ELSE 2 END, name ASC
                LIMIT ?
                """,
                (q, q, q, like, q, q, lim),
            ).fetchall()
            if exact_rows and len(exact_rows) >= lim:
                return [json.loads(r['payload_json']) for r in exact_rows]

            # Fast FTS5 prefix search fallback, then LIKE fallback
            seen = {r['payload_json'] for r in exact_rows}
            out = [json.loads(r['payload_json']) for r in exact_rows]
            rem = lim - len(out)
            if rem > 0:
                fts_rows = []
                tokens = [t for t in q.replace('"', ' ').split() if t]
                if tokens:
                    try:
                        fts_expr = ' '.join(f'"{t}"*' for t in tokens[:6])
                        fts_rows = conn.execute(
                            """
                            SELECT c.payload_json
                            FROM catalog_fts f
                            JOIN catalog_items c ON c.rowid = f.rowid
                            WHERE catalog_fts MATCH ?
                            ORDER BY bm25(catalog_fts)
                            LIMIT ?
                            """,
                            (fts_expr, rem + len(seen)),
                        ).fetchall()
                    except Exception:
                        fts_rows = []
                if not fts_rows:
                    fts_rows = conn.execute(
                        """
                        SELECT payload_json FROM catalog_items
                        WHERE barcode LIKE ? OR sku LIKE ? OR name LIKE ? OR search_keywords LIKE ? OR extra_gtins LIKE ?
                        ORDER BY name ASC
                        LIMIT ?
                        """,
                        (like, like, like, like, like, rem + len(seen)),
                    ).fetchall()
                for r in fts_rows:
                    raw = r['payload_json']
                    if raw not in seen:
                        seen.add(raw)
                        out.append(json.loads(raw))
                        if len(out) >= lim:
                            break
            return out
        finally:
            conn.close()


def queue_bill(bill, db_path=None):
    init_db(db_path)
    if not isinstance(bill, dict):
        raise ValueError('bill must be a JSON object')
    items = bill.get('items')
    if not isinstance(items, list) or not items:
        raise ValueError('bill.items must be a non-empty list')

    client_bill_id = str(bill.get('client_bill_id') or '').strip() or f"local-{uuid.uuid4()}"
    bill['client_bill_id'] = client_bill_id
    terminal_code = str(bill.get('terminal_code') or os.environ.get('POS_TERMINAL_CODE', 'POS1')).strip()
    bill['terminal_code'] = terminal_code
    created_at = str(bill.get('created_at') or _now_iso())
    bill['created_at'] = created_at
    total_amount = float(bill.get('total_amount') or 0)

    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            existing = conn.execute(
                "SELECT client_bill_id, status FROM offline_bills WHERE client_bill_id = ?",
                (client_bill_id,),
            ).fetchone()
            if existing:
                return {'queued': False, 'duplicate': True, 'client_bill_id': client_bill_id, 'status': existing['status']}
            conn.execute(
                """
                INSERT INTO offline_bills (
                    client_bill_id, terminal_code, status, total_amount, payload_json, created_at
                ) VALUES (?, ?, 'PENDING', ?, ?, ?)
                """,
                (client_bill_id, terminal_code, total_amount, json.dumps(bill), created_at),
            )
            # Deduct local SQLite stock immediately so offline cashier sees live remaining stock
            for it in items:
                if not isinstance(it, dict):
                    continue
                try:
                    qty_f = float(it.get('quantity') or 0)
                except (TypeError, ValueError):
                    qty_f = 0.0
                if qty_f <= 0:
                    continue
                pid_pos = it.get('pos_item_id')
                pid_sku = it.get('product_id')
                bc = str(it.get('barcode') or '').strip()
                row = None
                if pid_pos:
                    row = conn.execute("SELECT rowid, stock_quantity, payload_json FROM catalog_items WHERE pos_item_id = ? LIMIT 1", (pid_pos,)).fetchone()
                elif pid_sku:
                    row = conn.execute("SELECT rowid, stock_quantity, payload_json FROM catalog_items WHERE product_id = ? LIMIT 1", (pid_sku,)).fetchone()
                elif bc:
                    row = conn.execute("SELECT rowid, stock_quantity, payload_json FROM catalog_items WHERE barcode = ? LIMIT 1", (bc,)).fetchone()
                if row:
                    new_st = max(0.0, round(float(row['stock_quantity'] or 0) - qty_f, 3))
                    try:
                        pobj = json.loads(row['payload_json'])
                        pobj['stock_quantity'] = new_st
                        pjson = json.dumps(pobj)
                    except Exception:
                        pjson = row['payload_json']
                    conn.execute(
                        "UPDATE catalog_items SET stock_quantity = ?, payload_json = ? WHERE rowid = ?",
                        (new_st, pjson, row['rowid']),
                    )
            conn.commit()
        finally:
            conn.close()
    return {'queued': True, 'duplicate': False, 'client_bill_id': client_bill_id, 'status': 'PENDING'}


def list_pending_bills(limit=100, db_path=None, include_dead_letter=False):
    init_db(db_path)
    statuses = "('PENDING', 'FAILED', 'DEAD_LETTER')" if include_dead_letter else "('PENDING', 'FAILED')"
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                f"""
                SELECT client_bill_id, terminal_code, status, total_amount, last_error, attempts, created_at, payload_json
                FROM offline_bills
                WHERE status IN {statuses}
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (max(1, min(200, int(limit or 100))),),
            ).fetchall()
            out = []
            for r in rows:
                out.append({
                    'client_bill_id': r['client_bill_id'],
                    'terminal_code': r['terminal_code'],
                    'status': r['status'],
                    'total_amount': r['total_amount'],
                    'last_error': r['last_error'],
                    'attempts': r['attempts'],
                    'created_at': r['created_at'],
                    'bill': json.loads(r['payload_json']),
                })
            return out
        finally:
            conn.close()


def retry_dead_letter_bill(client_bill_id, db_path=None):
    init_db(db_path)
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                "UPDATE offline_bills SET status='PENDING', attempts=0, last_error=NULL WHERE client_bill_id=? AND status IN ('FAILED', 'DEAD_LETTER')",
                (str(client_bill_id),),
            )
            conn.commit()
        finally:
            conn.close()


def discard_offline_bill(client_bill_id, db_path=None):
    init_db(db_path)
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute("DELETE FROM offline_bills WHERE client_bill_id=? AND status != 'SYNCED'", (str(client_bill_id),))
            conn.commit()
        finally:
            conn.close()


def get_status(db_path=None):
    init_db(db_path)
    path = _resolve_path(db_path)
    with _DB_LOCK:
        conn = _connect(path)
        try:
            counts = {
                r['status']: r['c']
                for r in conn.execute("SELECT status, COUNT(*) AS c FROM offline_bills GROUP BY status").fetchall()
            }
            cat_count = conn.execute("SELECT COUNT(*) AS c FROM catalog_items").fetchone()['c']
            store_raw = _get_meta(conn, 'store_json', '{}')
            return {
                'db_path': path,
                'pending_bills': int(counts.get('PENDING', 0)),
                'failed_bills': int(counts.get('FAILED', 0)) + int(counts.get('DEAD_LETTER', 0)),
                'dead_letter_bills': int(counts.get('DEAD_LETTER', 0)),
                'synced_bills': int(counts.get('SYNCED', 0)),
                'cached_items': int(cat_count),
                'last_catalog_sync': _get_meta(conn, 'last_catalog_sync', '') or None,
                'last_bill_sync': _get_meta(conn, 'last_bill_sync', '') or None,
                'store': json.loads(store_raw) if store_raw else {},
            }
        finally:
            conn.close()


_SYNC_LOCK = threading.Lock()


def sync_pending_to_cloud(cloud_api_url, jwt_token, terminal_code='POS1', batch_size=50, db_path=None, store_id=None):
    """Push ALL PENDING/FAILED bills to cloud POST /api/pos/offline-sync/ in draining batches."""
    import ssl as _ssl
    if not _SYNC_LOCK.acquire(blocking=False):
        return {'success': True, 'synced_count': 0, 'duplicate_count': 0, 'error_count': 0, 'message': 'Sync already running.'}
    try:
        return _sync_pending_to_cloud_locked(cloud_api_url, jwt_token, terminal_code, batch_size, db_path, store_id, _ssl)
    finally:
        _SYNC_LOCK.release()


def _sync_pending_to_cloud_locked(cloud_api_url, jwt_token, terminal_code, batch_size, db_path, store_id, _ssl):
    init_db(db_path)
    base = str(cloud_api_url or '').strip().rstrip('/')
    if not base:
        return {'success': False, 'error': 'cloud_api_url is required.'}
    endpoint = base if base.endswith('/offline-sync/') else f"{base}/pos/offline-sync/"

    headers = {'Content-Type': 'application/json'}
    if jwt_token:
        headers['Authorization'] = f"Bearer {jwt_token.strip()}"
    if store_id:
        headers['X-Store-Id'] = str(store_id)

    ssl_ctx = None
    try:
        import certifi as _certifi
        ssl_ctx = _ssl.create_default_context(cafile=_certifi.where())
    except Exception:
        ssl_ctx = None

    total_synced = 0
    total_dup = 0
    total_err = 0
    all_results = []
    # Drain queue in up to 10 consecutive batches (500 bills) per sync cycle
    for _ in range(10):
        pending = list_pending_bills(limit=batch_size, db_path=db_path, include_dead_letter=False)
        if not pending:
            break

        payload_obj = {
            'terminal_code': terminal_code,
            'bills': [p['bill'] for p in pending],
        }
        if store_id:
            payload_obj['store_id'] = store_id
        body = json.dumps(payload_obj).encode('utf-8')

        req = urllib.request.Request(endpoint, data=body, headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=20, context=ssl_ctx) as resp:
                resp_data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            err_txt = exc.read().decode('utf-8', errors='replace')[:300]
            return {'success': False, 'error': f'Cloud HTTP {exc.code}: {err_txt}', 'synced_count': total_synced}
        except Exception as exc:
            return {'success': False, 'error': f'Cloud unreachable: {exc}', 'synced_count': total_synced}

        results = resp_data.get('results') or []
        now = _now_iso()
        batch_progressed = 0
        with _DB_LOCK:
            conn = _connect(db_path)
            try:
                for res in results:
                    cid = res.get('client_bill_id')
                    st = res.get('status')
                    if not cid:
                        continue
                    if st in ('SYNCED', 'DUPLICATE_SKIPPED'):
                        conn.execute(
                            """
                            UPDATE offline_bills
                            SET status='SYNCED', cloud_order_id=?, cloud_invoice_number=?, last_error=NULL,
                                attempts=attempts+1, synced_at=?
                            WHERE client_bill_id=?
                            """,
                            (res.get('order_id'), res.get('invoice_number'), now, cid),
                        )
                        batch_progressed += 1
                    else:
                        row = conn.execute("SELECT attempts FROM offline_bills WHERE client_bill_id=?", (cid,)).fetchone()
                        next_att = int((row['attempts'] if row else 0) or 0) + 1
                        new_status = 'DEAD_LETTER' if next_att >= MAX_SYNC_ATTEMPTS else 'FAILED'
                        conn.execute(
                            """
                            UPDATE offline_bills
                            SET status=?, last_error=?, attempts=?
                            WHERE client_bill_id=? AND status != 'SYNCED'
                            """,
                            (new_status, str(res.get('error') or 'Sync failed')[:300], next_att, cid),
                        )
                _set_meta(conn, 'last_bill_sync', now)
                conn.commit()
            finally:
                conn.close()

        total_synced += int(resp_data.get('synced_count') or 0)
        total_dup += int(resp_data.get('duplicate_count') or 0)
        total_err += int(resp_data.get('error_count') or 0)
        all_results.extend(results)
        if len(pending) < batch_size or batch_progressed == 0:
            break

    return {
        'success': True,
        'synced_count': total_synced,
        'duplicate_count': total_dup,
        'error_count': total_err,
        'results': all_results,
    }
