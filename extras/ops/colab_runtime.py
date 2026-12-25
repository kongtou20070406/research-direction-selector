"""Lock-free direct Colab Runtime HTTPS data plane, remote bundle cache, and proxy preflight.

Once a Colab session is allocated, its runtime proxy URL and short-lived runtime token are stored
in per-account state files. Talking directly to the Jupyter Contents & Kernel REST endpoints over
HTTPS with explicit timeouts, retries, and connection pooling bypasses:
  1. Windows -> WSL -> bash -> colab-pool -> colab CLI multi-process spawn overhead (~3.5s/op)
  2. colab-pool's global exclusive account flock (eliminating head-of-line upload/poll starvation)
  3. colab_cli's timeout-less requests.request() calls that can stall indefinitely on flaky proxies

If a runtime token is missing, expired (<120s remaining), or returns HTTP 401/403, callers fall
back cleanly to colab-pool so OAuth refresh and session lifecycle stay single-source.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ops_common  # noqa: E402

rds_profile = ops_common.load_rds_profile()
_WIN_KW = ops_common.WIN_NO_WINDOW

DEFAULT_TOKEN_MARGIN_SEC = 120.0
DEFAULT_CONNECT_TIMEOUT_SEC = 10.0
DEFAULT_TRANSFER_TIMEOUT_SEC = 45.0
DEFAULT_PING_TIMEOUT_SEC = 8.0
DEFAULT_PROXY_CHECK_URL = "https://colab.research.google.com/favicon.ico"
DEFAULT_PROXY_CACHE_TTL_SEC = 30.0
RETRYABLE_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})

_WSL_HOME_CACHE: str | None = None
_PROXY_HEALTH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


class RuntimeAuthError(RuntimeError):
    """Raised when the cached runtime proxy token is expired or rejected (401/403)."""


class RuntimeNotFoundError(FileNotFoundError):
    """Raised when the remote runtime file or kernel endpoint returns HTTP 404/410."""


class RuntimeTransportError(RuntimeError):
    """Raised on timeout, socket reset, proxy failure, or retryable HTTP 5xx."""


def resolve_colab_proxy_url() -> str:
    """Resolve dedicated Colab proxy URL (COLAB_PROXY > profile.colab_proxy > HTTPS_PROXY > profile.http_proxy)."""
    for raw in (
        os.environ.get("COLAB_PROXY", ""),
        rds_profile.profile_str("colab_proxy", ""),
        os.environ.get("HTTPS_PROXY", ""),
        os.environ.get("HTTP_PROXY", ""),
        rds_profile.profile_str("http_proxy", ""),
    ):
        val = str(raw or "").strip()
        if val:
            return val
    return ""


def _wsl_home_unc() -> Path | None:
    """Discover the default WSL Ubuntu user's home UNC path on Windows (cached once)."""
    global _WSL_HOME_CACHE
    if os.name != "nt":
        return Path.home()
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("COLAB_POOL_ALLOW_WSL_DISCOVERY"):
        return None
    if _WSL_HOME_CACHE is not None:
        return Path(_WSL_HOME_CACHE) if _WSL_HOME_CACHE else None
    distro = (
        os.environ.get("COLAB_HUB_WSL_DISTRO")
        or rds_profile.profile_str("colab_wsl_distro", "")
        or "Ubuntu"
    ).strip() or "Ubuntu"
    try:
        res = subprocess.run(
            ["wsl", "-d", distro, "--", "bash", "-lc", 'printf "%s" "$HOME"'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            **_WIN_KW,
        )
        linux_home = (res.stdout or "").strip()
        if res.returncode == 0 and linux_home.startswith("/"):
            rel = linux_home.lstrip("/").replace("/", "\\")
            unc = f"\\\\wsl.localhost\\{distro}\\{rel}"
            if Path(unc).exists():
                _WSL_HOME_CACHE = unc
                return Path(unc)
    except (OSError, subprocess.TimeoutExpired):
        pass
    _WSL_HOME_CACHE = ""
    return None


def resolve_pool_config_dir(pool_dir: str | Path | None = None) -> Path | None:
    """Locate colab-account-changer config directory without acquiring any file lock."""
    explicit = str(pool_dir or os.environ.get("COLAB_POOL_CONFIG_DIR", "")).strip()
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_dir() else None
    if os.name != "nt":
        cand = Path.home() / ".config" / "colab-account-changer"
        return cand if cand.is_dir() else None
    home_unc = _wsl_home_unc()
    if home_unc is not None:
        cand = home_unc / ".config" / "colab-account-changer"
        if cand.is_dir():
            return cand
    return None


def _parse_iso_timestamp(raw: Any) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, OSError, OverflowError):
        return None


def token_is_fresh(expires_at: Any, *, now_ts: float | None = None, min_margin_sec: float = DEFAULT_TOKEN_MARGIN_SEC) -> bool:
    """Return True if runtime token expiration is present and at least min_margin_sec in the future."""
    exp = _parse_iso_timestamp(expires_at)
    if exp is None:
        return False
    now = time.time() if now_ts is None else float(now_ts)
    return (exp - now) >= float(min_margin_sec)


def _read_json_unlocked(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def resolve_session_endpoint(
    session: str,
    *,
    account: str = "",
    pool_dir: str | Path | None = None,
    min_margin_sec: float = DEFAULT_TOKEN_MARGIN_SEC,
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """Read (url, token, kernel_id, account) for a session from pool-state JSON with zero locks."""
    sess = str(session or "").strip()
    if not sess:
        return None
    cfg_dir = resolve_pool_config_dir(pool_dir)
    if cfg_dir is None:
        return None
    state_dir = cfg_dir / "pool-state"
    candidates: list[tuple[str, Path]] = []
    acct = str(account or "").strip()
    if not acct:
        reg = _read_json_unlocked(cfg_dir / "pool.json")
        if reg and isinstance(reg.get("sessions"), dict):
            meta = reg["sessions"].get(sess)
            if isinstance(meta, dict) and meta.get("account"):
                acct = str(meta["account"]).strip()
    if acct:
        candidates.append((acct, state_dir / f"{acct}.json"))
    elif state_dir.is_dir():
        for p in sorted(state_dir.glob("*.json")):
            candidates.append((p.stem, p))
    for cand_acct, st_file in candidates:
        data = _read_json_unlocked(st_file)
        if not data or sess not in data:
            continue
        entry = data.get(sess)
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url") or "").strip().rstrip("/")
        token = str(entry.get("token") or "").strip()
        if not url or not token:
            return None
        if not token_is_fresh(entry.get("token_expires_at"), now_ts=now_ts, min_margin_sec=min_margin_sec):
            return None
        return {
            "session": sess,
            "account": cand_acct,
            "url": url,
            "token": token,
            "token_expires_at": str(entry.get("token_expires_at") or ""),
            "kernel_id": str(entry.get("kernel_id") or "").strip(),
            "session_id": str(entry.get("session_id") or "").strip(),
            "endpoint": str(entry.get("endpoint") or "").strip(),
            "accelerator": str(entry.get("accelerator") or "").strip().upper(),
        }
    return None


def _build_url_opener(proxy_url: str = ""):
    handlers = []
    eff = str(proxy_url or "").strip()
    if eff:
        handlers.append(ProxyHandler({"http": eff, "https": eff}))
    return build_opener(*handlers)


def _http_json_request(
    method: str,
    url: str,
    *,
    params: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    proxy_url: str = "",
    timeout: float = DEFAULT_TRANSFER_TIMEOUT_SEC,
    retries: int = 3,
    backoff_base: float = 1.0,
) -> tuple[int, dict[str, Any] | None]:
    """Execute a bounded-timeout JSON HTTP request with exponential backoff on transient failures."""
    full_url = f"{url}?{urlencode(params)}" if params else url
    data_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else None
    headers = {"Accept": "application/json", "Connection": "keep-alive"}
    if data_bytes is not None:
        headers["Content-Type"] = "application/json"
    opener = _build_url_opener(proxy_url)
    attempts = max(1, int(retries))
    deadline = time.monotonic() + max(1.0, float(timeout)) * attempts + backoff_base * max(0, attempts - 1)
    last_err: Exception | None = None
    for attempt in range(attempts):
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise last_err or RuntimeTransportError("runtime request exceeded total deadline")
        per_try = min(float(timeout), max(1.0, rem))
        req = Request(full_url, data=data_bytes, headers=headers, method=method.upper())
        try:
            with opener.open(req, timeout=per_try) as resp:
                status = int(getattr(resp, "status", 200))
                chunks: list[bytes] = []
                while True:
                    if time.monotonic() > deadline:
                        raise RuntimeTransportError("runtime response stream exceeded total deadline")
                    block = resp.read(65536)
                    if not block:
                        break
                    chunks.append(block)
                raw = b"".join(chunks)
            if not raw:
                return status, None
            try:
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                return status, parsed if isinstance(parsed, dict) else {"data": parsed}
            except ValueError as exc:
                raise RuntimeTransportError(f"invalid JSON from runtime ({status}): {exc}") from exc
        except HTTPError as exc:
            code = int(exc.code)
            if code in (401, 403):
                raise RuntimeAuthError(f"runtime rejected token (HTTP {code})") from exc
            if code in (404, 410):
                raise RuntimeNotFoundError(f"remote resource not found (HTTP {code}): {url}") from exc
            last_err = RuntimeTransportError(f"HTTP {code}: {exc.reason}")
            if code not in RETRYABLE_HTTP_CODES or attempt + 1 >= attempts:
                raise last_err from exc
        except (URLError, TimeoutError, socket.timeout, ssl.SSLError, OSError) as exc:
            last_err = RuntimeTransportError(f"{type(exc).__name__}: {exc}")
            if attempt + 1 >= attempts:
                raise last_err from exc
        sleep_s = min(backoff_base * (2 ** attempt), max(0.0, deadline - time.monotonic()))
        if sleep_s > 0:
            time.sleep(sleep_s)
    raise last_err or RuntimeTransportError("runtime request failed")


def _contents_url(base_url: str, remote_path: str) -> str:
    quoted = quote(str(remote_path).strip("/"), safe="/")
    return f"{base_url.rstrip('/')}/api/contents/{quoted}"


def _auth_params(token: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    params = {"authuser": "0", "colab-runtime-proxy-token": token}
    if extra:
        params.update(extra)
    return params


def ensure_remote_dir(
    endpoint: dict[str, Any],
    remote_dir: str,
    *,
    proxy_url: str = "",
    timeout: float = 15.0,
) -> None:
    """Ensure a remote directory chain exists via Jupyter Contents API (idempotent)."""
    clean = str(remote_dir or "").strip("/")
    if not clean:
        return
    parts = [p for p in clean.split("/") if p]
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}" if cur else part
        try:
            _http_json_request(
                "GET",
                _contents_url(endpoint["url"], cur),
                params=_auth_params(endpoint["token"], {"content": "0"}),
                proxy_url=proxy_url,
                timeout=timeout,
                retries=2,
            )
            continue
        except RuntimeNotFoundError:
            pass
        try:
            _http_json_request(
                "PUT",
                _contents_url(endpoint["url"], cur),
                params=_auth_params(endpoint["token"]),
                json_body={"type": "directory"},
                proxy_url=proxy_url,
                timeout=timeout,
                retries=2,
            )
        except RuntimeTransportError:
            # Handle concurrent directory creation (HTTP 400/409) by re-checking existence.
            _, recheck = _http_json_request(
                "GET",
                _contents_url(endpoint["url"], cur),
                params=_auth_params(endpoint["token"], {"content": "0"}),
                proxy_url=proxy_url,
                timeout=timeout,
                retries=1,
            )
            if not isinstance(recheck, dict) or recheck.get("type") != "directory":
                raise


def ping_session(
    session: str,
    *,
    account: str = "",
    pool_dir: str | Path | None = None,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_PING_TIMEOUT_SEC,
) -> bool | None:
    """Fast lock-free runtime liveness check via /api/status (kernel-restart safe; None -> fallback)."""
    ep = resolve_session_endpoint(session, account=account, pool_dir=pool_dir)
    if ep is None:
        return None
    eff_proxy = resolve_colab_proxy_url() if proxy_url is None else proxy_url
    try:
        status, _ = _http_json_request(
            "GET",
            f"{ep['url']}/api/status",
            params=_auth_params(ep["token"]),
            proxy_url=eff_proxy,
            timeout=timeout,
            retries=1,
        )
        return status == 200
    except RuntimeNotFoundError:
        return False
    except (RuntimeAuthError, RuntimeTransportError, ValueError):
        return None


def remote_file_exists(
    endpoint: dict[str, Any],
    remote_path: str,
    *,
    proxy_url: str = "",
    timeout: float = 10.0,
) -> bool:
    """Return True if remote_path exists as a non-empty file on the runtime."""
    try:
        _, data = _http_json_request(
            "GET",
            _contents_url(endpoint["url"], remote_path),
            params=_auth_params(endpoint["token"], {"content": "0"}),
            proxy_url=proxy_url,
            timeout=timeout,
            retries=2,
        )
        if not isinstance(data, dict) or data.get("type") == "directory":
            return False
        size = data.get("size")
        if size is None:
            return True
        try:
            return int(size) > 0
        except (TypeError, ValueError):
            return False
    except RuntimeNotFoundError:
        return False


def upload_file(
    session: str,
    local_path: str | Path,
    remote_path: str,
    *,
    account: str = "",
    cache_sha: str = "",
    pool_dir: str | Path | None = None,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TRANSFER_TIMEOUT_SEC,
    retries: int = 3,
) -> dict[str, Any]:
    """Upload a local file directly over HTTPS with retries and optional remote SHA-256 dedup cache."""
    ep = resolve_session_endpoint(session, account=account, pool_dir=pool_dir)
    if ep is None:
        return {"ok": False, "fallback": True, "reason": "no fresh direct runtime endpoint"}
    src = Path(local_path)
    if not src.is_file():
        return {"ok": False, "fallback": False, "reason": f"local file not found: {src}"}
    eff_proxy = resolve_colab_proxy_url() if proxy_url is None else proxy_url
    try:
        raw_sha = str(cache_sha or "").strip().lower()
        sha_clean = raw_sha if re.fullmatch(r"[0-9a-f]{8,64}", raw_sha) else ""
        if sha_clean:
            cache_remote = f"/content/_cache/bundle_{sha_clean}.tar.gz"
            if remote_file_exists(ep, cache_remote, proxy_url=eff_proxy, timeout=10.0):
                return {"ok": True, "cached": True, "remote_path": cache_remote, "bytes": 0}
            target_remote = cache_remote
        else:
            target_remote = str(remote_path)
        parent = str(Path(target_remote).parent).replace("\\", "/")
        if parent and parent not in {".", "/"}:
            ensure_remote_dir(ep, parent, proxy_url=eff_proxy, timeout=15.0)
        raw_bytes = src.read_bytes()
        payload = {
            "name": target_remote.rstrip("/").split("/")[-1],
            "path": target_remote.lstrip("/"),
            "type": "file",
            "format": "base64",
            "content": base64.b64encode(raw_bytes).decode("ascii"),
            "chunk": 1,
        }
        _http_json_request(
            "PUT",
            _contents_url(ep["url"], target_remote),
            params=_auth_params(ep["token"]),
            json_body=payload,
            proxy_url=eff_proxy,
            timeout=timeout,
            retries=retries,
        )
        return {"ok": True, "cached": False, "remote_path": target_remote, "bytes": len(raw_bytes)}
    except RuntimeAuthError as exc:
        return {"ok": False, "fallback": True, "reason": str(exc)}
    except (RuntimeTransportError, RuntimeNotFoundError, OSError) as exc:
        return {"ok": False, "fallback": True, "reason": str(exc)}


def download_file(
    session: str,
    remote_path: str,
    local_path: str | Path,
    *,
    account: str = "",
    pool_dir: str | Path | None = None,
    proxy_url: str | None = None,
    timeout: float = 60.0,
    retries: int = 3,
) -> dict[str, Any]:
    """Download a remote file directly over HTTPS with explicit timeout, retries, and atomic write."""
    ep = resolve_session_endpoint(session, account=account, pool_dir=pool_dir)
    if ep is None:
        return {"ok": False, "fallback": True, "reason": "no fresh direct runtime endpoint"}
    eff_proxy = resolve_colab_proxy_url() if proxy_url is None else proxy_url
    try:
        _, data = _http_json_request(
            "GET",
            _contents_url(ep["url"], remote_path),
            params=_auth_params(ep["token"], {"content": "1"}),
            proxy_url=eff_proxy,
            timeout=timeout,
            retries=retries,
        )
        if not isinstance(data, dict) or data.get("type") == "directory":
            return {"ok": False, "fallback": False, "reason": f"remote path is a directory or invalid: {remote_path}"}
        content = data.get("content")
        if content is None:
            return {"ok": False, "fallback": True, "reason": f"remote file returned null content: {remote_path}"}
        fmt = str(data.get("format") or "")
        if fmt == "base64":
            blob = base64.b64decode(content, validate=True)
        elif fmt == "json":
            blob = json.dumps(content, indent=2).encode("utf-8")
        else:
            blob = str(content).encode("utf-8")
        dst = Path(local_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + f".{os.getpid()}.tmp")
        try:
            tmp.write_bytes(blob)
            tmp.replace(dst)
        finally:
            tmp.unlink(missing_ok=True)
        return {"ok": True, "bytes": len(blob), "local_path": str(dst)}
    except RuntimeNotFoundError as exc:
        return {"ok": False, "fallback": False, "not_found": True, "reason": str(exc)}
    except (RuntimeAuthError, RuntimeTransportError, OSError, ValueError) as exc:
        return {"ok": False, "fallback": True, "reason": str(exc)}


def check_colab_proxy_health(
    *,
    proxy_url: str | None = None,
    url: str = DEFAULT_PROXY_CHECK_URL,
    timeout: float = 4.0,
    cache_ttl: float = DEFAULT_PROXY_CACHE_TTL_SEC,
    force: bool = False,
) -> dict[str, Any]:
    """Fast cached TLS/HTTP preflight to distinguish proxy/network outage from Colab GPU capacity."""
    if "PYTEST_CURRENT_TEST" in os.environ and not force and not os.environ.get("COLAB_HUB_FORCE_PROXY_CHECK"):
        return {"ok": True, "skipped": True, "latency_ms": 0.0, "status": 200, "proxy": "", "error": ""}
    eff_proxy = resolve_colab_proxy_url() if proxy_url is None else proxy_url
    cache_key = f"{eff_proxy}|{url}"
    now = time.monotonic()
    if not force and cache_ttl > 0 and cache_key in _PROXY_HEALTH_CACHE:
        ts, cached = _PROXY_HEALTH_CACHE[cache_key]
        if (now - ts) < cache_ttl:
            return dict(cached)
    t0 = time.monotonic()
    try:
        opener = _build_url_opener(eff_proxy)
        req = Request(url, headers={"User-Agent": "rds-colab-preflight/1.0"}, method="HEAD")
        with opener.open(req, timeout=float(timeout)) as resp:
            status = int(getattr(resp, "status", 200))
        latency = round((time.monotonic() - t0) * 1000.0, 1)
        result = {"ok": status < 500, "latency_ms": latency, "status": status, "proxy": eff_proxy, "error": ""}
    except HTTPError as exc:
        latency = round((time.monotonic() - t0) * 1000.0, 1)
        code = int(exc.code)
        # 2xx/3xx/4xx proves TCP+TLS+Google edge are reachable; only 5xx indicates upstream/proxy trouble.
        result = {"ok": code < 500, "latency_ms": latency, "status": code, "proxy": eff_proxy, "error": "" if code < 500 else f"HTTP {code}"}
    except (URLError, TimeoutError, socket.timeout, ssl.SSLError, OSError, ValueError) as exc:
        latency = round((time.monotonic() - t0) * 1000.0, 1)
        result = {"ok": False, "latency_ms": latency, "status": 0, "proxy": eff_proxy, "error": f"{type(exc).__name__}: {exc}"}
    if len(_PROXY_HEALTH_CACHE) >= 64:
        _PROXY_HEALTH_CACHE.clear()
    _PROXY_HEALTH_CACHE[cache_key] = (now, result)
    return dict(result)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lock-free direct Colab Runtime HTTPS data plane")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ping = sub.add_parser("ping")
    p_ping.add_argument("--session", required=True)
    p_ping.add_argument("--account", default="")
    p_ping.add_argument("--pool-dir", default="")
    p_ping.add_argument("--timeout", type=float, default=DEFAULT_PING_TIMEOUT_SEC)

    p_up = sub.add_parser("upload")
    p_up.add_argument("--session", required=True)
    p_up.add_argument("--local", required=True)
    p_up.add_argument("--remote", required=True)
    p_up.add_argument("--account", default="")
    p_up.add_argument("--cache-sha", default="")
    p_up.add_argument("--pool-dir", default="")
    p_up.add_argument("--timeout", type=float, default=DEFAULT_TRANSFER_TIMEOUT_SEC)
    p_up.add_argument("--retries", type=int, default=3)

    p_dl = sub.add_parser("download")
    p_dl.add_argument("--session", required=True)
    p_dl.add_argument("--remote", required=True)
    p_dl.add_argument("--local", required=True)
    p_dl.add_argument("--account", default="")
    p_dl.add_argument("--pool-dir", default="")
    p_dl.add_argument("--timeout", type=float, default=60.0)
    p_dl.add_argument("--retries", type=int, default=3)

    p_px = sub.add_parser("proxy-check")
    p_px.add_argument("--proxy", default="")
    p_px.add_argument("--timeout", type=float, default=4.0)
    p_px.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "ping":
        res = ping_session(args.session, account=args.account, pool_dir=args.pool_dir or None, timeout=args.timeout)
        print(json.dumps({"alive": res}))
        return 0 if res is True else (3 if res is False else 2)
    if args.cmd == "upload":
        res = upload_file(
            args.session,
            args.local,
            args.remote,
            account=args.account,
            cache_sha=args.cache_sha,
            pool_dir=args.pool_dir or None,
            timeout=args.timeout,
            retries=args.retries,
        )
        print(json.dumps(res, ensure_ascii=False))
        if res.get("ok"):
            return 0
        return 2 if res.get("fallback") else 1
    if args.cmd == "download":
        res = download_file(
            args.session,
            args.remote,
            args.local,
            account=args.account,
            pool_dir=args.pool_dir or None,
            timeout=args.timeout,
            retries=args.retries,
        )
        print(json.dumps(res, ensure_ascii=False))
        if res.get("ok"):
            return 0
        return 2 if res.get("fallback") else 1
    if args.cmd == "proxy-check":
        res = check_colab_proxy_health(proxy_url=args.proxy or None, timeout=args.timeout, force=True)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
