import aiosqlite
import time

DB_PATH = "bot.db"

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                subscription_end INTEGER
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS pending_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                tariff_id TEXT,
                amount INTEGER,
                timestamp INTEGER,
                status TEXT DEFAULT 'pending'
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS support_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                message_text TEXT,
                timestamp INTEGER,
                replied INTEGER DEFAULT 0,
                admin_id INTEGER
            )
        """)
        await db.commit()

# ---------- Настройки (сеттинги) ----------
async def get_setting(key: str, default: str = None) -> str | None:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cursor.fetchone()
        return row[0] if row else default

async def set_setting(key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        await db.commit()

async def initialize_defaults(bank_card_fallback: str = "2200 1546 8681 6124"):
    """Записывает настройки по умолчанию, если их ещё нет."""
    defaults = {
        "tariff_1_day_price": "100",
        "tariff_7_days_price": "500",
        "tariff_30_days_price": "1500",
        "bank_name": "Альфа-банка",
        "bank_card": bank_card_fallback,
    }
    for key, value in defaults.items():
        if await get_setting(key) is None:
            await set_setting(key, value)

# ---------- API-ключ OpenAI ----------
async def get_openai_key() -> str | None:
    return await get_setting("openai_api_key")

async def set_openai_key(api_key: str):
    await set_setting("openai_api_key", api_key)

async def delete_openai_key():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM settings WHERE key='openai_api_key'")
        await db.commit()

# ---------- Подписки ----------
async def get_user_subscription_end(user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT subscription_end FROM users WHERE user_id=?", (user_id,))
        row = await cursor.fetchone()
        return row[0] if row else 0

async def set_subscription(user_id: int, end_timestamp: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO users (user_id, subscription_end) VALUES (?, ?)",
            (user_id, end_timestamp)
        )
        await db.commit()

async def get_subscription_stats() -> tuple[int, int]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM users")
        total = (await cursor.fetchone())[0]
        now = int(time.time())
        cursor = await db.execute("SELECT COUNT(*) FROM users WHERE subscription_end > ?", (now,))
        active = (await cursor.fetchone())[0]
        return total, active

# ---------- Заявки на оплату ----------
async def add_pending_payment(user_id: int, tariff_id: str, amount: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO pending_payments (user_id, tariff_id, amount, timestamp, status) VALUES (?, ?, ?, ?, 'pending')",
            (user_id, tariff_id, amount, int(time.time()))
        )
        await db.commit()
        return cursor.lastrowid

async def get_pending_payment(payment_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, user_id, tariff_id, amount, status FROM pending_payments WHERE id=?",
            (payment_id,)
        )
        row = await cursor.fetchone()
        if row:
            return {
                "id": row[0],
                "user_id": row[1],
                "tariff_id": row[2],
                "amount": row[3],
                "status": row[4]
            }
        return None

async def update_pending_payment_status(payment_id: int, status: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE pending_payments SET status=? WHERE id=?",
            (status, payment_id)
        )
        await db.commit()

# ---------- Обращения в поддержку ----------
async def add_support_message(user_id: int, text: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO support_messages (user_id, message_text, timestamp, replied) VALUES (?, ?, ?, 0)",
            (user_id, text, int(time.time()))
        )
        await db.commit()
        return cursor.lastrowid

async def get_unreplied_messages(limit: int = 10) -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, user_id, message_text, timestamp FROM support_messages WHERE replied=0 ORDER BY timestamp DESC LIMIT ?",
            (limit,)
        )
        rows = await cursor.fetchall()
        return [{"id": r[0], "user_id": r[1], "text": r[2], "timestamp": r[3]} for r in rows]

async def mark_message_replied(message_id: int, admin_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE support_messages SET replied=1, admin_id=? WHERE id=?",
            (admin_id, message_id)
        )
        await db.commit()