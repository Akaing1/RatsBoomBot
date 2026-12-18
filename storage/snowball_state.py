from math import ceil
from time import time

from storage.transactions import immediate_transaction


def timeout_seconds(layers: int) -> int:
    return 5 + layers


async def roll(db, channel, user, name):
    async with db.acquire() as conn, immediate_transaction(conn):
        key = (channel, user)
        await conn.execute("INSERT OR IGNORE INTO snowball_state_2026(channel,user_id) VALUES (?,?)", key)
        row = await conn.fetchone("SELECT * FROM snowball_state_2026 WHERE channel=? AND user_id=?", key)
        now = time()
        if now < row["roll_ready"]:
            if row["warned"]:
                return None
            await conn.execute("UPDATE snowball_state_2026 SET warned=1 WHERE channel=? AND user_id=?", key)
            return "Catch your breath! The snow needs a moment to settle."
        if row["layers"] == 5:
            return "Five layers already! Pick a chatter and let it fly."
        layers = row["layers"] + 1
        await conn.execute("UPDATE snowball_state_2026 SET layers=?,roll_ready=?,warned=0 WHERE channel=? AND user_id=?",
                           (layers, now + 120, *key))
        return f"{name} has packed {layers}/5 layers of snow! Next throw: {timeout_seconds(layers)} seconds on hit or miss."


async def reserve_throw(db, channel, user, duration, consume_layers):
    """Atomically reserve either command's cooldown. Only a snowball spends layers."""
    async with db.acquire() as conn, immediate_transaction(conn):
        key = (channel, user)
        await conn.execute("INSERT OR IGNORE INTO snowball_state_2026(channel,user_id) VALUES (?,?)", key)
        row = await conn.fetchone("SELECT layers,throw_ready FROM snowball_state_2026 WHERE channel=? AND user_id=?", key)
        now = time()
        if row["throw_ready"] > now:
            return ceil(row["throw_ready"] - now), 0
        await conn.execute("UPDATE snowball_state_2026 SET throw_ready=?, layers=? WHERE channel=? AND user_id=?",
                           (now + duration, 0 if consume_layers else row["layers"], *key))
        return 0, row["layers"]
