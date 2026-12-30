


import asyncio
import logging
import sys
from pathlib import Path
from time import perf_counter
from aiohttp import ClientError
from aiohttp.web_runner import GracefulExit

import asqlite
import uvicorn
from rich.logging import RichHandler
from twitchio.authentication import OAuth
from twitchio.exceptions import HTTPException, InvalidTokenException

from bot.bot import TwitchBot
from app.connection_watchdog import watch_connection
from app.runtime_logs import runtime_log_buffer
from app.performance_log import record_performance
from config.settings import settings
from config.version import APP_NAME, APP_VERSION
from storage.database import setup_database
from web.app import app as admin_app
from web.state import clear_runtime, set_runtime

LOGGER = logging.getLogger("RatBoomBot")
SEPARATOR = "=" * 60


async def run_services(bot: TwitchBot, admin_server: uvicorn.Server) -> None:
    bot_task = asyncio.create_task(bot.start(load_tokens=False), name="twitch-bot")
    admin_task = asyncio.create_task(admin_server.serve(), name="admin-dashboard")
    watchdog_task = asyncio.create_task(watch_connection(bot), name="connection-watchdog")
    tasks = {bot_task, admin_task, watchdog_task}
    performance_task = asyncio.create_task(record_performance(bot), name="performance-log")

    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        if watchdog_task not in done:
            watchdog_task.cancel()
            await asyncio.gather(watchdog_task, return_exceptions=True)
            pending.discard(watchdog_task)

        for task in done:
            exception = task.exception()

            if exception is not None:
                raise exception

        if admin_task in done and not bot_task.done():
            LOGGER.info("[Shutdown] Admin dashboard stopped; closing Twitch bot.")
            await bot.close()

        if bot_task in done and not admin_task.done():
            LOGGER.info("[Shutdown] Twitch bot stopped; closing admin dashboard.")
            admin_server.should_exit = True

        if pending:
            await asyncio.gather(*pending)
    finally:
        watchdog_task.cancel()
        performance_task.cancel()
        await asyncio.gather(performance_task, return_exceptions=True)
        admin_server.should_exit = True

        if not bot_task.done():
            await bot.close()

        await asyncio.gather(*tasks, return_exceptions=True)


async def _validate_stored_identity(oauth: OAuth, user_id: str, token: str) -> int:
    identity = await oauth.validate_token(token)
    if identity.user_id != user_id or not identity.login or identity.client_id != settings.CLIENT_ID:
        raise RuntimeError(f"OAuth identity mismatch for user {user_id}. Authorization not activated.")
    return identity.expires_in


async def _needs_rotation(oauth: OAuth, user_id: str, token: str) -> bool:
    try:
        expires_in = await _validate_stored_identity(oauth, user_id, token)
    except HTTPException as error:
        if error.status == 401:
            return True
        raise

    # TwitchIO refreshes at <= 3600 seconds. Leave time for its own validation.
    return expires_in <= 3660


async def _rotate_stored_token(oauth: OAuth, database, user_id: str, token: str, refresh: str):
    try:
        pair = await oauth.refresh_token(refresh)
    except HTTPException as error:
        raise InvalidTokenException("OAuth refresh failed", type_="refresh", original=error) from None

    if not pair.access_token or not pair.refresh_token:
        raise RuntimeError(f"Incomplete OAuth response for user {user_id}. Stored authorization retained.")

    # TwitchIO add_token does not expose a rotated pair if validation then
    # fails. Checkpoint it before validation. No runtime services are active
    # until every stored identity has been verified, including on restart.
    async with database.acquire() as connection:
        updated = await connection.fetchone(
            """UPDATE tokens SET token = ?, refresh = ?
               WHERE user_id = ? AND token = ? AND refresh = ? RETURNING user_id""",
            (pair.access_token, pair.refresh_token, user_id, token, refresh),
        )
    if updated is None:
        raise RuntimeError(f"Stored authorization changed for user {user_id}. Restart to reload it.")
    return pair.access_token, pair.refresh_token


async def load_stored_tokens(bot: TwitchBot, database, tokens) -> tuple[str, ...]:
    oauth = OAuth(client_id=settings.CLIENT_ID, client_secret=settings.CLIENT_SECRET)
    try:
        return await _restore_authorizations(bot, database, tokens, oauth)
    finally:
        await oauth.close()


async def _restore_authorizations(bot: TwitchBot, database, tokens, oauth: OAuth) -> tuple[str, ...]:
    invalid_user_ids = []

    for user_id, token, refresh_token in tokens:
        for attempt in range(3):
            try:
                if await _needs_rotation(oauth, user_id, token):
                    token, refresh_token = await _rotate_stored_token(oauth, database, user_id, token, refresh_token)
                    await _validate_stored_identity(oauth, user_id, token)
                await bot.add_token(token, refresh_token)
                break
            except InvalidTokenException as error:
                # TwitchIO also wraps outages and invalid application credentials.
                message = (error.extra or {}).get("message", "")
                if (error.invalid_type == "refresh" and error.status in (400, 401)
                        and str(message).strip().casefold() == "invalid refresh token"):
                    async with database.acquire() as connection:
                        await connection.execute(
                            "DELETE FROM tokens WHERE user_id = ? AND token = ? AND refresh = ?",
                            (user_id, token, refresh_token),
                        )
                    LOGGER.warning("[OAuth] Refresh rejected for user %s. Reloading authorizations.", user_id)
                    invalid_user_ids.append(user_id)
                    break
            except (HTTPException, ClientError, TimeoutError):
                pass

            # Leave the exception handler before raising. TwitchIO may include
            # the raw token in its exception message and chained traceback.
            if attempt == 2:
                raise RuntimeError(f"Could not verify OAuth for user {user_id}. Stored authorization retained.")
            await asyncio.sleep(2 ** attempt)

    return tuple(invalid_user_ids)


async def run_runtime() -> None:
    startup_started_at = perf_counter()
    database_path = Path(settings.DATABASE_PATH)
    league_database_path = Path(settings.LEAGUE_DATABASE_PATH)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    league_database_path.parent.mkdir(parents=True, exist_ok=True)

    LOGGER.info(SEPARATOR)
    LOGGER.info("[Startup] %s v%s starting.", APP_NAME, APP_VERSION)
    LOGGER.info("[Startup] Python %s", sys.version.split()[0])
    LOGGER.info("[Startup] Database path: %s", database_path)
    LOGGER.info("[Startup] League database path: %s", league_database_path)
    LOGGER.info("[Startup] Admin dashboard: %s", settings.ADMIN_BASE_URL)
    LOGGER.info(SEPARATOR)

    LOGGER.info("[Database] Opening SQLite connection pool.")

    try:
        async with asqlite.create_pool(str(database_path)) as database, asqlite.create_pool(str(league_database_path)) as league_database:
            LOGGER.info("[Database] SQLite connection pool opened.")

            while True:
                setup_started_at = perf_counter()
                tokens, subscriptions, broadcaster_ids = await setup_database(database)

                LOGGER.info(
                    "[Database] Startup data loaded in %.3f seconds: "
                    "%d tokens, %d broadcasters, %d EventSub subscriptions.",
                    perf_counter() - setup_started_at,
                    len(tokens),
                    len(broadcaster_ids),
                    len(subscriptions)
                )

                LOGGER.info("[Runtime] Creating Twitch bot instance.")

                async with TwitchBot(token_database=database, league_database=league_database, subs=subscriptions, broadcaster_ids=broadcaster_ids) as bot:
                    LOGGER.info("[OAuth] Loading %d stored OAuth tokens.", len(tokens))
                    invalid_user_ids = await load_stored_tokens(bot, database, tokens)

                    if invalid_user_ids:
                        LOGGER.warning("[OAuth] Detected %d rejected refresh token(s); rebuilding runtime state.", len(invalid_user_ids))
                        continue

                    LOGGER.info("[OAuth] Stored OAuth tokens loaded.")

                    set_runtime(twitch_bot=bot, token_database=database)

                    LOGGER.info("[Runtime] Shared runtime state initialized.")

                    admin_config = uvicorn.Config(
                        admin_app,
                        host=settings.ADMIN_HOST,
                        port=settings.ADMIN_PORT,
                        log_level="info",
                        timeout_graceful_shutdown=10,
                        proxy_headers=settings.TRUST_PROXY_HEADERS,
                        forwarded_allow_ips="127.0.0.1" if settings.TRUST_PROXY_HEADERS else None
                    )

                    admin_server = uvicorn.Server(admin_config)

                    LOGGER.info("[Runtime] Starting Twitch bot.")
                    LOGGER.info(
                        "[Dashboard] Starting admin dashboard at %s.",
                        settings.ADMIN_BASE_URL
                    )
                    LOGGER.info(
                        "[Startup] Runtime initialization completed in %.3f seconds.",
                        perf_counter() - startup_started_at
                    )

                    try:
                        await run_services(bot, admin_server)
                    finally:
                        clear_runtime()
                        LOGGER.info("[Runtime] Shared runtime state cleared.")

                break
    except asyncio.CancelledError:
        LOGGER.info("[Shutdown] Runtime tasks were cancelled.")
    except Exception:
        LOGGER.exception("[Startup] Fatal error while running RatBoomBot.")
        raise
    finally:
        LOGGER.info("[Shutdown] Runtime resources released.")


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(rich_tracebacks=True, markup=True)],
        force=True
    )

    logger = logging.getLogger("RatBoomBot")

    if runtime_log_buffer not in logger.handlers:
        logger.addHandler(runtime_log_buffer)


def run() -> None:
    configure_logging()

    try:
        asyncio.run(run_runtime())
    except (KeyboardInterrupt, GracefulExit):
        LOGGER.info("[Shutdown] Shutdown requested.")
    except Exception:
        LOGGER.critical("[Shutdown] RatBoomBot stopped because of a fatal error.")
        raise
    else:
        LOGGER.info("[Shutdown] RatBoomBot stopped cleanly.")
