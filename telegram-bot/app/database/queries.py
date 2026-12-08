from datetime import datetime

from app.database.db import get_pool


async def add_expense(
    user_id: int,
    category: str,
    amount: int,
    created_at: datetime
):
    await get_pool().execute("""
        INSERT INTO expenses (user_id, category, amount, created_at)
        VALUES ($1, $2, $3, $4)
    """, user_id, category, amount, created_at)


async def get_expenses(
    user_id: int | None,
    start: datetime,
    end: datetime
):
    return await get_pool().fetch("""
        SELECT category, SUM(amount)
        FROM expenses
        WHERE ($1::bigint IS NULL OR user_id = $1)
            AND created_at >= $2
            AND created_at < $3
        GROUP BY category
        ORDER BY SUM(amount) DESC
    """, user_id, start, end)


async def get_user_expenses(
    start: datetime,
    end: datetime
):
    return await get_pool().fetch("""
        SELECT user_id, SUM(amount) AS total
        FROM expenses
        WHERE created_at >= $1
            AND created_at < $2
        GROUP BY user_id
        ORDER BY total DESC
    """, start, end)