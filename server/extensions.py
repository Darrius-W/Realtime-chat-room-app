from flask_socketio import SocketIO
import redis
import os

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# Where socket events are shared between server processes. The tests set this to empty,
# so events stay inside the one process.
SOCKETIO_MESSAGE_QUEUE = os.getenv("SOCKETIO_MESSAGE_QUEUE", REDIS_URL)

# Shared redis client for fast live state
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

# Create real-time communication manager
# - cors allows connection from any website for testing
# - manage-session=false tell flask to handle sessions
socketio = SocketIO(
    cors_allowed_origins="http://localhost:3000", 
    manage_session=False, 
    async_mode='gevent',
    message_queue=SOCKETIO_MESSAGE_QUEUE or None,
    logger=True,
    engineio_logger=True
)