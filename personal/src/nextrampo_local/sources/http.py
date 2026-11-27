"""Polite HTTP client: per-host spacing, bounded retries, robots.txt, no secret leaks."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from nextrampo_local.sources.base import SourceError

DEFAULT_USER_AGENT = "NexTrampoLocal/0.1 (personal use)"
MAX_BACKOFF_SECONDS = 60.0
SECRET_PARAMS = frozenset(
    {"app_key", "app_id", "api_key", "apikey", "key", "token", "access_token", "secret"}
)

log = logging.getLogger(__name__)


def redact_url(url: Any) -> str:
    """Return `url` as text with the values of secret query parameters masked."""
    text = str(url)
    try:
        parts = urlsplit(text)
    except ValueError:
        return "<url>"
    if not parts.query:
        return text
    query = [
        (k, "***" if k.lower() in SECRET_PARAMS else v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def safe_location(url: Any) -> str:
    """host + path only (no query string), safe for error messages."""
    parts = urlsplit(str(url))
    return f"{parts.netloc}{parts.path}"


class _RedactSecretsFilter(logging.Filter):
    """httpx logs every request URL at INFO level; mask API keys before it is emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(
                redact_url(a) if isinstance(a, httpx.URL | str) and "?" in str(a) else a
                for a in record.args
            )
        return True


def _install_log_filter() -> None:
    logger = logging.getLogger("httpx")
    if not any(isinstance(f, _RedactSecretsFilter) for f in logger.filters):
        logger.addFilter(_RedactSecretsFilter())


_install_log_filter()


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    return max(0.0, when.timestamp() - time.time())


class PoliteClient:
    """Synchronous HTTP client that keeps a minimum interval between requests per host,
    retries 429/5xx/connection errors with exponential backoff (honoring Retry-After,
    capped at 60 s) and raises `SourceError` with PT messages that never include the
    query string (where API keys live)."""

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        min_interval_seconds: float = 1.0,
        max_retries: int = 3,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self.user_agent = user_agent
        self.min_interval_seconds = max(0.0, float(min_interval_seconds))
        self.max_retries = max(0, int(max_retries))
        self._sleep = sleep
        self._clock = time.monotonic
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._client = httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )

    # ------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ internals

    def _wait_turn(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None and self.min_interval_seconds > 0:
            remaining = self.min_interval_seconds - (self._clock() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = self._clock()

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        hinted = _parse_retry_after(retry_after)
        delay = hinted if hinted is not None else float(2**attempt)
        return min(delay, MAX_BACKOFF_SECONDS)

    def _send(self, url: str, params: dict | None, *, accept: str | None) -> httpx.Response:
        """GET with spacing and retries. Returns any non-retryable response (incl. 4xx)."""
        host = urlsplit(url).netloc.lower()
        where = safe_location(url)
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {"Accept": accept} if accept else None
        attempt = 0
        while True:
            self._wait_turn(host)
            try:
                response = self._client.get(url, params=clean_params, headers=headers)
            except httpx.TransportError as exc:
                if attempt >= self.max_retries:
                    raise SourceError(
                        f"Falha de conexão ao acessar {where} após {attempt + 1} tentativa(s) "
                        f"({type(exc).__name__})."
                    ) from None
                delay = self._backoff(attempt, None)
            else:
                status = response.status_code
                if status != 429 and status < 500:
                    return response
                if attempt >= self.max_retries:
                    raise SourceError(
                        f"{where} respondeu HTTP {status} após {attempt + 1} tentativa(s)."
                    )
                delay = self._backoff(attempt, response.headers.get("Retry-After"))
                response.close()
            log.info("Nova tentativa em %.1fs para %s", delay, where)
            self._sleep(delay)
            attempt += 1

    # ------------------------------------------------------------------ public API

    def get(
        self, url: str, params: dict | None = None, accept: str | None = None
    ) -> httpx.Response:
        """GET returning the successful response; raises SourceError on HTTP >= 400."""
        response = self._send(url, params, accept=accept)
        if response.status_code >= 400:
            raise SourceError(f"{safe_location(url)} respondeu HTTP {response.status_code}.")
        return response

    def get_json(self, url: str, params: dict | None = None) -> Any:
        response = self.get(url, params, accept="application/json")
        try:
            return response.json()
        except ValueError:
            raise SourceError(f"Resposta de {safe_location(url)} não é um JSON válido.") from None

    def get_text(self, url: str, params: dict | None = None) -> str:
        return self.get(url, params).text

    def allowed_by_robots(self, url: str) -> bool:
        """robots.txt check for `url` (cached per host). Missing robots.txt (4xx) means
        allowed; 401/403, server or network errors mean not allowed (conservative)."""
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return False
        key = f"{parts.scheme}://{parts.netloc.lower()}"
        if key not in self._robots:
            self._robots[key] = self._load_robots(f"{key}/robots.txt")
        parser = self._robots[key]
        if parser is None:
            return False
        return parser.can_fetch(self.user_agent, url)

    def _load_robots(self, robots_url: str) -> RobotFileParser | None:
        parser = RobotFileParser(robots_url)
        try:
            response = self._send(robots_url, None, accept="text/plain")
        except SourceError:
            return None
        status = response.status_code
        if status in (401, 403):
            parser.disallow_all = True
        elif status >= 400:
            parser.allow_all = True
        else:
            parser.parse(response.text.splitlines())
        return parser
