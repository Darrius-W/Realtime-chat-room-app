from flask import Blueprint, request, jsonify, session, send_from_directory, current_app
import bcrypt
from server.db import fetch_one

# Container that holds all the skeletons of routes until activation time
auth_bp = Blueprint('auth', __name__)

# Route serves the main webpage
@auth_bp.route('/')
def server_react_app():
    return send_from_directory(current_app.static_folder, 'index.html')

# Route extracts user signup data from frontend JSON request and validates info to create a new user
@auth_bp.route('/newUser', methods=['POST'])
def add_user():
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

    # Looks the user up ignoring casing, verifies the hashed password, and establishes a session
    user = fetch_one(
        "SELECT name, password FROM users WHERE lower(name) = lower(%s)",
        (username,)
    )

    if user and bcrypt.checkpw(raw_password.encode('utf-8'), user['password'].encode('utf-8')):
        session.permanent = True
        session['userName'] = user['name']
        return jsonify({'message': "Logged in successfully"}), 200

    return jsonify({'message': "Invalid credentials configuration."}), 401

# Tells the frontend who is logged in, based on the session cookie
@auth_bp.route('/me', methods=['GET'])
def me():
    name = session.get('userName')
    if not name:
        return jsonify({"error": "Not logged in"}), 401
    return jsonify({"userName": name}), 200

# Logs out user by clearing the user session and removing existing user data from the session stack
@auth_bp.route('/Logout', methods=['POST', 'GET'])
def logout():
    session.pop('userName', None)
    session.clear()
    return jsonify({'message': "Logged out successfully"}), 200

# Health check route used to verify the API server is awake and listening
@auth_bp.route('/ping', methods=['GET'])
def ping():
    return jsonify({'message': "pong"})