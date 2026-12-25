import gevent.monkey
# Force multitasking and asynchronous execution to prevent blocking on live WebSocket connections
gevent.monkey.patch_all()

# Make psycopg2 cooperate with gevent, so one slow query can't freeze every WebSocket
from psycogreen.gevent import patch_psycopg
patch_psycopg()

from flask import Flask
from flask_cors import CORS
from server.config import Config
from server.extensions import socketio
from server.db import init_pool, run_migrations

def create_app():
    app = Flask(__name__, static_folder='static') # create main Flask server and tell it where to find frontend files

    app.config.from_object(Config) # feed environment variables and secret settings into server

    # Open the Postgres connection pool and apply any database changes it hasn't had yet
    init_pool(app.config["DATABASE_URL"])
    run_migrations()

    # Plug empty framework tools into this active server
    socketio.init_app(app)

    # Tells backend to trust requests coming from local frontend
    CORS(app, supports_credentials=True, resources={r"/*": {"origins": "http://localhost:3000"}})

    from server.routes import auth_bp
    app.register_blueprint(auth_bp) # register URL endpoints like login/signup for use

    # /health checks that Postgres and Redis are both answering
    from server.health import health_bp
    app.register_blueprint(health_bp)

    # Load the socket event handlers, so the server listens for chat events however it is started
    from server import sockets  # noqa: F401

    return app

# Triggers application build and start live chat server on port 5000
app = create_app()

if __name__ == '__main__':
    socketio.run(app, host="127.0.0.1", port=5000)