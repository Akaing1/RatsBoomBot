"""Historical migrations owned by core."""

from storage.migrations.core.v083_moderation_shadow import migrate as migrate_083
from storage.migrations.core.v084_streamer_setup import migrate as migrate_084
from .v090_recap_daily import migrate as migrate_090
from .v096_stream_start_posts import migrate as migrate_096
from .v097_recap_activity import migrate as migrate_097
from .v098_recap_details import migrate as migrate_098
from .v099_temporary_vips import migrate as migrate_099
from .v100_patch_note_delivery import migrate as migrate_100
from .v101_custom_command_revisions import migrate as migrate_101
from .v102_discord_stream_posts import migrate as migrate_102
from .v103_discord_destinations import migrate as migrate_103
from .v104_youtube_upload_inbox import migrate as migrate_104
from .v105_discord_viewer_links import migrate as migrate_105
from .v106_discord_interaction_receipts import migrate as migrate_106
from .v107_youtube_identity import migrate as migrate_107
from .v108_recap_channel_chat import migrate as migrate_108
from .v109_owner_activity import migrate as migrate_109
from .v110_analytics_directory import migrate as migrate_110
from .v111_stream_samples import migrate as migrate_111
from storage.migrations.model import Migration

from .v001_initial_schema import migrate as migrate_001
from .v002_redeem_stats import migrate as migrate_002
from .v003_administrators import migrate as migrate_003
from .v004_imported_redeem_totals import migrate as migrate_004
from .v005_redemption_activity import migrate as migrate_005
from .v006_second_redeem import migrate as migrate_006
from .v007_first_chat_shoutouts import migrate as migrate_007
from .v008_chatter_identities import migrate as migrate_008
from .v009_reklop_counter_700 import migrate as migrate_009
from .v010_viewer_queue_persistence import migrate as migrate_010
from .v012_custom_bot_identities import migrate as migrate_012
from .v013_chatter_profiles import migrate as migrate_013
from .v019_custom_bot_authorization_links import migrate as migrate_019
from .v021_patch_notes import migrate as migrate_021
from .v022_seed_crafting_patch_note import migrate as migrate_022
from .v037_chatter_profile_images import migrate as migrate_037
from .v038_live_command_roll_limits import migrate as migrate_038
from .v039_command_slowmode import migrate as migrate_039
from .v040_youtube_chat import migrate as migrate_040
from .v041_viewer_queue_blacklist import migrate as migrate_041
from .v042_viewer_queue_display_names import migrate as migrate_042
from .v043_pinned_chat_messages import migrate as migrate_043
from .v044_channel_protected_users import migrate as migrate_044
from .v045_unpublish_test_patch_note import migrate as migrate_045
from .v046_channel_quotes import migrate as migrate_046
from .v047_compact_channel_quotes import migrate as migrate_047
from .v050_viewer_sessions import migrate as migrate_050
from .v065_incoming_raid_recency import migrate as migrate_065
from .v067_follow_raid import migrate as migrate_067


from .v068_streamer_workspace import migrate as migrate_068

from .v069_for_you_archive import migrate as migrate_069

from .v070_note_management import migrate as migrate_070

from .v071_channel_access import migrate as migrate_071

from .v074_retire_view_role import migrate as migrate_074
from .v073_moderator_authorization import migrate as migrate_073
from .v072_moderator_dashboard import migrate as migrate_072

from .v076_release_16_draft import migrate as migrate_076
from .v077_chat_preferences import migrate as migrate_077
from .v078_eight_ball_history import migrate as migrate_078
from .v079_dashboard_activity import migrate as migrate_079
from .v082_custom_counters import migrate as migrate_082
from .v085_last_streamed_together import migrate as migrate_085
from .v091_raid_favorites import migrate as migrate_091
from .v092_dashboard_activity_indexes import migrate as migrate_092
from .v081_custom_commands import migrate as migrate_081

MIGRATIONS = (
    Migration(1, "initial_schema", migrate_001),
    Migration(2, "redeem_stats", migrate_002),
    Migration(3, "administrators", migrate_003),
    Migration(4, "imported_redeem_totals", migrate_004),
    Migration(5, "redemption_activity", migrate_005),
    Migration(6, "second_redeem", migrate_006),
    Migration(7, "first_chat_shoutouts", migrate_007),
    Migration(8, "chatter_identities", migrate_008),
    Migration(9, "reklop_counter_700", migrate_009),
    Migration(10, "viewer_queue_persistence", migrate_010),
    Migration(12, "custom_bot_identities", migrate_012),
    Migration(13, "chatter_profiles", migrate_013),
    Migration(19, "custom_bot_authorization_links", migrate_019),
    Migration(21, "patch_notes", migrate_021),
    Migration(22, "seed_crafting_patch_note", migrate_022),
    Migration(37, "chatter_profile_images", migrate_037),
    Migration(38, "live_command_roll_limits", migrate_038),
    Migration(39, "command_slowmode", migrate_039),
    Migration(40, "youtube_chat", migrate_040),
    Migration(41, "viewer_queue_blacklist", migrate_041),
    Migration(42, "viewer_queue_display_names", migrate_042),
    Migration(43, "pinned_chat_messages", migrate_043),
    Migration(44, "channel_protected_users", migrate_044),
    Migration(45, "unpublish_test_patch_note", migrate_045),
    Migration(46, "channel_quotes", migrate_046),
    Migration(47, "compact_channel_quotes", migrate_047),
    Migration(50, "viewer_sessions", migrate_050),
    Migration(65, "incoming_raid_recency", migrate_065),
    Migration(67, "follow_raid", migrate_067),
    Migration(68, "streamer_workspace", migrate_068),
    Migration(69, "for_you_archive", migrate_069),
    Migration(70, "note_management", migrate_070),
    Migration(71, "channel_access", migrate_071),
    Migration(72, "moderator_dashboard", migrate_072),
    Migration(73, "moderator_authorization", migrate_073),
    Migration(74, "retire_view_role", migrate_074),
    Migration(76, "release_16_draft", migrate_076),
    Migration(77, "chat_preferences", migrate_077),
    Migration(78, "eight_ball_history", migrate_078),
    Migration(79, "dashboard_activity", migrate_079),
    Migration(81, "custom_commands", migrate_081),
    Migration(82, "custom_counters", migrate_082),
    Migration(83, "moderation_shadow", migrate_083),
    Migration(84, "streamer_setup", migrate_084),
    Migration(85, "last_streamed_together", migrate_085),
    Migration(90, "recap_daily", migrate_090),
    Migration(91, "raid_favorites", migrate_091),
    Migration(92, "dashboard_activity_indexes", migrate_092),
    Migration(96, "stream_start_posts", migrate_096),
    Migration(97, "recap_activity", migrate_097),
    Migration(98, "recap_details", migrate_098),
    Migration(99, "temporary_vips", migrate_099),
    Migration(100, "patch_note_delivery", migrate_100),
    Migration(101, "custom_command_revisions", migrate_101),
    Migration(102, "discord_stream_posts", migrate_102),
    Migration(103, "discord_destinations", migrate_103),
    Migration(104, "youtube_upload_inbox", migrate_104),
    Migration(105, "discord_viewer_links", migrate_105),
    Migration(106, "discord_interaction_receipts", migrate_106),
    Migration(107, "youtube_identity", migrate_107),
    Migration(108, "recap_channel_chat", migrate_108),
    Migration(109, "owner_activity", migrate_109),
    Migration(110, "analytics_directory", migrate_110),
    Migration(111, "stream_samples", migrate_111),
)
