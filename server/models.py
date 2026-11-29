from server.extensions import db
from datetime import datetime, timezone

# Relational DB User Schema
class User(db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    password = db.Column(db.String(255), unique=False, nullable=False)


class Message(db.Model):
    __tablename__ = 'messages'

    id = db.Column(db.Integer, primary_key=True)
    room = db.Column(db.String(200), nullable=False)      # private_a_b or group_x
    sender = db.Column(db.String(80), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (db.Index('ix_messages_room_id', 'room', 'id'),)


class Chat(db.Model):
    __tablename__ = 'chats'

    room = db.Column(db.String(200), primary_key=True)
    user_a = db.Column(db.String(80), nullable=False)
    user_b = db.Column(db.String(80), nullable=False)
    requester = db.Column(db.String(80), nullable=False)
    status = db.Column(db.String(10), nullable=False, default='pending')  # pending | active
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )

class GroupMember(db.Model):
    __tablename__ = 'group_members'

    room = db.Column(db.String(200), primary_key=True)       # group_name
    username = db.Column(db.String(80), primary_key=True)    # stored lowercase