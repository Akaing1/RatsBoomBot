"""Recognize additive v19 schemas when the UAT service returns to an older checkout."""
import os

_NAMES = {107: "youtube_identity", 108: "recap_channel_chat", 109: "owner_activity"}
_INDEXES = {
    108: ("recap_channel_chat ON recap_daily (broadcaster_id, day, user_id, messages) WHERE messages > 0",),
    109: ("owner_streams ON recap_streams(broadcaster_id, first_seen)",
          "owner_categories ON recap_categories(broadcaster_id, interval_started_at, category)",
          "owner_commands ON recap_counts(broadcaster_id, year, amount) WHERE kind='command'"),
}


async def compatible_addition(connection, registered, version, name):
    if (os.getenv("ENVIRONMENT", "").strip().lower() != "uat"
            or not 106 <= len(registered) < version <= 109
            or registered[106].name != "discord_interaction_receipts"
            or _NAMES.get(version) != name):
        return False
    if version == 107:
        columns = await connection.fetchall("PRAGMA table_info(youtube_chat_connections)")
        if [(r["name"], r["type"], r["notnull"], r["dflt_value"], r["pk"]) for r in columns[-2:]] != [
            ("google_subject_key", "TEXT", 0, None, 0), ("google_client_id", "TEXT", 0, None, 0)]:
            return False
        # An older client must never replace a link with an established binding.
        return not await connection.fetchone(
            "SELECT 1 FROM youtube_chat_connections WHERE google_subject_key IS NOT NULL "
            "OR google_client_id IS NOT NULL LIMIT 1")
    for definition in _INDEXES[version]:
        row = await connection.fetchone(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (definition.split()[0],))
        if not row or " ".join((row["sql"] or "").split()) != "CREATE INDEX " + definition:
            return False
    return True
