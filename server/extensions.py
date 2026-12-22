from flask_socketio import SocketIO
import redis
import os

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# shares socket events between server processes (the tests set it to empty)
SOCKETIO_MESSAGE_QUEUE = os.getenv("SOCKETIO_MESSAGE_QUEUE", REDIS_URL)

# shared redis client for presence and rate limits
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

# real-time connection manager
# - cors: only the React dev server can connect (change this when hosting)
# - manage_session=False: use Flask's session cookie
# - the loggers are noisy, turn them off when hosting
socketio = SocketIO(
    cors_allowed_origins="http://localhost:3000",
    manage_session=False,
    async_mode='gevent',
    message_queue=SOCKETIO_MESSAGE_QUEUE or None,
    logger=True,
    engineio_logger=True
)