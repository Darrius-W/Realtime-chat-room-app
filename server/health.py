import logging
from flask import Blueprint, jsonify
from redis.exceptions import RedisError
from server.db import fetch_one, DBError
from server.extensions import redis_client

logger = logging.getLogger(__name__)

health_bp = Blueprint('health', __name__)


# Checks that Postgres and Redis both answer. Returns 200 if so, 503 if either is down.
# Hosts and uptime monitors can hit this to see if the app is really working.
@health_bp.route('/health', methods=['GET'])
def health():
    # one result per service, filled in below
    checks = {}

    try:
        # a tiny query, just to prove Postgres answers
        fetch_one("SELECT 1 AS ok")
        checks['postgres'] = 'ok'
    except DBError:
        logger.exception("Health check: Postgres is not responding")
        checks['postgres'] = 'down'

    try:
        # PING just proves Redis answers
        redis_client.ping()
        checks['redis'] = 'ok'
    except RedisError:
        logger.exception("Health check: Redis is not responding")
        checks['redis'] = 'down'

    # 200 if both are fine, otherwise 503 (service unavailable)
    healthy = all(status == 'ok' for status in checks.values())
    body = {'status': 'ok' if healthy else 'unhealthy', 'checks': checks}
    return jsonify(body), 200 if healthy else 503