"""Talks to SolarCast's ingest door (contract v1). Outbound HTTPS only."""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from .const import API_PATH, CLIENT_NAME


class SolarCastError(Exception):
    """Anything that went wrong talking to SolarCast."""


class CannotConnect(SolarCastError):
    """SolarCast couldn't be reached, or answered with a server error. Worth trying again later."""


class KeyRefused(SolarCastError):
    """SolarCast doesn't accept this station's key any more (401/403): it needs pairing again."""


class BadRequest(SolarCastError):
    """SolarCast refused what was sent (400/413). Sending it again won't help."""


class TooOften(SolarCastError):
    """SolarCast asked us to slow down (429)."""

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def normalise_url(url: str) -> str:
    """The address as typed ("solarcast.example.com", with or without /ingest/v1) -> the API base."""
    url = (url or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if url.endswith(API_PATH):
        url = url[: -len(API_PATH)]
    return url + API_PATH


class SolarCastClient:
    def __init__(self, session: aiohttp.ClientSession, base: str, key: str | None = None) -> None:
        self._session = session
        self.base = normalise_url(base)
        self.key = key

    async def _call(self, method: str, path: str, body: Any = None, timeout: float = 30) -> dict:
        headers = {"User-Agent": CLIENT_NAME}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        try:
            async with self._session.request(
                method, self.base + path, json=body, headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    data = None
                if not isinstance(data, dict):
                    data = {}
                words = data.get("error") or f"SolarCast answered {resp.status}"
                if resp.status == 200:
                    return data
                if resp.status in (401, 403):
                    raise KeyRefused(words)
                if resp.status in (400, 404, 413, 422):
                    raise BadRequest(words)
                if resp.status == 429:
                    try:
                        wait = float(resp.headers.get("Retry-After", "30"))
                    except ValueError:
                        wait = 30.0
                    raise TooOften(words, max(wait, 1.0))
                raise CannotConnect(words)
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise CannotConnect(f"couldn't reach SolarCast: {err or type(err).__name__}") from err

    async def pair(self, code: str, ha_version: str) -> dict:
        return await self._call("POST", "/pair", {"code": code.strip(), "client": CLIENT_NAME, "ha_version": ha_version})

    async def readings(self, ts: str, values: dict, texts: dict) -> dict:
        body: dict[str, Any] = {"ts": ts, "values": values}
        if texts:
            body["texts"] = texts
        return await self._call("POST", "/readings", body)

    async def batch(self, entries: list[dict]) -> dict:
        return await self._call("POST", "/readings", {"batch": entries}, timeout=60)

    async def history(self, rows: list[dict]) -> dict:
        return await self._call("POST", "/history", {"rows": rows}, timeout=120)

    async def site(self, body: dict) -> dict:
        return await self._call("PUT", "/site", body)

    async def status(self) -> dict:
        return await self._call("GET", "/status")
