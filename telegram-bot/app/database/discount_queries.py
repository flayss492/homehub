from datetime import datetime, timezone

from app.database.db import get_pool


async def get_discount_cards(user_id: int):
    return await get_pool().fetch("""
        SELECT id, shop_name
        FROM discount_cards
        WHERE user_id = $1
        ORDER BY LOWER(shop_name)
    """, user_id)


async def get_discount_card(card_id: int, user_id: int):
    return await get_pool().fetchrow("""
        SELECT shop_name, photo_path
        FROM discount_cards
        WHERE id = $1 AND user_id = $2
    """, card_id, user_id)


async def save_discount_card(
    user_id: int,
    shop_name: str,
    photo_path: str
):
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            old_path = await conn.fetchval("""
                SELECT photo_path
                FROM discount_cards
                WHERE user_id = $1 AND LOWER(shop_name) = LOWER($2)
            """, user_id, shop_name)

            await conn.execute("""
                INSERT INTO discount_cards (
                    user_id, shop_name, photo_path, created_at
                )
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (user_id, LOWER(shop_name))
                DO UPDATE SET
                    photo_path = EXCLUDED.photo_path,
                    created_at = EXCLUDED.created_at
            """, user_id, shop_name, photo_path, datetime.now(timezone.utc))

    return old_path