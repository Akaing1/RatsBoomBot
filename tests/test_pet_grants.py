import asyncio
import sqlite3

import asqlite
import pytest

from pets.service import PetService, SUMMON_PASSIVES
from scripts import grant_pet
from storage.migration_runner import run_migrations


@pytest.mark.asyncio
async def test_grant_identity_selectors(tmp_path, monkeypatch):
    path = tmp_path / "pets.db"
    monkeypatch.setattr(grant_pet.settings, "DATABASE_PATH", str(path))
    async with asqlite.create_pool(str(path)) as db:
        await run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("""INSERT INTO chatter_identities(user_id, login, display_name)
                VALUES ('100','other','Target'), ('101','target','Target'), ('102','third','Unique')""")
            await conn.commit()
        pets = PetService(db)
        await grant_pet.grant_pet("@TARGET")
        assert (await pets.get_equipped_pet("101")).pet_id == "dungeon_bat"
        await grant_pet.grant_pet("id:100", "rat")
        await grant_pet.grant_pet("Unique", "fox")
        for selector in ("Target", "@Unique", "id:999"):
            with pytest.raises(SystemExit):
                await grant_pet.grant_pet(selector, "wolf")
        for uid, expected in (("100", "explosive_rat"), ("101", "dungeon_bat"), ("102", "sleepy_fox")):
            assert [pet.pet_id for pet in await pets.get_collection(uid)] == [expected]
            assert (await pets.get_equipped_pet(uid)).pet_id == expected


@pytest.mark.asyncio
async def test_cancel_grant_rolls_back_before_connection_reuse(tmp_path, monkeypatch):
    path = tmp_path / "pets.db"
    async with asqlite.create_pool(str(path), size=1) as db:
        await run_migrations(db)
        pets = PetService(db)
        await pets.grant_rat("viewer")
        async with db.acquire() as conn:
            connection_type = type(conn)
        original = connection_type.fetchone

        async def interrupt(self, sql, *args, **kwargs):
            if "SELECT id FROM user_pets" in sql:
                raise asyncio.CancelledError
            return await original(self, sql, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(connection_type, "fetchone", interrupt)
            with pytest.raises(asyncio.CancelledError):
                await pets.grant_bat("viewer")
        async with db.acquire() as conn:
            await conn.commit()
        with sqlite3.connect(path) as reader:
            assert reader.execute("SELECT pet_id FROM user_pets").fetchall() == [("explosive_rat",)]
        assert (await pets.get_equipped_pet("viewer")).pet_id == "explosive_rat"


@pytest.mark.asyncio
async def test_grant_catalog_matches_seeded_summons(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "pets.db")) as db:
        await run_migrations(db)
        pets = PetService(db)
        seeded = {pet["pet_id"] for pet in await pets.get_unobtained_pets("viewer")}
        assert seeded == set(SUMMON_PASSIVES)
        assert len(grant_pet.PET_CATALOG) == len(seeded)
        for pet_id, passive in grant_pet.PET_CATALOG.values():
            assert (await pets.grant_pet("viewer", pet_id, passive)).passive_type == SUMMON_PASSIVES[pet_id]
