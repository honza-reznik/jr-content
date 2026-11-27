"""Bound file transfers with Redis leases, shared with FreeFrame for large files."""

import hashlib
import time
import uuid
from contextlib import suppress
from functools import lru_cache

import redis
from django.conf import settings

ACQUIRE = """
local time = redis.call('TIME')
local now = tonumber(time[1]) + tonumber(time[2]) / 1000000
for i = 1, 2 do
    redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now)
    if redis.call('ZCARD', KEYS[i]) >= tonumber(ARGV[i]) then return 0 end
end
for i = 3, 4 do
    if tonumber(redis.call('GET', KEYS[i]) or '0') >= tonumber(ARGV[i]) then return 0 end
end
for i = 1, 2 do
    redis.call('ZADD', KEYS[i], now + tonumber(ARGV[5]), ARGV[6])
    redis.call('EXPIRE', KEYS[i], ARGV[5])
end
for i = 3, 4 do
    if redis.call('INCR', KEYS[i]) == 1 then redis.call('EXPIRE', KEYS[i], 60) end
end
return 1
"""
RELEASE = """
for i = 1, #KEYS do redis.call('ZREM', KEYS[i], ARGV[1]) end
return 1
"""
# The same renewal as FreeFrame: only a still-held lease moves forward, a key only lives longer.
RENEW = """
local time = redis.call('TIME')
local now = tonumber(time[1]) + tonumber(time[2]) / 1000000
for i = 1, #KEYS do
    if redis.call('ZSCORE', KEYS[i], ARGV[1]) then
        redis.call('ZADD', KEYS[i], now + tonumber(ARGV[2]), ARGV[1])
        if redis.call('TTL', KEYS[i]) < tonumber(ARGV[2]) then redis.call('EXPIRE', KEYS[i], ARGV[2]) end
    end
end
return 1
"""
LEASE_SECONDS = 369


class TransferUnavailableError(Exception):
    def __init__(self, status):
        self.status = status


@lru_cache(maxsize=1)
def connection():
    return redis.Redis.from_url(
        getattr(settings, "JRC_FILES_REDIS_URL", "redis://jrc-redis:6379/0"),
        socket_connect_timeout=1,
        socket_timeout=1,
    )


class Lease:
    """One admitted transfer: calling it releases the slot, renew() keeps a long, live transfer counted."""

    def __init__(self, keys, lease):
        self.keys, self.lease = keys, lease
        self.renewed = time.monotonic()

    def __call__(self):
        with suppress(redis.RedisError):
            connection().eval(RELEASE, 2, *self.keys, self.lease)

    def renew(self):
        if time.monotonic() - self.renewed < LEASE_SECONDS / 4:
            return
        with suppress(redis.RedisError):
            connection().eval(RENEW, 2, *self.keys, self.lease, LEASE_SECONDS)
            self.renewed = time.monotonic()


def acquire(user, *, preview=False):
    identity = uuid.uuid5(uuid.UUID("29c4ee9e-ab19-48c4-bb44-2fc77109b234"), f"account:{user.pk}")
    digest = hashlib.sha256(f"user:{identity}".encode()).hexdigest()
    # Browsers load several small images in parallel for the calendar and detail.
    # Keep a separate budget so those requests and long video transfers cannot starve each other.
    scope = "file-preview" if preview else "hls"
    budget = (96, 24, 12000, 600) if preview else (32, 4, 6000, 240)
    keys = [f"{scope}:active:total", f"{scope}:active:{digest}", f"{scope}:rate:total", f"{scope}:rate:{digest}"]
    lease = uuid.uuid4().hex
    try:
        admitted = connection().eval(ACQUIRE, 4, *keys, *budget, LEASE_SECONDS, lease)
    except redis.RedisError:
        raise TransferUnavailableError(503) from None
    if not admitted:
        raise TransferUnavailableError(429)
    return Lease(keys[:2], lease)
