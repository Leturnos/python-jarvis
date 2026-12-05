import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

import certifi

from core.infra.logger_config import logger
from core.shared.errors import SecurityError

DEFAULT_ENDPOINTS: list[tuple[str, int]] = [
    ("8.8.8.8", 53),
    ("1.1.1.1", 53),
    ("1.1.1.1", 443),
    ("8.8.8.8", 443),
]

POSITIVE_CACHE_TTL_SECONDS: float = 10.0
_cache_lock = threading.Lock()
_last_online_monotonic: float = 0.0


def reset_connectivity_cache() -> None:
    """Clears the cached positive connectivity timestamp."""
    global _last_online_monotonic
    with _cache_lock:
        _last_online_monotonic = 0.0


def _check_socket(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (TimeoutError, OSError):
        return False


def _check_endpoints(
    endpoints: list[tuple[str, int]], per_endpoint_timeout: float, max_duration: float
) -> bool:
    start_time = time.monotonic()
    for host, port in endpoints:
        remaining = max_duration - (time.monotonic() - start_time)
        if remaining <= 0:
            break
        timeout = min(per_endpoint_timeout, remaining)
        if _check_socket(host, port, timeout):
            return True
    return False


def check_internet_connection_async(
    host: str | None = None,
    port: int | None = None,
    timeout: float = 0.5,
    use_cache: bool = True,
) -> bool:
    """Checks internet connectivity asynchronously using a background thread.

    If host and port are explicitly specified, tests only that target.
    Otherwise, tests redundant public DNS and HTTPS endpoints (Google & Cloudflare)
    and reuses recent positive results for POSITIVE_CACHE_TTL_SECONDS to avoid
    redundant socket handshakes across consecutive LLM requests.
    Guarantees non-blocking execution for caller threads.
    """
    global _last_online_monotonic
    is_default_probe = host is None and port is None

    if use_cache and is_default_probe:
        with _cache_lock:
            if (
                _last_online_monotonic > 0.0
                and (time.monotonic() - _last_online_monotonic)
                < POSITIVE_CACHE_TTL_SECONDS
            ):
                return True

    if host is not None and port is not None:
        endpoints = [(host, port)]
    elif host is not None:
        endpoints = [(host, 53 if port is None else port)]
    elif port is not None:
        endpoints = [("8.8.8.8", port)]
    else:
        endpoints = DEFAULT_ENDPOINTS

    per_endpoint_timeout = min(timeout, max(0.12, timeout / len(endpoints)))

    result_box: list[bool] = [False]
    done = threading.Event()

    def _run_probe() -> None:
        try:
            result_box[0] = _check_endpoints(endpoints, per_endpoint_timeout, timeout)
        except Exception as exc:
            logger.debug(f"Network check probe error: {exc}")
            result_box[0] = False
        finally:
            done.set()

    try:
        probe_thread = threading.Thread(
            target=_run_probe, daemon=True, name="NetCheckProbe"
        )
        probe_thread.start()
        completed = done.wait(timeout=timeout + 0.15)
        is_online = result_box[0] if completed else False
        if is_default_probe:
            with _cache_lock:
                _last_online_monotonic = time.monotonic() if is_online else 0.0
        return is_online
    except Exception as e:
        logger.debug(f"Network check exception: {e}")
        if is_default_probe:
            with _cache_lock:
                _last_online_monotonic = 0.0
        return False


def get_ssl_context() -> ssl.SSLContext:
    """Returns an SSLContext configured with certifi CA bundle."""
    try:
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def parse_content_length(headers: Any) -> int:
    """Safely parses Content-Length header, returning 0 if absent, empty, or invalid."""
    if headers is None:
        return 0
    raw = headers.get("Content-Length") if hasattr(headers, "get") else None
    if raw is None or isinstance(raw, bool):
        return 0
    raw_str = str(raw).strip()
    if not raw_str:
        return 0
    try:
        value = int(raw_str)
        return value if value >= 0 else 0
    except (ValueError, TypeError):
        return 0


def _validate_https_url(url: str, url_validator: Callable[[str], bool]) -> None:
    """Validates HTTPS scheme, absence of userinfo, port 443, and caller allowlist."""
    if not url or not isinstance(url, str):
        raise SecurityError("URL vazia ou inválida bloqueada.")
    clean_url = url.strip()
    if not clean_url or any(ord(c) < 32 or ord(c) == 127 for c in clean_url):
        raise SecurityError("URL com caracteres de controle bloqueada.")

    parsed = urllib.parse.urlparse(clean_url)
    if parsed.scheme.lower() != "https":
        raise SecurityError(
            f"Protocolo inseguro ou não suportado bloqueado: {parsed.scheme!r}"
        )
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    ):
        raise SecurityError(
            "Credenciais embutidas na URL (userinfo) não são permitidas."
        )
    if not parsed.hostname:
        raise SecurityError("URL sem hostname válido bloqueada.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SecurityError("Porta inválida na URL bloqueada.") from exc
    if port is not None and port != 443:
        raise SecurityError(f"Porta não padrão bloqueada para HTTPS: {port}")

    if not url_validator(clean_url):
        raise SecurityError(f"URL não confiável bloqueada: {clean_url}")


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates every redirect hop against HTTPS/host policy before connecting."""

    def __init__(
        self, url_validator: Callable[[str], bool], max_redirects: int = 5
    ) -> None:
        super().__init__()
        self._url_validator = url_validator
        self._max_redirects = max_redirects

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        visited = getattr(req, "redirect_dict", None)
        if isinstance(visited, dict) and len(visited) >= self._max_redirects:
            raise urllib.error.HTTPError(
                req.full_url, code, self.inf_msg + msg, headers, fp
            )
        if self._max_redirects <= 0:
            raise urllib.error.HTTPError(
                req.full_url, code, self.inf_msg + msg, headers, fp
            )
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        _validate_https_url(resolved_url, self._url_validator)
        return super().redirect_request(req, fp, code, msg, headers, resolved_url)

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        raw_location = None
        if headers is not None:
            raw_location = headers.get("location") or headers.get("uri")
        if raw_location:
            parsed_loc = urllib.parse.urlparse(str(raw_location).strip())
            if parsed_loc.scheme and parsed_loc.scheme.lower() != "https":
                if fp is not None:
                    try:
                        fp.close()
                    except Exception:
                        pass
                raise SecurityError(
                    f"Redirecionamento para protocolo inseguro bloqueado: {parsed_loc.scheme!r}"
                )
        try:
            return super().http_error_302(req, fp, code, msg, headers)
        except SecurityError:
            if fp is not None:
                try:
                    fp.close()
                except Exception:
                    pass
            raise

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class _ValidatedHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPS-only handler validating the request URL before opening a socket."""

    def __init__(
        self,
        url_validator: Callable[[str], bool],
        context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(context=context or get_ssl_context())
        self._url_validator = url_validator

    def https_open(self, req: urllib.request.Request) -> Any:
        _validate_https_url(req.full_url, self._url_validator)
        return super().https_open(req)


class _ValidatedHTTPSOpener(urllib.request.OpenerDirector):
    """OpenerDirector that enforces URL validation before dispatching requests."""

    def __init__(self, url_validator: Callable[[str], bool]) -> None:
        super().__init__()
        self._url_validator = url_validator

    def open(
        self,
        fullurl: urllib.request.Request | str,
        data: Any = None,
        timeout: float | None = None,
    ) -> Any:
        url_str = (
            fullurl.full_url
            if isinstance(fullurl, urllib.request.Request)
            else str(fullurl)
        )
        _validate_https_url(url_str, self._url_validator)
        if timeout is None:
            return super().open(fullurl, data=data)
        return super().open(fullurl, data=data, timeout=timeout)


def build_validated_https_opener(
    url_validator: Callable[[str], bool],
    max_redirects: int = 5,
) -> urllib.request.OpenerDirector:
    """Builds an HTTPS-only OpenerDirector that validates URLs and each redirect hop pre-connect."""
    if max_redirects < 0:
        raise ValueError("max_redirects must be non-negative")

    opener = _ValidatedHTTPSOpener(url_validator)
    opener.add_handler(urllib.request.ProxyHandler())
    opener.add_handler(urllib.request.UnknownHandler())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(
        _ValidatedRedirectHandler(url_validator, max_redirects=max_redirects)
    )
    opener.add_handler(_ValidatedHTTPSHandler(url_validator, context=get_ssl_context()))
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    return opener
