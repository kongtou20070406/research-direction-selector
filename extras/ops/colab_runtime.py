"""Thin CLI and compatibility facade delegating to `extras.ops.colab.runtime`."""

from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from extras.ops.colab import runtime as _impl  # noqa: E402
from extras.ops.colab.runtime import (  # noqa: E402, F401
    DEFAULT_CONNECT_TIMEOUT_SEC, DEFAULT_PING_TIMEOUT_SEC, DEFAULT_PROXY_CACHE_TTL_SEC,
    DEFAULT_PROXY_CHECK_URL, DEFAULT_TOKEN_MARGIN_SEC, DEFAULT_TRANSFER_TIMEOUT_SEC,
    RETRYABLE_HTTP_CODES, RuntimeAuthError, RuntimeNotFoundError, RuntimeTransportError,
    _build_url_opener, _contents_url, _http_json_request, _parse_iso_timestamp, _wsl_home_unc,
    check_colab_proxy_health, download_file, ensure_remote_dir, main, ping_session,
    rds_profile, remote_file_exists, resolve_colab_proxy_url, resolve_pool_config_dir,
    resolve_session_endpoint, token_is_fresh, upload_file,
)

if __name__ not in {"__main__", "<run_path>"}:
    sys.modules[__name__] = _impl

if __name__ == "__main__":
    raise SystemExit(main())
