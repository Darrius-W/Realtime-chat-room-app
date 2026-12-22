-- 001_init.sql
-- Creates the initial schema: users, messages, chats and group_members.


-- users: one row per account
CREATE TABLE IF NOT EXISTS users (
    id       SERIAL PRIMARY KEY,
    name     VARCHAR(80)  NOT NULL,
    password VARCHAR(255) NOT NULL          -- bcrypt hash, never the plain password
);

-- Usernames are unique regardless of casing: "Alice" and "alice" collide
CREATE UNIQUE INDEX IF NOT EXISTS users_name_lower_idx ON users (lower(name));


-- messages: chat history for private chats and groups
CREATE TABLE IF NOT EXISTS messages (
    id         SERIAL PRIMARY KEY,
    room       VARCHAR(200) NOT NULL,
    sender     VARCHAR(80)  NOT NULL,
    body       TEXT         NOT NULL,
    created_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Speeds up loading the most recent messages of a room
CREATE INDEX IF NOT EXISTS ix_messages_room_id ON messages (room, id);


-- chats: private chats between two users, from request to accepted
CREATE TABLE IF NOT EXISTS chats (
    room       VARCHAR(200) PRIMARY KEY,
    user_a     VARCHAR(80)  NOT NULL,
    user_b     VARCHAR(80)  NOT NULL,
    requester  VARCHAR(80)  NOT NULL,       -- who sent the request
    status     VARCHAR(10)  NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending', 'active')),
    created_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Looking up a user's chats searches both columns, so each gets an index
CREATE INDEX IF NOT EXISTS chats_user_a_idx ON chats (lower(user_a));
CREATE INDEX IF NOT EXISTS chats_user_b_idx ON chats (lower(user_b));


-- group_members: who has joined which group room
CREATE TABLE IF NOT EXISTS group_members (
    room     VARCHAR(200) NOT NULL,         -- the group's room name
    username VARCHAR(80)  NOT NULL,
    PRIMARY KEY (room, username)
);

-- Speeds up finding all the groups a user belongs to
CREATE INDEX IF NOT EXISTS group_members_username_idx ON group_members (username);