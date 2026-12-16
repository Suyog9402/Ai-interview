from collections import defaultdict, deque
import math
import threading
import time
from typing import Callable, Deque, Dict

from fastapi import Request

from app.core.config import settings
from app.core.security import verify_token


class RateLimitExceeded(Exception):
    """Raised when a client exceeds the configured request rate limit."""

    def __init__(self, retry_after: int, detail: str = "Rate limit exceeded. Please try again later."):
        self.retry_after = max(1, retry_after)
        self.detail = detail
        super().__init__(detail)


class InMemoryRateLimiter:
    """Thread-safe sliding-window rate limiter."""

    def __init__(self) -> None:
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, max_requests: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                retry_after = math.ceil(window_seconds - (now - bucket[0]))
                raise RateLimitExceeded(retry_after=retry_after)
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = InMemoryRateLimiter()


def _extract_client_key(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        token_data = verify_token(token)
        if token_data and token_data.email:
            return f"user:{token_data.email}"

    forwarded_for = request.headers.get("X-Forwarded-For", "")
    if forwarded_for:
        client_ip = forwarded_for.split(",")[0].strip()
        if client_ip:
            return f"ip:{client_ip}"

    client_host = request.client.host if request.client else "unknown"
    return f"ip:{client_host}"


def rate_limit(max_requests: int, window_seconds: int = 60, scope: str = "default") -> Callable[[Request], None]:
    """FastAPI dependency enforcing a sliding-window rate limit."""

    def _dependency(request: Request) -> None:
        if not settings.rate_limit_enabled or settings.environment.strip().lower() == "test":
            return
        client_key = _extract_client_key(request)
        rate_limiter.check(f"{scope}:{client_key}", max_requests=max_requests, window_seconds=window_seconds)

    return _dependency
