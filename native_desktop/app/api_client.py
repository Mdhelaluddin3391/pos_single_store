"""Thread-safe HTTP API client targeting the ExiDash Single-Store Django backend."""
import threading
import httpx
from .config import load_config, save_config, update_offline_lease


class ApiError(Exception):
    def __init__(self, message: str, status_code: int | None = None, data=None, offline: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.data = data
        self.offline = offline


def _extract_error(data, fallback: str) -> str:
    if isinstance(data, dict):
        for key in ("error", "detail", "message"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for val in data.values():
            if isinstance(val, list) and val and isinstance(val[0], str):
                return val[0]
            if isinstance(val, str) and val.strip():
                return val.strip()
    return fallback


class ExiDashApiClient:
    def __init__(self):
        self._lock = threading.Lock()
        self._http_lock = threading.Lock()
        self._http: httpx.Client | None = None
        self._online = True
        self._on_unauthorized = None
        self._on_subscription_locked = None

    def _client(self) -> httpx.Client:
        with self._http_lock:
            if self._http is None or self._http.is_closed:
                use_h2 = False
                try:
                    import h2  # noqa: F401
                    use_h2 = True
                except ImportError:
                    use_h2 = False
                self._http = httpx.Client(
                    http2=use_h2,
                    limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=60.0),
                    timeout=15.0,
                    follow_redirects=False,
                )
            return self._http

    def close(self):
        with self._http_lock:
            if self._http is not None and not self._http.is_closed:
                try:
                    self._http.close()
                except Exception:
                    pass
                self._http = None

    def set_unauthorized_handler(self, handler):
        self._on_unauthorized = handler

    def set_subscription_locked_handler(self, handler):
        self._on_subscription_locked = handler

    @property
    def is_online(self) -> bool:
        return self._online

    def base_url(self) -> str:
        url = (load_config().get("server_url") or "http://localhost:8010").rstrip("/")
        return url if url.endswith("/api") else f"{url}/api"

    def _headers(self) -> dict:
        cfg = load_config()
        headers = {
            "Accept": "application/json",
            "X-ExiDash-Device": cfg.get("device_id", ""),
        }
        token = cfg.get("access_token") or ""
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _refresh_token(self, failed_access_token: str = "") -> bool:
        with self._lock:
            cfg = load_config()
            curr_access = cfg.get("access_token") or ""
            # Another thread already rotated/refreshed the token while we waited on self._lock
            if failed_access_token and curr_access and curr_access != failed_access_token:
                return True
            refresh = cfg.get("refresh_token") or ""
            if not refresh:
                return False
            try:
                res = self._client().post(
                    f"{self.base_url()}/auth/token/refresh/",
                    json={"refresh": refresh},
                    timeout=10.0,
                )
                if res.status_code == 200:
                    body = res.json()
                    new_access = body.get("access")
                    new_refresh = body.get("refresh") or refresh
                    if new_access:
                        save_config({"access_token": new_access, "refresh_token": new_refresh})
                        return True
            except Exception:
                return False
            return False

    def request(self, method: str, path: str, params=None, json_body=None, timeout: float = 15.0, auth: bool = True, _retry: bool = False):
        url = f"{self.base_url()}/{path.lstrip('/')}"
        headers = self._headers() if auth else {"Accept": "application/json"}
        sent_token = (headers.get("Authorization") or "").replace("Bearer ", "").strip()
        try:
            resp = self._client().request(method.upper(), url, params=params, json=json_body, headers=headers, timeout=timeout)
            self._online = True
        except httpx.RequestError as exc:
            self._online = False
            raise ApiError(f"Cannot reach server ({exc})", offline=True) from exc

        if resp.status_code == 401 and auth and not _retry and "/token/refresh/" not in path and "/admin-login/" not in path:
            if self._refresh_token(failed_access_token=sent_token):
                return self.request(method, path, params=params, json_body=json_body, timeout=timeout, auth=auth, _retry=True)
            if self._on_unauthorized:
                try:
                    from .workers import _get_dispatcher
                    _get_dispatcher().dispatch.emit(lambda _: self._on_unauthorized(), None)
                except Exception:
                    pass
            raise ApiError("Session expired. Please sign in again.", status_code=401)

        data = None
        if resp.content:
            try:
                data = resp.json()
            except Exception:
                data = resp.text

        if resp.status_code >= 400:
            msg = _extract_error(data, f"Request failed ({resp.status_code})")
            if resp.status_code == 402 and self._on_subscription_locked:
                try:
                    from .workers import _get_dispatcher
                    _get_dispatcher().dispatch.emit(lambda p: self._on_subscription_locked(p[0], p[1]), (msg, data))
                except Exception:
                    pass
            raise ApiError(msg, status_code=resp.status_code, data=data)
        return data

    def get(self, path: str, params=None, timeout: float = 15.0, auth: bool = True):
        return self.request("GET", path, params=params, timeout=timeout, auth=auth)

    def post(self, path: str, json_body=None, timeout: float = 20.0, auth: bool = True):
        return self.request("POST", path, json_body=json_body, timeout=timeout, auth=auth)

    def patch(self, path: str, json_body=None, timeout: float = 15.0):
        return self.request("PATCH", path, json_body=json_body, timeout=timeout)

    def put(self, path: str, json_body=None, timeout: float = 15.0):
        return self.request("PUT", path, json_body=json_body, timeout=timeout)

    def delete(self, path: str, timeout: float = 15.0):
        return self.request("DELETE", path, timeout=timeout)

    def server_root(self) -> str:
        base = self.base_url()
        return base[:-4] if base.endswith("/api") else base

    def download_bytes(self, path: str, params=None, timeout: float = 25.0, _retry: bool = False) -> bytes:
        """Authenticated binary download (PDF / Excel) with auto JWT refresh."""
        cfg = load_config()
        url = f"{self.base_url()}/{path.lstrip('/')}"
        headers = {}
        tok = (cfg.get("access_token") or "").strip()
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        try:
            resp = self._client().get(url, params=params, headers=headers, timeout=timeout, follow_redirects=True)
        except Exception as exc:
            raise ApiError(f"Download failed: {exc}", offline=True) from exc
        if resp.status_code == 401 and not _retry:
            if self._refresh_token():
                return self.download_bytes(path, params=params, timeout=timeout, _retry=True)
            raise ApiError("Session expired. Please sign in again.", status_code=401)
        if resp.status_code >= 400:
            raise ApiError(f"Download failed ({resp.status_code})", status_code=resp.status_code)
        return resp.content

    def post_multipart(self, path: str, files: dict, data: dict | None = None, timeout: float = 25.0, _retry: bool = False):
        """Authenticated multipart/form-data upload (e.g. Store Logo) with auto JWT refresh."""
        url = f"{self.base_url()}/{path.lstrip('/')}"
        headers = self._headers()
        sent_token = (headers.get("Authorization") or "").replace("Bearer ", "").strip()
        try:
            resp = self._client().post(url, files=files, data=data or {}, headers=headers, timeout=timeout)
            self._online = True
        except httpx.RequestError as exc:
            self._online = False
            raise ApiError(f"Upload failed ({exc})", offline=True) from exc
        if resp.status_code == 401 and not _retry:
            if self._refresh_token(failed_access_token=sent_token):
                return self.post_multipart(path, files=files, data=data, timeout=timeout, _retry=True)
            raise ApiError("Session expired. Please sign in again.", status_code=401)
        body = None
        if resp.content:
            try:
                body = resp.json()
            except Exception:
                body = resp.text
        if resp.status_code >= 400:
            raise ApiError(_extract_error(body, f"Upload failed ({resp.status_code})"), status_code=resp.status_code, data=body)
        return body

    # High-level helpers
    def login(self, email: str, password: str, store_code: str = "") -> dict:
        from datetime import datetime, timedelta, timezone
        cfg = load_config()
        payload = {
            "email": email.strip(),
            "password": password,
            "device_fingerprint": cfg.get("device_id") or "",
            "client": "desktop_pos",
        }
        if store_code.strip():
            payload["store_code"] = store_code.strip()
        data = self.post("/auth/admin-login/", json_body=payload, auth=False)
        user = data.get("user") or {}
        updates = {
            "access_token": data.get("token") or data.get("access") or "",
            "refresh_token": data.get("refresh") or "",
            "user": user,
            "active_store_id": data.get("matched_store_id") or user.get("store"),
        }
        term = data.get("terminal")
        if isinstance(term, dict) and term.get("terminal_id"):
            updates["terminal_id"] = term["terminal_id"]
            updates["terminal_name"] = term.get("name") or "Counter 1"
            updates["terminal_bound"] = True
        save_config(updates)
        # Seed offline lease immediately on login so instant internet loss never blocks counter billing
        lease = data.get("offline_lease")
        if not isinstance(lease, dict) or not lease.get("expires_at"):
            sub = user.get("subscription") or {}
            is_locked = bool(sub.get("is_locked") or sub.get("is_expired") or sub.get("is_suspended"))
            lease = {
                "is_locked": is_locked,
                "expires_at": (datetime.now(timezone.utc) + timedelta(hours=72)).isoformat(),
                "source": "login",
            }
        update_offline_lease(lease)
        return data

    def activate_pc(self, code: str) -> dict:
        """Redeem a 1-time 6-digit PC Activation Code from Store Admin to bind this workstation PC."""
        import platform
        cfg = load_config()
        res = self.post(
            "/orders/terminals/activate-pc/",
            json_body={
                "code": str(code or "").strip(),
                "device_fingerprint": cfg.get("device_id") or "",
                "pc_name": platform.node() or "Store-PC",
            },
            auth=False,
        )
        if isinstance(res, dict) and res.get("activated"):
            save_config({
                "terminal_id": res.get("terminal_id") or "POS-001",
                "terminal_name": res.get("terminal_name") or "Counter 1",
                "terminal_bound": True,
                "activated_store_name": res.get("store_name") or "",
                "activated_store_code": res.get("store_code") or "",
                "onboarding_seen": True,
            })
        return res

    def health_check(self) -> bool:
        try:
            self.request("GET", "/health/", timeout=4.0, auth=False)
            return True
        except Exception:
            return False


# Shared singleton client for the desktop app
api = ExiDashApiClient()
