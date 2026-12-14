import asyncio
import ipaddress
import logging
import socket
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from crawler.config import SearchSettings

MAX_BODY = 8 * 1024 * 1024
logger = logging.getLogger(__name__)
_IPV6_TUNNELS = tuple(ipaddress.IPv6Network(prefix) for prefix in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32"))


class FetchError(Exception):
    """Expected, reportable portal failure."""


@dataclass(frozen=True)
class Page:
    url: str
    content: bytes
    content_type: str


def allowed_url(url: str, hosts: frozenset[str]) -> bool:
    try:
        split = urlsplit(url)
        return (split.scheme == "https" and split.hostname in hosts and split.port in {None, 443}
                and split.username is None and split.password is None and "\\" not in url)
    except ValueError:
        return False


def retryable(error: BaseException) -> bool:
    return isinstance(error, httpx.TransportError) or (
        isinstance(error, httpx.HTTPStatusError) and
        (error.response.status_code in {408, 429} or 500 <= error.response.status_code <= 599)
    )


class PortalHTTP:
    def __init__(self, client: httpx.AsyncClient, settings: SearchSettings) -> None:
        self.client = client
        self.settings = settings
        self.slots = asyncio.Semaphore(settings.concurrency)
        self.next_request: dict[str, float] = {}
        self.robots: dict[str, RobotFileParser] = {}
        self.robots_locks: dict[str, asyncio.Lock] = {}
        self.host_locks: dict[str, asyncio.Lock] = {}

    async def pace(self, host: str, interval: float) -> None:
        lock = self.host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            await asyncio.sleep(max(0, self.next_request.get(host, 0) - monotonic()))
            self.next_request[host] = monotonic() + interval

    async def robot_rules(self, url: str, hosts: frozenset[str],
                          public_client: httpx.AsyncClient | None = None) -> RobotFileParser:
        origin = f"https://{urlsplit(url).hostname}"
        async with self.robots_locks.setdefault(origin, asyncio.Lock()):
            if origin not in self.robots:
                parser = RobotFileParser(origin + "/robots.txt")
                try:
                    if public_client is None:
                        page = await self.get(parser.url, hosts, check_robots=False)
                    else:
                        page = await self._request(parser.url, hosts, {}, False, None, None, public_client=public_client)
                except httpx.HTTPStatusError as error:
                    if error.response.status_code not in {404, 410}:
                        raise FetchError(f"robots.txt HTTP {error.response.status_code}") from None
                    parser.parse([])
                else:
                    parser.parse(page.content.decode("utf-8-sig", "replace").splitlines())
                self.robots[origin] = parser
            return self.robots[origin]

    async def get_public(self, url: str) -> Page:
        """Follow an external program/document link without reaching private networks."""
        host = urlsplit(url).hostname or ""
        bare = host.removeprefix("www.")
        hosts = frozenset({bare, f"www.{bare}", host})
        async with httpx.AsyncClient(
            trust_env=False, timeout=self.settings.timeout_seconds,
            headers={"User-Agent": self.settings.user_agent},
            limits=httpx.Limits(max_keepalive_connections=0),
        ) as client:
            return await self._request(url, hosts, {}, True, None, None, public_client=client)

    @staticmethod
    async def public_address(host: str) -> str:
        try:
            addresses = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM), timeout=10,
            )
        except (OSError, TimeoutError):
            raise FetchError("external host could not be resolved") from None
        candidates = [ipaddress.ip_address(record[4][0]) for record in addresses]
        if not candidates or any(not ip.is_global or ip.is_multicast or (
            isinstance(ip, ipaddress.IPv6Address) and (ip.is_site_local or any(ip in net for net in _IPV6_TUNNELS))
        ) for ip in candidates):
            raise FetchError("external host does not resolve exclusively to public addresses")
        return str(min(candidates, key=lambda ip: ip.version))

    async def permission(self, url: str, hosts: frozenset[str], public_client: httpx.AsyncClient | None = None) -> float:
        if not allowed_url(url, hosts):
            raise FetchError("URL is outside the configured HTTPS portal hosts")
        rules = await self.robot_rules(url, hosts, public_client)
        agent = self.settings.user_agent
        if not rules.can_fetch(agent, url):
            raise FetchError("robots.txt disallows this URL")
        rate = rules.request_rate(agent)
        return max(self.settings.min_request_interval_seconds, rules.crawl_delay(agent) or 0,
                   rate.seconds / rate.requests if rate and rate.requests else 0)

    async def get(
        self, url: str, hosts: frozenset[str], *, headers: dict[str, str] | None = None,
        check_robots: bool = True, form: dict[str, str] | None = None,
        json_body: dict | None = None,
    ) -> Page:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=8),
            retry=retry_if_exception(retryable), reraise=True,
        ):
            with attempt:
                if attempt.retry_state.attempt_number > 1:
                    logger.debug("Retrying portal request attempt=%d", attempt.retry_state.attempt_number)
                return await self._request(url, hosts, headers or {}, check_robots, form, json_body)
        raise AssertionError("retry loop did not run")

    async def _request(
        self, url: str, hosts: frozenset[str], headers: dict[str, str], check_robots: bool,
        form: dict[str, str] | None, json_body: dict | None, *,
        public_client: httpx.AsyncClient | None = None,
    ) -> Page:
        initial_host = urlsplit(url).hostname
        for _ in range(6):
            if not allowed_url(url, hosts):
                raise FetchError("URL is outside the configured HTTPS portal hosts")
            interval = (await self.permission(url, hosts, public_client) if check_robots
                        else self.settings.min_request_interval_seconds)
            host = urlsplit(url).hostname or ""
            target = url
            request_headers = headers if host == initial_host else {}
            extensions = {}
            if public_client is not None:
                # Connect to the checked address while verifying TLS for the original hostname.
                target = httpx.URL(url).copy_with(host=await self.public_address(host))
                request_headers = {**request_headers, "Host": host}
                extensions = {"sni_hostname": host}
            async with self.slots:
                await self.pace(host, interval)
                async with (public_client or self.client).stream(
                    "POST" if form is not None or json_body is not None else "GET",
                    target, data=form, json=json_body,
                    headers=request_headers, extensions=extensions,
                    follow_redirects=False,
                ) as response:
                    logger.debug("Portal HTTP response status=%d external=%s robots_check=%s",
                                 response.status_code, public_client is not None, check_robots)
                    if response.is_redirect and response.headers.get("location"):
                        url = urljoin(url, response.headers["location"])
                        if response.status_code in {301, 302, 303}:
                            form = None
                            json_body = None
                        elif (form is not None or json_body is not None) and urlsplit(url).hostname != host:
                            raise FetchError("search form redirected to another host")
                        continue
                    if response.status_code in {429, 503}:
                        value = response.headers.get("retry-after", "")
                        if value:
                            try:
                                delay = float(value) if value.isdigit() else (
                                    parsedate_to_datetime(value) - datetime.now(UTC)
                                ).total_seconds()
                            except (ValueError, TypeError, OverflowError):
                                delay = 0
                            self.next_request[host] = max(self.next_request[host], monotonic() + delay)
                            if delay > 60:
                                raise FetchError(f"HTTP {response.status_code}; Retry-After exceeds this run's wait limit")
                    response.raise_for_status()
                    payload = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        payload.extend(chunk)
                        if len(payload) > MAX_BODY:
                            raise FetchError("response exceeds the portal body limit")
                    return Page(url if public_client is not None else str(response.url), bytes(payload),
                                response.headers.get("content-type", ""))
        raise FetchError("too many redirects")
