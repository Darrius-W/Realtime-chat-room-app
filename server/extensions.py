from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO
from flask_session import Session
import redis
import os

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# Shared redis client for fast live state
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

# Create blank database manager to act as a placeholder for models and routes
db = SQLAlchemy()

# Create real-time communication manager
# - cors allows connection from any website for testing
# - manage-session=false tell flask to handle sessions
socketio = SocketIO(
    cors_allowed_origins="http://localhost:3000", 
    manage_session=False, 
    async_mode='gevent',
    message_queue=REDIS_URL,
    logger=True,
    engineio_logger=True
)