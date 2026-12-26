import argparse
import asyncio
from pathlib import Path

import asqlite

from pets import PetService
from pets.passives import PASSIVES
from pets.service import PET_CATALOG
from config.settings import settings
from storage.migration_runner import run_migrations


async def grant_pet(chatter: str, pet_id: str = "bat", passive_type: str | None = None) -> None:
    database_path = Path(settings.DATABASE_PATH)
    selector = chatter.strip()
    if selector.startswith("@"):
        where, params = "login = ? COLLATE NOCASE", (selector[1:],)
    elif selector.startswith("id:"):
        where, params = "user_id = ?", (selector[3:],)
    else:
        where = "user_id = ? OR login = ? COLLATE NOCASE OR display_name = ? COLLATE NOCASE"
        params = (selector,) * 3

    async with asqlite.create_pool(str(database_path)) as database:
        await run_migrations(database)
        async with database.acquire() as connection:
            matches = await connection.fetchall(
                f"SELECT user_id, display_name FROM chatter_identities WHERE {where} LIMIT 2",
                params,
            )
        if not matches:
            raise SystemExit(f"No chatter identity found for '{chatter}'.")
        if len(matches) > 1:
            raise SystemExit(f"Ambiguous identity '{chatter}'. Use @login or id:<user_id>.")
        identity = matches[0]
        service = PetService(database)
        catalog_id, default_passive = PET_CATALOG[pet_id]
        pet = await service.grant_pet(str(identity["user_id"]), catalog_id, passive_type or default_passive)
        print(
            f"Equipped {pet.display_name} for {identity['display_name']} "
            f"({pet.rarity}) with {pet.passive_name} ({pet.passive_rarity}): "
            f"{pet.passive_percent:g}% {pet.passive_description}."
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Grant and equip a pet on the selected environment.")
    parser.add_argument("chatter", help="@login, id:<user_id>, or an unambiguous Twitch login, display name or ID")
    parser.add_argument("--pet", choices=tuple(PET_CATALOG), default="bat")
    parser.add_argument("--passive", choices=tuple(PASSIVES), default=None, help="Override the pet's fixed passive for testing")
    arguments = parser.parse_args()
    asyncio.run(grant_pet(arguments.chatter, arguments.pet, arguments.passive))


if __name__ == "__main__":
    main()

