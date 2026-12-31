"""
Zero-dependency local SQLite offline store for ExiDash Local POS Service.
Provides:
  - Fast local catalog cache (barcode-indexed for <1ms offline lookup)
  - Idempotent offline bill queue keyed by client_bill_id (UUID)
  - Cloud sync push helper using stdlib urllib (works on Windows/Linux/macOS)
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
DEFAULT_DB_PATH = os.environ.get(
    'POS_OFFLINE_DB_PATH',
    os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pos_offline.db'),
)


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path=None):
    path = db_path or DEFAULT_DB_PATH
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
    except Exception:
        pass
    return conn


def init_db(db_path=None):
    with _DB_LOCK:
        conn = _connect(db_path)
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
                CREATE INDEX IF NOT EXISTS idx_catalog_name ON catalog_items(name);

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
            conn.commit()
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

    rows_to_insert = [
        (
            str(it.get('barcode') or '').strip(),
            str(it.get('source') or 'POS_ITEM'),
            it.get('pos_item_id'),
            it.get('product_id'),
            str(it.get('name') or ''),
            str(it.get('sku') or ''),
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
        )
        for it in items
    ]
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute("DELETE FROM catalog_items")
            conn.executemany(
                """
                INSERT OR REPLACE INTO catalog_items (
                    barcode, source, pos_item_id, product_id, name, sku,
                    selling_price, mrp, purchase_cost, stock_quantity, unit,
                    is_loose_item, gst_rate, hsn_code, search_keywords, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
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
            else:
                like = f"%{q}%"
                rows = conn.execute(
                    """
                    SELECT payload_json FROM catalog_items
                    WHERE barcode = ? OR sku = ? OR barcode LIKE ? OR name LIKE ? OR search_keywords LIKE ?
                    ORDER BY CASE WHEN barcode = ? THEN 0 WHEN sku = ? THEN 1 ELSE 2 END, name ASC
                    LIMIT ?
                    """,
                    (q, q, like, like, like, q, q, lim),
                ).fetchall()
            return [json.loads(r['payload_json']) for r in rows]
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
            conn.commit()
        finally:
            conn.close()
    return {'queued': True, 'duplicate': False, 'client_bill_id': client_bill_id, 'status': 'PENDING'}


def list_pending_bills(limit=100, db_path=None):
    init_db(db_path)
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                """
                SELECT client_bill_id, terminal_code, status, total_amount, last_error, attempts, created_at, payload_json
                FROM offline_bills
                WHERE status IN ('PENDING', 'FAILED')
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


def get_status(db_path=None):
    init_db(db_path)
    path = db_path or DEFAULT_DB_PATH
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            counts = {
                r['status']: r['c']
                for r in conn.execute("SELECT status, COUNT(*) AS c FROM offline_bills GROUP BY status").fetchall()
            }
            cat_count = conn.execute("SELECT COUNT(*) AS c FROM catalog_items").fetchone()['c']
            store_raw = _get_meta(conn, 'store_json', '{}')
            return {
                'db_path': os.path.abspath(path),
                'pending_bills': int(counts.get('PENDING', 0)),
                'failed_bills': int(counts.get('FAILED', 0)),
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
    """Push PENDING/FAILED bills to cloud POST /api/pos/offline-sync/."""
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

    pending = list_pending_bills(limit=batch_size, db_path=db_path)
    if not pending:
        return {'success': True, 'synced_count': 0, 'duplicate_count': 0, 'error_count': 0, 'message': 'Queue is empty.'}

    payload_obj = {
        'terminal_code': terminal_code,
        'bills': [p['bill'] for p in pending],
    }
    if store_id:
        payload_obj['store_id'] = store_id
    body = json.dumps(payload_obj).encode('utf-8')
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

    req = urllib.request.Request(endpoint, data=body, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=20, context=ssl_ctx) as resp:
            resp_data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        err_txt = exc.read().decode('utf-8', errors='replace')[:300]
        return {'success': False, 'error': f'Cloud HTTP {exc.code}: {err_txt}'}
    except Exception as exc:
        return {'success': False, 'error': f'Cloud unreachable: {exc}'}

    results = resp_data.get('results') or []
    now = _now_iso()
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
                else:
                    conn.execute(
                        """
                        UPDATE offline_bills
                        SET status='FAILED', last_error=?, attempts=attempts+1
                        WHERE client_bill_id=? AND status != 'SYNCED'
                        """,
                        (str(res.get('error') or 'Sync failed')[:300], cid),
                    )
            _set_meta(conn, 'last_bill_sync', now)
            conn.commit()
        finally:
            conn.close()

    return {
        'success': True,
        'synced_count': int(resp_data.get('synced_count') or 0),
        'duplicate_count': int(resp_data.get('duplicate_count') or 0),
        'error_count': int(resp_data.get('error_count') or 0),
        'results': results,
    }
