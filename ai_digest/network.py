import hashlib
import ipaddress
import logging
import os
import re
import socket
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

log = logging.getLogger(__name__)
FAKEIP_NET = ipaddress.ip_network("198.18.0.0/15")


def canonical(url: str) -> str:
    p = urlsplit(url)
    if p.scheme not in {"https", "http"} or not p.hostname or p.username or p.password:
        raise ValueError("invalid public URL")
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
              if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or "/", urlencode(sorted(params)), ""))


def fingerprint(text: str) -> str:
    return hashlib.sha256(re.sub(r"\W+", "", text.casefold()).encode()).hexdigest()


def clean(text: str) -> str:
    from bs4 import BeautifulSoup
    return " ".join(BeautifulSoup(text, "html.parser").get_text(" ").split())


class Fetcher:
    def __init__(self, user_agent: str, transport=None):
        self.agent = user_agent
        self.client = httpx.Client(timeout=25, headers={"User-Agent": user_agent},
                                   follow_redirects=False, transport=transport)
        self.robots: dict[str, RobotFileParser | None] = {}
        self.last: dict[str, float] = {}

    @staticmethod
    def _allowed_ip(raw_ip: str) -> bool:
        ip = ipaddress.ip_address(raw_ip)
        if ip.is_global:
            return True
        if os.getenv("ALLOW_PROXY_FAKEIP", "").lower() == "true" and ip.version == 4 and ip in FAKEIP_NET:
            return True
        return False

    @staticmethod
    def public(url):
        p = urlsplit(canonical(url))
        if p.port and p.port not in {80, 443}:
            raise ValueError("nonstandard port")
        addresses = socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM)
        if not addresses or any(not Fetcher._allowed_ip(a[4][0]) for a in addresses):
            raise ValueError("private destination forbidden")

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=8),
           retry=retry_if_exception_type((httpx.TransportError, httpx.RemoteProtocolError)), reraise=True)
    def raw(self, url: str) -> httpx.Response:
        for _ in range(5):
            self.public(url)
            parsed = urlsplit(url)
            host = parsed.netloc
            interval = 3.1
            policy = self.robots.get(f"{parsed.scheme}://{host}")
            if policy:
                interval = max(interval, policy.crawl_delay(self.agent) or 0)
                rate = policy.request_rate(self.agent)
                if rate and rate.requests:
                    interval = max(interval, rate.seconds / rate.requests)
            if interval > 30:
                raise ValueError("source crawl interval exceeds run budget")
            delay = max(0, self.last.get(host, 0) + interval - time.monotonic())
            time.sleep(delay)
            self.last[host] = time.monotonic()
            with self.client.stream("GET", url) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    url = urljoin(url, response.headers["location"])
                    # Redirects must also honor the destination's robots policy.
                    if urlsplit(url).path != "/robots.txt" and not self.allowed(url):
                        raise ValueError("redirect blocked by robots")
                    continue
                if response.status_code == 429 or response.status_code >= 500:
                    raise httpx.TransportError("temporary remote failure")
                response.raise_for_status()
                data = bytearray()
                for part in response.iter_bytes():
                    data.extend(part)
                    if len(data) > 3_000_000:
                        raise ValueError("response exceeds size limit")
                headers = {key: value for key, value in response.headers.items()
                           if key.lower() not in {"content-encoding", "content-length", "transfer-encoding"}}
                return httpx.Response(response.status_code, headers=headers,
                                      content=bytes(data), request=response.request)
        raise ValueError("too many redirects")

    def allowed(self, url):
        p = urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self.robots:
            self.robots[origin] = None
            parser = RobotFileParser()
            try:
                response = self.raw(origin + "/robots.txt")
                parser.parse(response.text.splitlines())
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    parser.parse([])
                else:
                    return False
            except Exception:
                return False
            self.robots[origin] = parser
        parser = self.robots[origin]
        return parser is not None and parser.can_fetch(self.agent, url)

    def get(self, url):
        if not self.allowed(url):
            raise ValueError("robots policy unavailable or disallows access")
        return self.raw(url)

    def close(self):
        self.client.close()
