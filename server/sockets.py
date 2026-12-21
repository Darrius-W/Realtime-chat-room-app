import logging
import functools
from datetime import datetime, timedelta, timezone
from flask import request, session
from flask_socketio import join_room, leave_room, emit, rooms
from redis.exceptions import RedisError
from server.extensions import socketio, redis_client
from server.db import DBError, fetch_one, fetch_all, execute
from server.ratelimit import hit

logger = logging.getLogger(__name__)

# Auto-expire unanswered pending chat requests after 7 days (in seconds)
PENDING_REQUEST_TTL = 604800

# Safe TTL disconnect from room session for single member
SID_TTL = 86400
HISTORY_LIMIT = 50
MAX_MESSAGE_LENGTH = 2000

# A user counts as online until this many seconds pass without a heartbeat
PRESENCE_TTL = 120

# Rate limits: this many events within this many seconds, per user
MESSAGE_LIMIT, MESSAGE_WINDOW = 10, 5
CHAT_REQUEST_LIMIT, CHAT_REQUEST_WINDOW = 10, 60

# The logged-in username from the signed session cookie (None if not logged in)
def session_user():
    return session.get('userName')

# Creates a standardized private room ID by sorting and meshing both usernames alphabetically
def make_private_id(a, b):
    first, second = sorted([a.lower(), b.lower()])
    return f"private_{first}_{second}"

# Retrieves the username of the chat partner for sidebar display and notifications
def other_user(chat, me):
    return next(u for u in chat['users'] if u.lower() != me.lower())

# Sends broadcasted event to both participants by looping through the users in the private chat
def notify_users(chat, event, payload):
    for user in chat['users']:
        socketio.emit(event, payload, room=user.lower())

# Acts as a bundler for chats, ensuring accurate room and user metadata is sent each time
def chat_payload(room, chat):
    return {'room': room, 'users': chat['users']}

# Identifies whether a room is a user's personal background inbox channel rather than a private or group chat
def is_personal_room(room):
    return not room.startswith(('private_', 'group_'))


# ------------------------------------------------------------- storage helpers

# Converts raw byte strings returned by redis into readable python strings
def _text(value):
    return value.decode('utf-8') if isinstance(value, bytes) else value

# Wraps a socket handler so a Redis or database outage is logged and reported to the
# user instead of silently killing the event (the page would otherwise just do nothing)
def redis_guard(notify=True):
    def decorator(handler):
        @functools.wraps(handler)
        def wrapper(data=None):
            try:
                return handler(data)
            except (RedisError, DBError):
                logger.exception("Storage error in %s", handler.__name__)
                if notify:
                    emit('chat_error', {'message': 'Server storage is unavailable. Please try again.'})
        return wrapper
    return decorator


# ---- messages

# Formats a database row as the message object the frontend expects
def serialize_message(row):
    return {
        'id': row['id'],
        'sender': row['sender'],
        'message': row['body'],
        'sentAt': row['created_at'].isoformat()
    }

# Saves a message to the database and returns it, or None if saving failed
def save_message(room, sender, body):
    try:
        row = fetch_one(
            """
            INSERT INTO messages (room, sender, body)
            VALUES (%s, %s, %s)
            RETURNING id, sender, body, created_at
            """,
            (room, sender, body)
        )
        return serialize_message(row)
    except DBError:
        logger.exception("Could not save message in %s", room)
        return None

# Returns the most recent messages for a room, oldest first
def fetch_history(room):
    rows = fetch_all(
        """
        SELECT id, sender, body, created_at
        FROM messages
        WHERE room = %s
        ORDER BY id DESC
        LIMIT %s
        """,
        (room, HISTORY_LIMIT)
    )
    return [serialize_message(r) for r in reversed(rows)]


# ---- private chats

# Converts a chats row into the dict the handlers already expect
def _chat_to_dict(row):
    return {'users': [row['user_a'], row['user_b']], 'requester': row['requester'], 'status': row['status']}

# Pending requests older than the TTL count as expired
def _is_expired(row):
    age_limit = datetime.now(timezone.utc) - timedelta(seconds=PENDING_REQUEST_TTL)
    return row['status'] == 'pending' and row['created_at'] < age_limit

# Retrieves a private chat (None if missing or an expired request)
def get_private_chat(room):
    row = fetch_one(
        "SELECT room, user_a, user_b, requester, status, created_at FROM chats WHERE room = %s",
        (room,)
    )
    if row is None:
        return None
    if _is_expired(row):
        execute("DELETE FROM chats WHERE room = %s", (room,))
        return None
    return _chat_to_dict(row)

# Saves a chat, or updates its status if it already exists
def save_private_chat(room, users, requester, status):
    execute(
        """
        INSERT INTO chats (room, user_a, user_b, requester, status)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (room) DO UPDATE
        SET status    = EXCLUDED.status,
            requester = EXCLUDED.requester,
            created_at = CASE WHEN EXCLUDED.status = 'pending'
                              THEN now() ELSE chats.created_at END
        """,
        (room, users[0], users[1], requester, status)
    )

# Deletes a declined chat
def delete_private_chat(room, users):
    execute("DELETE FROM chats WHERE room = %s", (room,))

# Rebuilds a user's sidebar: incoming, outgoing and active chats plus groups
def build_sync(username):
    me = username.lower()
    incoming, outgoing, active = [], [], []

    rows = fetch_all(
        """
        SELECT room, user_a, user_b, requester, status, created_at
        FROM chats
        WHERE lower(user_a) = %s OR lower(user_b) = %s
        """,
        (me, me)
    )

    for row in rows:
        if _is_expired(row):
            continue
        chat = _chat_to_dict(row)
        partner = other_user(chat, me)
        if chat['status'] == 'active':
            active.append({'room': row['room'], 'partner': partner})
        elif chat['requester'].lower() == me:
            outgoing.append({'room': row['room'], 'partner': partner})
        else:
            incoming.append({'room': row['room'], 'partner': partner})

    groups = get_user_groups(me)
    return {'incoming': incoming, 'outgoing': outgoing, 'active': active, 'groups': groups}


# ---- accounts and groups

# Looks up a registered username case-insensitively; returns the stored name or None
def find_registered_username(name):
    row = fetch_one("SELECT name FROM users WHERE lower(name) = lower(%s)", (name,))
    return row['name'] if row else None

# Records that a user belongs to a group (does nothing if they already do)
def add_group_member(room, username):
    execute(
        "INSERT INTO group_members (room, username) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (room, username.lower())
    )

# Removes a user from a group
def remove_group_member(room, username):
    execute(
        "DELETE FROM group_members WHERE room = %s AND username = %s",
        (room, username.lower())
    )

# Lists the groups a user belongs to
def get_user_groups(username):
    rows = fetch_all(
        "SELECT room FROM group_members WHERE username = %s ORDER BY room",
        (username.lower(),)
    )
    return [r['room'] for r in rows]


# ------------------------------------------------------------------- presence

# Redis set holding the socket ids a user has open (one per browser tab)
def presence_key(username):
    return f"presence:{username.lower()}"

def is_online(username):
    return bool(redis_client.exists(presence_key(username)))

# Usernames of everyone this user has an accepted chat with
def active_partners(username):
    me = username.lower()
    rows = fetch_all(
        """
        SELECT user_a, user_b FROM chats
        WHERE status = 'active' AND (lower(user_a) = %s OR lower(user_b) = %s)
        """,
        (me, me)
    )
    return [r['user_b'] if r['user_a'].lower() == me else r['user_a'] for r in rows]

# Tells everyone with an accepted chat with this user that they went online or offline
def broadcast_presence(username, online):
    for partner in active_partners(username):
        socketio.emit('presence', {'statuses': {username.lower(): online}}, room=partner.lower())

# Records an open tab. Contacts are only told if it's the user's first one.
def mark_online(username, sid):
    key = presence_key(username)
    was_online = redis_client.exists(key)
    redis_client.sadd(key, sid)
    redis_client.expire(key, PRESENCE_TTL)
    if not was_online:
        broadcast_presence(username, True)

# Removes a closed tab. Contacts are only told if it was the user's last one.
def mark_offline(username, sid):
    key = presence_key(username)
    removed = redis_client.srem(key, sid)
    if removed and not redis_client.exists(key):
        broadcast_presence(username, False)

# When a chat is accepted, each person learns whether the other is online right now
def share_presence(chat):
    a, b = chat['users']
    socketio.emit('presence', {'statuses': {b.lower(): is_online(b)}}, room=a.lower())
    socketio.emit('presence', {'statuses': {a.lower(): is_online(a)}}, room=b.lower())

# No one is connected when the server starts, so any saved presence is out of date
def clear_presence():
    try:
        for key in redis_client.scan_iter("presence:*"):
            redis_client.delete(key)
    except RedisError:
        logger.exception("Could not clear old presence data")

clear_presence()


# ---------------------------------------------------------------- messaging

# Acts as the main messaging checkpoint, verifying route and member validity,
# packaging and sending messages to the right room
@socketio.on('message')
@redis_guard()
def handle_message(data):
    room = data['room']
    message = (data.get('currMsg') or '').strip()
    username = session_user()

    if not message or len(message) > MAX_MESSAGE_LENGTH:
        return

    allowed, _ = hit(f"rl:msg:{username.lower()}", MESSAGE_LIMIT, MESSAGE_WINDOW)
    if not allowed:
        emit('chat_error', {'message': 'You are sending messages too fast. Please wait a moment.'})
        return

    if room.startswith('private_'):
        chat = get_private_chat(room)
        allowed = (
            chat is not None
            and chat['status'] == 'active'
            and username.lower() in [u.lower() for u in chat['users']]
        )
        if not allowed:
            emit('chat_error', {'message': 'This chat has not been accepted yet.'})
            return
    elif room.startswith('group_'):
        if room not in rooms():
            emit('chat_error', {'message': 'You are not in that group.'})
            return
    else:
        return

    saved = save_message(room, username, message)
    if saved is None:
        emit('chat_error', {'message': 'Message could not be saved. Please try again.'})
        return

    payload = {**saved, 'room': room, 'status': 'active'}
    if room.startswith('private_'):
        notify_users(chat, 'received_message', payload)
    else:
        socketio.emit('received_message', payload, room=room)


# Sends a private chat's saved messages to the user who opened it, after checking
# they are one of its two participants and the chat has been accepted
@socketio.on('load_history')
@redis_guard()
def handle_load_history(data):
    room = data.get('room') or ''
    username = session_user()
    chat = get_private_chat(room) if room.startswith('private_') else None
    allowed = (
        chat is not None
        and chat['status'] == 'active'
        and username.lower() in [u.lower() for u in chat['users']]
    )
    if not allowed:
        return
    try:
        emit('chat_history', {'room': room, 'messages': fetch_history(room)})
    except DBError:
        logger.exception("Could not load history for %s", room)
        emit('chat_error', {'message': 'Could not load message history.'})


# ----------------------------------------------------- chat request handshake

# Handles message requests by validating usernames, checking if a chat already exists, and sending a chat invitation to the receiver
@socketio.on('chat_request')
@redis_guard()
def handle_chat_request(data):
    sender = session_user() or ''
    target = (data.get('to') or '').strip()

    if not sender or not target:
        emit('chat_error', {'message': 'Missing user name.'})
        return
    if sender.lower() == target.lower():
        emit('chat_error', {'message': "You can't start a chat with yourself."})
        return

    allowed, _ = hit(f"rl:chat_request:{sender.lower()}", CHAT_REQUEST_LIMIT, CHAT_REQUEST_WINDOW)
    if not allowed:
        emit('chat_error', {'message': 'You are sending too many chat requests. Please wait a minute.'})
        return

    # Make sure the person exists, and use their stored spelling of the name
    registered_name = find_registered_username(target)
    if registered_name is None:
        emit('chat_error', {'message': f'User "{target}" does not exist.'})
        return
    target = registered_name

    room = make_private_id(sender, target)
    chat = get_private_chat(room)

    if chat:
        if chat['status'] == 'active':
            # Already connected: just open it for the sender
            socketio.emit('chat_accepted', chat_payload(room, chat), room=sender.lower())
        elif chat['requester'].lower() == sender.lower():
            emit('chat_error', {'message': f'You already sent {target} a request.'})
        else:
            # They had already asked us, so asking back counts as accepting
            save_private_chat(room, chat['users'], chat['requester'], 'active')
            notify_users(chat, 'chat_accepted', chat_payload(room, chat))
            share_presence(chat)
        return

    save_private_chat(room, [sender, target], sender, 'pending')
    socketio.emit('chat_request_sent', {'room': room, 'to': target}, room=sender.lower())
    socketio.emit('chat_request_received', {'room': room, 'from': sender}, room=target.lower())

# Handles user chat invitation responses by validating permissions,
# catching invalid requests, and executing the accept or decline action
@socketio.on('chat_response')
@redis_guard()
def handle_chat_response(data):
    room = data.get('room')
    responder = session_user() or ''
    accept = bool(data.get('accept'))

    chat = get_private_chat(room)

    # Only the invited user (not the requester) can answer a pending request
    valid = (
        chat is not None
        and chat['status'] == 'pending'
        and responder.lower() in [u.lower() for u in chat['users']]
        and responder.lower() != chat['requester'].lower()
    )
    if not valid:
        emit('chat_error', {'message': 'That request is no longer available.'})
        return

    if accept:
        save_private_chat(room, chat['users'], chat['requester'], 'active')
        notify_users(chat, 'chat_accepted', chat_payload(room, chat))
        share_presence(chat)
    else:
        delete_private_chat(room, chat['users'])
        notify_users(chat, 'chat_declined', {'room': room, 'by': responder})


# -------------------------------------------------------------- room joining

# Handles room joins by connecting the user to the socket channel,
# tracking their session ID for disconnect cleanup, and syncing offline chats
@socketio.on('join')
@redis_guard()
def on_join(data):
    username = session_user()
    if not username:
        return
    room = data['room']
    if not room.startswith('group_') and room != username.lower():
        return

    sid = request.sid
    join_room(room)

    # Track this socket connection's username and joined rooms for automatic disconnect cleanup
    redis_client.set(f"sid_user:{sid}", username, ex=SID_TTL)
    redis_client.sadd(f"sid_rooms:{sid}", room)
    redis_client.expire(f"sid_rooms:{sid}", SID_TTL)

    redis_client.sadd(f"room_members:{room}", username)
    update_members(room)

    if is_personal_room(room):
        # Send pending requests and accepted chats that happened while offline
        emit('sync_chats', build_sync(username))

        # Mark this tab as online, then tell the user who of their contacts is online
        mark_online(username, sid)
        emit('presence', {'statuses': {p.lower(): is_online(p) for p in active_partners(username)}})

    if room.startswith('group_'):
        add_group_member(room, username)

        # Send the group's recent messages to the user who just joined
        try:
            emit('chat_history', {'room': room, 'messages': fetch_history(room)})
        except DBError:
            logger.exception("Could not load history for %s", room)

        socketio.emit('received_message', {
            'room': room,
            'message': f'{username} has entered the room.',
            'sender': 'System',
            'status': 'active'
        }, room=room)

# Sent by the browser every 30 seconds so the user stays marked as online
@socketio.on('heartbeat')
@redis_guard(notify=False)
def handle_heartbeat(data=None):
    username = session_user()
    if username:
        mark_online(username, request.sid)

# Refuse socket connections from browsers that haven't logged in
@socketio.on('connect')
def on_connect():
    if not session_user():
        return False

# Handles room disconnections by removing the user from the socket channel,
# cleaning up the member list, and alerting group chats that the user left
@socketio.on('leave')
@redis_guard()
def on_leave(data):
    username = session_user()
    room = data['room']
    sid = request.sid
    leave_room(room)

    redis_client.srem(f"sid_rooms:{sid}", room)
    redis_client.srem(f"room_members:{room}", username)
    update_members(room)

    if room.startswith('group_'):
        remove_group_member(room, username)
        socketio.emit('received_message', {
            'room': room,
            'message': f'{username} has left the room.',
            'sender': 'System',
            'status': 'active'
        }, room=room)

# Automatically cleans up ghost users from all joined rooms if their browser closes or Wi-Fi drops
@socketio.on('disconnect')
def on_disconnect():
    sid = request.sid
    username = redis_client.get(f"sid_user:{sid}")
    joined_rooms = redis_client.smembers(f"sid_rooms:{sid}")

    if username:
        try:
            mark_offline(_text(username), sid)
        except (RedisError, DBError):
            logger.exception("Could not update presence for %s", sid)

    if username and joined_rooms:
        for room in joined_rooms:
            redis_client.srem(f"room_members:{room}", username)
            update_members(room)

            if room.startswith('group_'):
                socketio.emit('received_message', {
                    'room': room,
                    'message': f'{username} has left the room.',
                    'sender': 'System',
                    'status': 'active'
                }, room=room)

    redis_client.delete(f"sid_user:{sid}", f"sid_rooms:{sid}")

# Dynamically updates room roster when users join or leave
def update_members(room):
    member_list = sorted(_text(m) for m in redis_client.smembers(f"room_members:{room}"))
    socketio.emit('updateMems', {'room': room, 'members': member_list}, room=room)

# Broadcasts to the room when a user is typing a message
# (notify=False: if this fails, don't show the user an error on every keystroke)
@socketio.on('typing')
@redis_guard(notify=False)
def handle_typing(data):
    room = data['room']
    username = session_user()
    is_typing = data['isTyping']
    payload = {'room': room, 'username': username, 'isTyping': is_typing}

    if room.startswith('private_'):
        chat = get_private_chat(room)
        if chat and chat['status'] == 'active':
            notify_users(chat, 'updateTyping', payload)
        return

    socketio.emit('updateTyping', payload, room=room, include_self=False)