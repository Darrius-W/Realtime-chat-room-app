from flask import Blueprint, request, jsonify, session, send_from_directory, current_app
import bcrypt
from server.db import fetch_one
from server.ratelimit import hit, is_blocked, seconds_left, clear

# Rate limits. Each is "this many tries within this many seconds".
SIGNUP_LIMIT, SIGNUP_WINDOW = 10, 3600          # new accounts per IP per hour
LOGIN_IP_LIMIT, LOGIN_IP_WINDOW = 30, 600       # login attempts per IP per 10 minutes
LOGIN_FAIL_LIMIT, LOGIN_FAIL_WINDOW = 5, 900    # wrong passwords per IP + username per 15 minutes

# Builds the "slow down" response, telling the browser how long to wait
def too_many_requests(message, wait):
    response = jsonify({'message': message})
    response.status_code = 429
    response.headers['Retry-After'] = str(wait)
    return response

# Container that holds all the skeletons of routes until activation time
auth_bp = Blueprint('auth', __name__)

# Route serves the main webpage
@auth_bp.route('/')
def server_react_app():
    return send_from_directory(current_app.static_folder, 'index.html')

# Route extracts user signup data from frontend JSON request and validates info to create a new user
@auth_bp.route('/newUser', methods=['POST'])
def add_user():
    # Limits how many accounts one IP address can create
    allowed, wait = hit(f"rl:signup:{request.remote_addr}", SIGNUP_LIMIT, SIGNUP_WINDOW)
    if not allowed:
        return too_many_requests("Too many sign-ups from this network. Try again later.", wait)

    # Pulls POST data from user signup form to create a new user using submitted data
    data = request.get_json(silent=True) or {}
    username = str(data.get('userName') or '').strip()
    raw_password = str(data.get('userPassword') or '')

    # Enforces authentication character minimums in the backend
    if len(username) < 6 or len(raw_password) < 6:
        return jsonify({'message': "Security bounds validation mismatch. Minimum 6 chars required."}), 400

    # Never stores raw passwords; enforces security using a hashing algorithm to secure the password
    salt = bcrypt.gensalt()
    hashed_password = bcrypt.hashpw(raw_password.encode('utf-8'), salt).decode('utf-8')

    # Try to add the user. If the name is already taken (in any upper or lowercase form),
    # the database skips the insert and returns nothing.
    new_user = fetch_one(
        """
        INSERT INTO users (name, password)
        VALUES (%s, %s)
        ON CONFLICT DO NOTHING
        RETURNING id, name
        """,
        (username, hashed_password)
    )
    if new_user is None:
        return jsonify({'message': "Error: Username Taken"}), 409

    session.permanent = True
    session['userName'] = new_user['name']
    return jsonify({'message': "User added successfully"}), 201

# Route validates and authenticates an existing user by comparing user-submitted credentials to database values
@auth_bp.route('/LoginUser', methods=['POST'])
def login():
    # Pulls and cleans data from the user JSON request
    data = request.get_json(silent=True) or {}
    username = str(data.get('userName') or '').strip()
    raw_password = str(data.get('userPassword') or '')

    # Slows down password guessing: a cap on all attempts from this IP, and a cap on
    # wrong passwords for this username from this IP
    ip = request.remote_addr
    fail_key = f"rl:login_fail:{ip}:{username.lower()}"
    allowed, wait = hit(f"rl:login:{ip}", LOGIN_IP_LIMIT, LOGIN_IP_WINDOW)
    if not allowed:
        return too_many_requests("Too many login attempts. Try again later.", wait)
    if is_blocked(fail_key, LOGIN_FAIL_LIMIT):
        return too_many_requests("Too many failed attempts. Try again in a few minutes.",
                                 seconds_left(fail_key))

    # Looks the user up ignoring casing, verifies the hashed password, and establishes a session
    user = fetch_one(
        "SELECT name, password FROM users WHERE lower(name) = lower(%s)",
        (username,)
    )

    if user and bcrypt.checkpw(raw_password.encode('utf-8'), user['password'].encode('utf-8')):
        clear(fail_key)
        session.permanent = True
        session['userName'] = user['name']
        return jsonify({'message': "Logged in successfully"}), 200

    hit(fail_key, LOGIN_FAIL_LIMIT, LOGIN_FAIL_WINDOW)
    return jsonify({'message': "Invalid credentials configuration."}), 401

# Logs out user by clearing the user session and removing existing user data from the session stack
@auth_bp.route('/Logout', methods=['POST', 'GET'])
def logout():
    session.pop('userName', None)
    session.clear()
    return jsonify({'message': "Logged out successfully"}), 200

# Tells the frontend who is logged in, based on the session cookie
@auth_bp.route('/me', methods=['GET'])
def me():
    name = session.get('userName')
    if not name:
        return jsonify({"error": "Not logged in"}), 401
    return jsonify({'userName': name}), 200

# Health check route used to verify the API server is awake and listening
@auth_bp.route('/ping', methods=['GET'])
def ping():
    return jsonify({'message': "pong"})