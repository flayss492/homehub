from datetime import datetime, timezone

from app.database.db import get_pool


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


async def save_user(
    user_id: int,
    username: str | None,
    first_name: str | None
):
    await get_pool().execute("""
        INSERT INTO users (user_id, username, first_name, updated_at)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (user_id) DO UPDATE SET
            username = EXCLUDED.username,
            first_name = EXCLUDED.first_name,
            updated_at = EXCLUDED.updated_at
    """, user_id, username.lower() if username else None, first_name, now_utc())


async def find_user_by_username(username: str):
    username = username.strip().lstrip("@").lower()

    return await get_pool().fetchrow("""
        SELECT user_id, username, first_name
        FROM users
        WHERE username = $1
    """, username)


async def create_shopping_list(
    owner_id: int,
    items: list[str]
):
    now = now_utc()

    async with get_pool().acquire() as conn:
        async with conn.transaction():
            list_id = await conn.fetchval("""
                INSERT INTO shopping_lists (owner_id, created_at)
                VALUES ($1, $2)
                RETURNING id
            """, owner_id, now)

            await conn.execute("""
                INSERT INTO shopping_list_members (
                    list_id, user_id, role, joined_at
                )
                VALUES ($1, $2, 'owner', $3)
            """, list_id, owner_id, now)

            await conn.executemany("""
                INSERT INTO shopping_items (
                    list_id, name, position, created_at
                )
                VALUES ($1, $2, $3, $4)
            """, [
                (list_id, name, position, now)
                for position, name in enumerate(items)
            ])

    return list_id


async def get_shopping_items(list_id: int):
    return await get_pool().fetch("""
        SELECT id, name, is_done, position
        FROM shopping_items
        WHERE list_id = $1
        ORDER BY position, id
    """, list_id)


async def is_list_member(
    list_id: int,
    user_id: int
) -> bool:
    return await get_pool().fetchval("""
        SELECT EXISTS (
            SELECT 1
            FROM shopping_list_members
            WHERE list_id = $1 AND user_id = $2
        )
    """, list_id, user_id)


async def mark_item_done(
    list_id: int,
    item_id: int
):
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("""
                UPDATE shopping_items
                SET is_done = TRUE
                WHERE id = $1 AND list_id = $2
            """, item_id, list_id)

            remaining = await conn.fetchval("""
                SELECT COUNT(*)
                FROM shopping_items
                WHERE list_id = $1 AND is_done = FALSE
            """, list_id)

            if remaining == 0:
                await conn.execute("""
                    UPDATE shopping_lists
                    SET status = 'completed',
                        completed_at = $1
                    WHERE id = $2
                """, now_utc(), list_id)

    return remaining == 0


async def add_list_member(
    list_id: int,
    user_id: int
):
    await get_pool().execute("""
        INSERT INTO shopping_list_members (
            list_id, user_id, role, joined_at
        )
        VALUES ($1, $2, 'member', $3)
        ON CONFLICT DO NOTHING
    """, list_id, user_id, now_utc())


async def save_shopping_message(
    list_id: int,
    user_id: int,
    chat_id: int,
    message_id: int
):
    await get_pool().execute("""
        INSERT INTO shopping_messages (
            list_id, user_id, chat_id, message_id, is_pinned
        )
        VALUES ($1, $2, $3, $4, FALSE)
        ON CONFLICT (list_id, user_id, chat_id)
        DO UPDATE SET
            message_id = EXCLUDED.message_id,
            is_pinned = FALSE
    """, list_id, user_id, chat_id, message_id)


async def get_shopping_messages(list_id: int):
    return await get_pool().fetch("""
        SELECT user_id, chat_id, message_id, is_pinned
        FROM shopping_messages
        WHERE list_id = $1
    """, list_id)


async def set_message_pinned(
    list_id: int,
    user_id: int,
    chat_id: int,
    is_pinned: bool
):
    await get_pool().execute("""
        UPDATE shopping_messages
        SET is_pinned = $1
        WHERE list_id = $2
            AND user_id = $3
            AND chat_id = $4
    """, is_pinned, list_id, user_id, chat_id)


async def get_shopping_list_info(list_id: int):
    return await get_pool().fetchrow("""
        SELECT owner_id, status
        FROM shopping_lists
        WHERE id = $1
    """, list_id)


async def remove_list_member(
    list_id: int,
    user_id: int
):
    await get_pool().execute("""
        DELETE FROM shopping_list_members
        WHERE list_id = $1 AND user_id = $2
    """, list_id, user_id)


async def get_share_candidates(exclude_user_id: int):
    return await get_pool().fetch("""
        SELECT user_id, username, first_name
        FROM users
        WHERE user_id != $1
        ORDER BY
            CASE WHEN username IS NULL OR username = '' THEN 1 ELSE 0 END,
            LOWER(username),
            LOWER(first_name)
    """, exclude_user_id)


async def add_shopping_items(list_id: int, names: list[str]):
    now = now_utc()

    async with get_pool().acquire() as conn:
        async with conn.transaction():
            last_position = await conn.fetchval("""
                SELECT COALESCE(MAX(position), 0)
                FROM shopping_items
                WHERE list_id = $1
            """, list_id)

            rows = []
            for name in names:
                last_position += 1
                rows.append((list_id, name, last_position, now))

            await conn.executemany("""
                INSERT INTO shopping_items (
                    list_id, name, position, is_done, created_at
                )
                VALUES ($1, $2, $3, FALSE, $4)
            """, rows)


async def delete_shopping_message(
    list_id: int,
    user_id: int,
    chat_id: int,
):
    await get_pool().execute("""
        DELETE FROM shopping_messages
        WHERE list_id = $1 AND user_id = $2 AND chat_id = $3
    """, list_id, user_id, chat_id)