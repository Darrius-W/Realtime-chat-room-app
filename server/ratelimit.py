import logging
from redis.exceptions import RedisError
from server.extensions import redis_client

logger = logging.getLogger(__name__)

# Tracks user attempts and returns (is_allowed, seconds_left).
# Blocks extra attempts once the limit is reached until the timer resets.
def hit(key, limit, window):
    try:
        count = redis_client.incr(key)

        # Start the countdown on the first try, or fix it if the timer went missing
        if count == 1 or redis_client.ttl(key) < 0:
            redis_client.expire(key, window)
        return count <= limit, max(redis_client.ttl(key), 1)
    except RedisError:
        # Fail open: allow traffic through if Redis goes down so users aren't locked out
        logger.exception("Rate limiter unavailable for %s", key)
        return True, 0

# Checks if the user is already locked out without adding to their attempt count
def is_blocked(key, limit):
    try:
        return int(redis_client.get(key) or 0) >= limit
    except RedisError:
        logger.exception("Rate limiter unavailable for %s", key)
        return False

# Returns how many seconds remain before the lockout timer resets
def seconds_left(key):
    try:
        return max(redis_client.ttl(key), 1)
    except RedisError:
        return 1

# Resets the attempt counter completely (e.g., after a successful login)
def clear(key):
    try:
        redis_client.delete(key)
    except RedisError:
        logger.exception("Rate limiter unavailable for %s", key)