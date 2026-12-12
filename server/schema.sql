-- Database schema. Safe to run on every startup: every statement is IF NOT EXISTS,
-- so it creates what is missing and leaves existing tables and data alone.

-- User accounts
CREATE TABLE IF NOT EXISTS users (
    id       SERIAL PRIMARY KEY,
    name     VARCHAR(80)  NOT NULL,
    password VARCHAR(255) NOT NULL          -- bcrypt hash, never the plain password
);

-- Usernames are unique regardless of casing: "Alice" and "alice" collide
CREATE UNIQUE INDEX IF NOT EXISTS users_name_lower_idx ON users (lower(name));


-- Message history
CREATE TABLE IF NOT EXISTS messages (
    id         SERIAL PRIMARY KEY,
    room       VARCHAR(200) NOT NULL,
    sender     VARCHAR(80)  NOT NULL,
    body       TEXT         NOT NULL,
    created_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Speeds up loading a chat's recent messages
CREATE INDEX IF NOT EXISTS ix_messages_room_id ON messages (room, id);


-- Private chat requests and chats
CREATE TABLE IF NOT EXISTS chats (
    room       VARCHAR(200) PRIMARY KEY, 
    user_a     VARCHAR(80)  NOT NULL,
    user_b     VARCHAR(80)  NOT NULL,
    requester  VARCHAR(80)  NOT NULL,
    status     VARCHAR(10)  NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending', 'active')),
    created_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Rebuilding a user's sidebar looks chats up by either participant
CREATE INDEX IF NOT EXISTS chats_user_a_idx ON chats (lower(user_a));
CREATE INDEX IF NOT EXISTS chats_user_b_idx ON chats (lower(user_b));


-- Group membership
CREATE TABLE IF NOT EXISTS group_members (
    room     VARCHAR(200) NOT NULL,         -- group_name
    username VARCHAR(80)  NOT NULL,
    PRIMARY KEY (room, username)
);

CREATE INDEX IF NOT EXISTS group_members_username_idx ON group_members (username);