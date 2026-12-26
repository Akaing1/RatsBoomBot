import asyncio
from contextlib import asynccontextmanager


@asynccontextmanager
async def immediate_transaction(connection):
    # Reserve the writer before reading balances: a deferred read snapshot
    # cannot always be upgraded after another connection commits a write.
    try:
        await connection.execute("BEGIN IMMEDIATE")
    except asyncio.CancelledError:
        # The worker can still run a queued BEGIN after its waiter was cancelled.
        await connection.rollback()
        raise
    try:
        yield
        await connection.commit()
    except BaseException:
        await connection.rollback()
        raise
