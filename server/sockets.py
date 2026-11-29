import json
import logging
import functools
from flask import request, session
from flask_socketio import join_room, leave_room, emit, rooms
from redis.exceptions import RedisError
from server.extensions import socketio, redis_client, db
from sqlalchemy.exc import SQLAlchemyError
from server.models import Message

logger = logging.getLogger(__name__)

# Auto-expire unanswered pending chat requests after 7 days (in seconds)
PENDING_REQUEST_TTL = 604800

# Safe TTL disconnect from room session for single member
SID_TTL = 86400
HISTORY_LIMIT = 50
MAX_MESSAGE_LENGTH = 2000

# Turns a Message row into the dict the frontend receives
def serialize_message(m):
    return {'id': m.id, 'sender': m.sender, 'message': m.body, 'sentAt': m.created_at.isoformat()}

# Saves a message; returns its dict, or None if the database write failed
def save_message(room, sender, body):
    try:
        msg = Message(room=room, sender=sender, body=body)
        db.session.add(msg)
        db.session.commit()
        return serialize_message(msg)
    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Could not save message in %s", room)
        return None

# Returns the most recent messages for a room, oldest first
def fetch_history(room):
    rows = db.session.scalars(
        db.select(Message).where(Message.room == room)
        .order_by(Message.id.desc()).limit(HISTORY_LIMIT)
    ).all()
    return [serialize_message(m) for m in reversed(rows)]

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


# ------------------------------------------------------- Redis storage helpers

# Converts raw byte strings returned by redis into readable python strings
def _text(value):
    return value.decode('utf-8') if isinstance(value, bytes) else value

# Wraps a socket handler so a Redis outage is logged and reported to the user
# instead of silently killing the event (the page would otherwise just do nothing)
def redis_guard(notify=True):
    def decorator(handler):
        @functools.wraps(handler)
        def wrapper(data=None):
            try:
                return handler(data)
            except RedisError:
                logger.exception("Redis error in %s", handler.__name__)
                if notify:
                    emit('chat_error', {'message': 'Server storage is unavailable. Please try again.'})
        return wrapper
    return decorator

# Retrieves a private chat dictionary from Redis and deserializes the users list
def get_private_chat(room):
    raw = redis_client.hgetall(f"private_chat:{room}")
    if not raw:
        return None
    data = {_text(k): _text(v) for k, v in raw.items()}
    data['users'] = json.loads(data['users'])
    return data

# Saves or updates a private chat in Redis and indexes the room under both users
def save_private_chat(room, users, requester, status):
    redis_client.hset(f"private_chat:{room}", mapping={
        'users': json.dumps(users),
        'requester': requester,
        'status': status
    })
    for u in users:
        redis_client.sadd(f"user_chats:{u.lower()}", room)

    if status == 'pending':
        redis_client.expire(f"private_chat:{room}", PENDING_REQUEST_TTL)
    else:
        redis_client.persist(f"private_chat:{room}")

# Deletes a declined private chat from Redis and cleans up both users' room indexes
def delete_private_chat(room, users):
    redis_client.delete(f"private_chat:{room}")
    for u in users:
        redis_client.srem(f"user_chats:{u.lower()}", room)


# Scans Redis memory for a user's chats and sorts them into incoming,
# outgoing, and active lists to rebuild their sidebar on reconnect
def build_sync(username):
    me = username.lower()
    incoming, outgoing, active = [], [], []
    room_ids = redis_client.smembers(f"user_chats:{me}")

    for room in room_ids:
        chat = get_private_chat(room)
        if not chat:
            redis_client.srem(f"user_chats:{me}", room)
            continue
        partner = other_user(chat, me)
        if chat['status'] == 'active':
            active.append({'room': room, 'partner': partner})
        elif chat['requester'].lower() == me:
            outgoing.append({'room': room, 'partner': partner})
        else:
            incoming.append({'room': room, 'partner': partner})

    groups = list(redis_client.smembers(f"user_groups:{me}"))
    return {'incoming': incoming, 'outgoing': outgoing, 'active': active, 'groups': groups}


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
    except SQLAlchemyError:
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
    else:
        delete_private_chat(room, chat['users'])
        notify_users(chat, 'chat_declined', {'room': room, 'by': responder})


# -------------------------------------------------------------- room joining

# Handles room joins by connecting the user to the socket channel,
# tracking their session ID for disconnect cleanup, and syncing offline chats
@socketio.on('join')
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
    redis_client.setex(f"sid_user:{sid}", SID_TTL, username)
    redis_client.sadd(f"sid_rooms:{sid}", room)
    redis_client.expire(f"sid_rooms:{sid}", SID_TTL)

    redis_client.sadd(f"room_members:{room}", username)
    update_members(room)

    if is_personal_room(room):
        # Send pending requests and accepted chats that happened while offline
        emit('sync_chats', build_sync(username))

    if room.startswith('group_'):
        redis_client.sadd(f"user_groups:{username.lower()}", room)

        # Send the group's recent messages to the user who just joined
        try:
            emit('chat_history', {'room': room, 'messages': fetch_history(room)})
        except SQLAlchemyError:
            logger.exception("Could not load history for %s", room)

        socketio.emit('received_message', {
            'room': room,
            'message': f'{username} has entered the room.',
            'sender': 'System',
            'status': 'active'
        }, room=room)

# The logged-in username from the signed session cookie (None if not logged in)
def session_user():
    return session.get('userName')

# Refuse socket connections from browsers that haven't logged in
@socketio.on('connect')
def on_connect():
    if not session_user():
        return False

# Handles room disconnections by removing the user from the socket channel,
# cleaning up the member list, and alerting group chats that the user left
@socketio.on('leave')
def on_leave(data):
    username = session_user()
    room = data['room']
    sid = request.sid
    leave_room(room)

    redis_client.srem(f"sid_rooms:{sid}", room)
    redis_client.srem(f"room_members:{room}", username)
    update_members(room)

    if room.startswith('group_'):
        redis_client.srem(f"user_groups:{username.lower()}", room)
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
# (notify=False: a dropped typing indicator isn't worth an error popup on every keystroke)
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