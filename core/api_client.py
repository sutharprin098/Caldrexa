# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Secure, bounded HTTP client used by workflow API nodes.

The workflow engine is allowed to call public APIs, but a workflow must never
turn the Caldrexa server into an unrestricted SSRF proxy.  This module keeps
the policy in one place so every node and API probe gets the same behavior.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterable, Optional


class ApiRequestError(RuntimeError):
    """A safe, user-facing API request failure."""


class CircuitOpenError(ApiRequestError):
    """The endpoint is temporarily suspended after repeated failures."""


class CircuitBreaker:
    """Thread-safe failure circuit for unstable external providers."""

    def __init__(self, threshold: int = 5, cooldown_seconds: float = 30.0):
        import threading
        self.threshold = max(1, int(threshold))
        self.cooldown_seconds = max(0.1, float(cooldown_seconds))
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at = 0.0

    def before_call(self) -> None:
        with self._lock:
            if self._opened_at and time.monotonic() - self._opened_at < self.cooldown_seconds:
                raise CircuitOpenError("External API circuit is open; retry after the cooldown")
            if self._opened_at:
                self._opened_at = 0.0
                self._failures = 0

    def success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = 0.0

    def failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.threshold:
                self._opened_at = time.monotonic()

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at and time.monotonic() - self._opened_at < self.cooldown_seconds:
                return "open"
            return "closed"


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _allowed_hosts() -> set[str]:
    return {
        item.strip().lower().rstrip(".")
        for item in os.environ.get("CALDREXA_API_HOST_ALLOWLIST", "").split(",")
        if item.strip()
    }


_NAT64_WELL_KNOWN_NET = ipaddress.IPv6Network("64:ff9b::/96")


def _is_private_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_WELL_KNOWN_NET:
        ip = ipaddress.IPv4Address(ip.packed[-4:])
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_url(url: str) -> urllib.parse.ParseResult:
    """Validate URL and resolve DNS before a request is opened.

    Private addresses are intentionally opt-in.  A deployment that needs an
    internal API must set an exact host allowlist or explicitly enable private
    API hosts; arbitrary private IPs are never accepted by default.
    """
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ApiRequestError("API URL must use http:// or https://")
    if not parsed.hostname:
        raise ApiRequestError("API URL must include a hostname")
    if parsed.username or parsed.password:
        raise ApiRequestError("API URL must not contain embedded credentials")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ApiRequestError("API URL contains an invalid port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ApiRequestError("API URL contains an invalid port")

    host = parsed.hostname.rstrip(".").lower()
    allowed = _allowed_hosts()
    explicitly_allowed = host in allowed or any(host.endswith("." + suffix) for suffix in allowed)
    if explicitly_allowed or _env_bool("CALDREXA_ALLOW_PRIVATE_API_HOSTS"):
        return parsed

    try:
        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(host, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        }
    except socket.gaierror as exc:
        raise ApiRequestError(f"API hostname could not be resolved: {host}") from exc
    if not addresses:
        raise ApiRequestError(f"API hostname has no usable address: {host}")
    if any(_is_private_address(address) for address in addresses):
        raise ApiRequestError(
            f"API host '{host}' resolves to a private or reserved address; "
            "add it to CALDREXA_API_HOST_ALLOWLIST for an intentional internal integration"
        )
    return parsed


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        parsed_new = validate_url(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            parsed_old = urllib.parse.urlparse(req.full_url)
            if (parsed_old.scheme.lower(), parsed_old.netloc.lower()) != (parsed_new.scheme.lower(), parsed_new.netloc.lower()):
                for h_name in list(redirected.headers.keys()):
                    if h_name.lower() in {"authorization", "x-api-key", "cookie", "proxy-authorization"}:
                        redirected.remove_header(h_name)
        return redirected


def _read_bounded(response: Any, max_bytes: int) -> bytes:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise ApiRequestError(f"API response exceeds the {max_bytes} byte limit")
        except ValueError:
            pass
    chunks = []
    total = 0
    while True:
        chunk = response.read(min(64 * 1024, max_bytes - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ApiRequestError(f"API response exceeds the {max_bytes} byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _retry_delay(response: Optional[Any], attempt: int) -> float:
    if response is not None:
        try:
            retry_after = float(response.headers.get("Retry-After", ""))
            return min(max(retry_after, 0.0), 10.0)
        except (TypeError, ValueError):
            pass
    return min(0.25 * (2 ** attempt), 4.0)


def request_json(
    url: str,
    *,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Any] = None,
    timeout: Optional[float] = None,
    max_response_bytes: Optional[int] = None,
    retries: Optional[int] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    circuit_breaker: Optional[CircuitBreaker] = None,
) -> Dict[str, Any]:
    """Perform a bounded request and return a normalized response envelope."""
    parsed = validate_url(url)
    method = (method or "GET").upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}:
        raise ApiRequestError(f"Unsupported HTTP method: {method}")
    request_headers = {"User-Agent": "Caldrexa/1.0", **(headers or {})}
    payload = None
    if body is not None and method not in {"GET", "HEAD"}:
        if isinstance(body, (dict, list)):
            payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, bytes):
            payload = body
        else:
            payload = str(body).encode("utf-8")
    try:
        timeout_value = min(max(float(timeout or os.environ.get("CALDREXA_API_TIMEOUT", "25")), 1.0), 120.0)
        response_limit = min(max(int(max_response_bytes or os.environ.get("CALDREXA_API_MAX_RESPONSE_BYTES", 10 * 1024 * 1024)), 1024), 50 * 1024 * 1024)
        retry_count = min(max(int(retries if retries is not None else os.environ.get("CALDREXA_API_RETRIES", "2")), 0), 5)
    except (TypeError, ValueError) as exc:
        raise ApiRequestError("API timeout, response limit, and retries must be numeric") from exc
    opener = urllib.request.build_opener(_SafeRedirectHandler())

    for attempt in range(retry_count + 1):
        if cancel_check and cancel_check():
            raise ApiRequestError("API request cancelled")
        if circuit_breaker:
            circuit_breaker.before_call()
        req = urllib.request.Request(parsed.geturl(), data=payload, headers=request_headers, method=method)
        response = None
        try:
            response = opener.open(req, timeout=timeout_value)
            raw = _read_bounded(response, response_limit)
            status = int(getattr(response, "status", response.getcode()))
            content_type = (response.headers.get("Content-Type") or "").lower()
            text = raw.decode("utf-8", errors="replace")
            try:
                data = json.loads(text) if text.strip() else None
            except json.JSONDecodeError:
                data = {"text": text}
            if circuit_breaker:
                circuit_breaker.success()
            return {"status_code": status, "content_type": content_type, "data": data, "bytes": len(raw), "url": parsed.geturl()}
        except urllib.error.HTTPError as exc:
            retryable = exc.code in {408, 425, 429} or 500 <= exc.code <= 599
            if retryable and attempt < retry_count:
                if circuit_breaker:
                    circuit_breaker.failure()
                time.sleep(_retry_delay(exc, attempt))
                continue
            detail = exc.read(512).decode("utf-8", errors="replace") if exc.fp else ""
            if circuit_breaker and retryable:
                circuit_breaker.failure()
            raise ApiRequestError(f"API returned HTTP {exc.code}" + (f": {detail[:200]}" if detail else "")) from exc
        except (urllib.error.URLError, TimeoutError, OSError, ApiRequestError) as exc:
            if isinstance(exc, ApiRequestError) and "response exceeds" in str(exc).lower():
                raise
            if attempt < retry_count:
                if circuit_breaker:
                    circuit_breaker.failure()
                time.sleep(_retry_delay(response, attempt))
                continue
            if circuit_breaker:
                circuit_breaker.failure()
            if isinstance(exc, ApiRequestError):
                raise
            raise ApiRequestError(f"API request failed: {str(exc)[:240]}") from exc
        finally:
            if response is not None:
                response.close()


def request_bytes(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: Optional[float] = None,
    max_response_bytes: Optional[int] = None,
    retries: Optional[int] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Perform a bounded SSRF-protected download without decoding its body."""
    parsed = validate_url(url)
    request_headers = {"User-Agent": "Caldrexa/1.0", **(headers or {})}
    timeout_value = min(max(float(timeout or os.environ.get("CALDREXA_API_TIMEOUT", "25")), 1.0), 120.0)
    response_limit = min(max(int(max_response_bytes or os.environ.get("CALDREXA_API_MAX_RESPONSE_BYTES", 10 * 1024 * 1024)), 1024), 50 * 1024 * 1024)
    retry_count = min(max(int(retries if retries is not None else os.environ.get("CALDREXA_API_RETRIES", "2")), 0), 5)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    for attempt in range(retry_count + 1):
        if cancel_check and cancel_check():
            raise ApiRequestError("API request cancelled")
        req = urllib.request.Request(parsed.geturl(), headers=request_headers, method="GET")
        response = None
        try:
            response = opener.open(req, timeout=timeout_value)
            raw = _read_bounded(response, response_limit)
            status = int(getattr(response, "status", response.getcode()))
            content_type = (response.headers.get("Content-Type") or "").lower()
            return {"status_code": status, "content_type": content_type, "data": raw,
                    "bytes": len(raw), "url": parsed.geturl()}
        except urllib.error.HTTPError as exc:
            retryable = exc.code in {408, 425, 429} or 500 <= exc.code <= 599
            if retryable and attempt < retry_count:
                time.sleep(_retry_delay(exc, attempt))
                continue
            raise ApiRequestError(f"API returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ApiRequestError) as exc:
            if isinstance(exc, ApiRequestError) and "response exceeds" in str(exc).lower():
                raise
            if attempt < retry_count:
                time.sleep(_retry_delay(response, attempt))
                continue
            if isinstance(exc, ApiRequestError):
                raise
            raise ApiRequestError(f"API request failed: {str(exc)[:240]}") from exc
        finally:
            if response is not None:
                response.close()


def extract_path(value: Any, path: str) -> Any:
    """Extract dotted keys and list indexes without evaluating expressions."""
    current = value
    for part in (path or "").strip(".").split("."):
        if not part:
            continue
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current
