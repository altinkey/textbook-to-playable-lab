"""Per-IP rate limiting for the expensive routes.

Design notes, deliberately small and dependency-free:

* Token bucket per client address per route class. Capacity and window come
  from ``config`` (5 generations / 10 min, 20 uploads / 10 min), so a burst of
  the full allowance is possible and then the bucket refills linearly.
* State lives in this process only. The app runs as a single uvicorn process,
  so in-process state is authoritative; a restart resets the counters. This is
  documented in README.md rather than hidden.
* The dict is bounded: least-recently-seen addresses are evicted once the cap
  is reached, so a flood of distinct addresses cannot grow memory without
  limit. Evicting an idle address simply restores its full budget, which is the
  correct outcome for a bucket that would have refilled anyway.
* Attempts are charged even when the request is later rejected (bad media
  type, unknown corpus). The limiter is the cheapest thing that can stand in
  front of streaming/parse/provider work, so it must not wait for validation.
"""

from __future__ import annotations

import ipaddress
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from fastapi import Request

from . import config
from .errors import ApiError

_LOOPBACK_NAMES = frozenset({"localhost"})


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    """Bounded per-key token bucket."""

    def __init__(
        self,
        name: str,
        capacity: int,
        window_seconds: float,
        max_keys: int | None = None,
    ) -> None:
        if capacity < 1 or window_seconds <= 0:
            raise ValueError("capacity and window must be positive")
        self.name = name
        self.capacity = float(capacity)
        self.window_seconds = float(window_seconds)
        self.refill_per_second = self.capacity / self.window_seconds
        self.max_keys = max(1, int(max_keys or config.RATE_LIMIT_MAX_KEYS))
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._guard = threading.Lock()

    def consume(self, key: str) -> tuple[bool, float]:
        """Spend one token. Returns ``(allowed, retry_after_seconds)``."""
        now = time.monotonic()
        with self._guard:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=self.capacity, updated=now)
                self._buckets[key] = bucket
            else:
                elapsed = max(0.0, now - bucket.updated)
                bucket.tokens = min(
                    self.capacity, bucket.tokens + elapsed * self.refill_per_second
                )
                bucket.updated = now
            allowed = bucket.tokens >= 1.0
            retry_after = 0.0
            if allowed:
                bucket.tokens -= 1.0
            else:
                retry_after = (1.0 - bucket.tokens) / self.refill_per_second
            self._buckets.move_to_end(key)
            while len(self._buckets) > self.max_keys:
                self._buckets.popitem(last=False)
        return allowed, retry_after

    def tracked_keys(self) -> int:
        with self._guard:
            return len(self._buckets)


def _normalise_ip(raw: str) -> str | None:
    """Return a canonical IP string, or None if the value is not an address."""
    candidate = raw.strip().strip("[]")
    if not candidate:
        return None
    if candidate.lower() in _LOOPBACK_NAMES:
        return "127.0.0.1"
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _peer_is_trusted(peer: str) -> bool:
    """Only loopback peers (our own reverse proxy / tunnel) may set XFF."""
    normalised = _normalise_ip(peer)
    if normalised is not None:
        try:
            if ipaddress.ip_address(normalised).is_loopback:
                return True
        except ValueError:
            return False
    return peer in config.TRUSTED_PROXIES


def client_ip(request: Request) -> str:
    """Resolve the client address for rate limiting.

    ``X-Forwarded-For`` is honoured **only** when the TCP peer is loopback or an
    explicitly configured trusted proxy. In that case the right-most valid entry
    is used: it is the address our single trusted hop observed and appended,
    while everything to its left is client-controlled text that must not be
    trusted (an internet client can send arbitrary XFF values, and using the
    left-most entry would let it rotate identities freely).
    """
    peer = request.client.host if request.client else "unknown"
    if _peer_is_trusted(peer):
        forwarded = request.headers.get("x-forwarded-for", "")
        for candidate in reversed([part for part in forwarded.split(",") if part.strip()]):
            resolved = _normalise_ip(candidate)
            if resolved is not None:
                return resolved
    return _normalise_ip(peer) or peer or "unknown"


GENERATION_LIMITER = TokenBucketLimiter(
    "generation", config.RATE_LIMIT_GENERATIONS, config.RATE_LIMIT_WINDOW_S
)
UPLOAD_LIMITER = TokenBucketLimiter(
    "upload", config.RATE_LIMIT_UPLOADS, config.RATE_LIMIT_WINDOW_S
)


def enforce(limiter: TokenBucketLimiter, request: Request) -> None:
    """Raise a 429 ``rate_limited`` error when the caller is over budget."""
    allowed, retry_after = limiter.consume(client_ip(request))
    if allowed:
        return
    seconds = max(1, math.ceil(retry_after))
    raise ApiError(
        "rate_limited",
        f"Too many requests for this action; retry in {seconds} seconds.",
        retryable=True,
        details={
            "limit": int(limiter.capacity),
            "window_seconds": int(limiter.window_seconds),
            "retry_after_seconds": seconds,
            "route_class": limiter.name,
        },
        headers={"Retry-After": str(seconds)},
    )
