"""Асинхронный клиент Moodle Web Services REST API."""
from __future__ import annotations

import asyncio
import logging
import random
import urllib.parse
from typing import Any

import httpx

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class MoodleError(Exception):
    """Ошибка, которую вернул сам Moodle (exception/errorcode)."""

    def __init__(self, errorcode: str, message: str = "", wsfunction: str = ""):
        super().__init__(f"{wsfunction}: {errorcode}: {message}")
        self.errorcode = errorcode
        self.message = message
        self.wsfunction = wsfunction


class TokenInvalidError(MoodleError):
    """Токен протух или отозван."""


class MoodleUnavailableError(Exception):
    """Сеть/таймауты/5xx после всех ретраев."""


TOKEN_ERRORCODES = {"invalidtoken", "invalidtokenexception"}


def flatten(params: dict, prefix: str = "") -> list[tuple[str, str]]:
    """Moodle REST ждёт массивы как a[0]=x, объекты как a[0][name]=x."""
    out: list[tuple[str, str]] = []
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            out.extend(flatten(value, name))
        elif isinstance(value, (list, tuple)):
            out.extend(flatten(dict(enumerate(value)), name))
        elif isinstance(value, bool):
            out.append((name, "1" if value else "0"))
        elif value is None:
            continue
        else:
            out.append((name, str(value)))
    return out


class MoodleClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        concurrency: int = 4,
        timeout: float = 40.0,
        max_attempts: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.max_attempts = max_attempts
        self._sem = asyncio.Semaphore(concurrency)
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=15.0),
            headers={"User-Agent": "moodle-notify-bot/1.0"},
            transport=transport,
            follow_redirects=True,
        )
        self.site_info: dict[str, Any] = {}
        self.functions: set[str] = set()
        self.calls = 0

    @property
    def userid(self) -> int:
        return int(self.site_info.get("userid", 0))

    def has(self, fn: str) -> bool:
        return fn in self.functions

    async def close(self) -> None:
        await self._http.aclose()

    async def load_site_info(self) -> dict:
        info = await self.call("core_webservice_get_site_info")
        if not isinstance(info, dict) or "userid" not in info:
            raise MoodleError("badresponse", "core_webservice_get_site_info вернул неожиданный ответ")
        self.site_info = info
        self.functions = {f["name"] for f in info.get("functions", []) if isinstance(f, dict)}
        return info

    async def call(self, wsfunction: str, **params: Any) -> Any:
        body = urllib.parse.urlencode([
            ("wstoken", self.token),
            ("wsfunction", wsfunction),
            ("moodlewsrestformat", "json"),
            *flatten(params),
        ])
        url = f"{self.base_url}/webservice/rest/server.php"
        last_exc: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            async with self._sem:
                try:
                    self.calls += 1
                    resp = await self._http.post(
                        url, content=body, headers={"Content-Type": "application/x-www-form-urlencoded"}
                    )
                except (httpx.TransportError, httpx.TimeoutException) as e:
                    last_exc = e
                    log.warning("%s: сетевая ошибка %s (попытка %d)", wsfunction, type(e).__name__, attempt)
                else:
                    if resp.status_code in RETRY_STATUS:
                        last_exc = MoodleUnavailableError(f"HTTP {resp.status_code}")
                        log.warning("%s: HTTP %d (попытка %d)", wsfunction, resp.status_code, attempt)
                    elif resp.status_code >= 400:
                        raise MoodleUnavailableError(f"{wsfunction}: HTTP {resp.status_code}")
                    else:
                        try:
                            payload = resp.json()
                        except ValueError:
                            last_exc = MoodleUnavailableError("ответ не JSON")
                            log.warning("%s: ответ не JSON (попытка %d)", wsfunction, attempt)
                        else:
                            return self._check(payload, wsfunction)
            if attempt < self.max_attempts:
                delay = min(30.0, 2 ** (attempt - 1)) + random.uniform(0, 0.5)
                await asyncio.sleep(delay)
        raise MoodleUnavailableError(f"{wsfunction}: {last_exc}")

    @staticmethod
    def _check(payload: Any, wsfunction: str) -> Any:
        if isinstance(payload, dict) and "exception" in payload:
            code = str(payload.get("errorcode") or "unknown")
            msg = str(payload.get("message") or "")
            if code in TOKEN_ERRORCODES:
                raise TokenInvalidError(code, msg, wsfunction)
            raise MoodleError(code, msg, wsfunction)
        return payload
