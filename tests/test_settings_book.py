from collections import Counter
from html import unescape
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from bot.profiles import DEFAULT_OUTGOING_RAID_MESSAGE, ChannelProfile, activate_profile, clear_profiles
from bot.services.channels.feature_toggle import FeatureToggleService
from bot.services.channels.profile_settings import ProfileSettingsService
from web.channel.settings_book import build_settings_sections
from web.shared.common import templates


def settings_context(section='general', opening_messages=''):
    profile = ChannelProfile(channel_name='example', stream_start_messages=opening_messages)
    activate_profile('settings-test', profile)
    features = FeatureToggleService(None)
    groups = ProfileSettingsService(None).get_setting_groups('settings-test')
    states = [features.get_channel_features('settings-test'), features.get_profile_features('settings-test'), features.get_global_groups('settings-test'), features.get_global_commands('settings-test')]
    sections = build_settings_sections(groups, *states)
    return dict(
        request=Request({'type': 'http', 'query_string': f'section={section}'.encode(), 'headers': [], 'path': '/channel/settings'}),
        settings_sections=sections, broadcaster=SimpleNamespace(id='settings-test'),
        active_page='settings', csrf_token='csrf-test', customization_action='/channel/customization',
        channel_settings=SimpleNamespace(discord_url='', youtube_url='', follow_raid=False),
        chat_identity=SimpleNamespace(premium_enabled=True, connected=False),
        youtube_chat=SimpleNamespace(connected=False, configured=False), widget_urls={},
        protected_users=[], social_tab='links', command_tab='responses', loyalty_alias='points',
        url_for=lambda name, path: '/static'+path if name == 'static' else '/assets'+path,
        deployment_stamp=lambda: 'test',
    ), groups, states


def test_every_setting_and_toggle_is_assigned_exactly_once():
    try:
        context, groups, states = settings_context()
        sections = context['settings_sections']
        assert Counter(entry.definition.key for section in sections for entries in section['groups'].values() for entry in entries) == Counter(entry.definition.key for name, entries in groups.items() if name not in ('League of Legends', 'Overwatch') for entry in entries)
        assert sum(len(section['toggles']) for section in sections) == sum(map(len, states)) - 2
        chat = next(s for s in sections if s['key'] == 'chat')
        assert any(t['name'] == 'kamikaze' for t in chat['toggles'])
        eight_ball = next(t for t in chat['toggles'] if t['name'] == 'eight_ball')
        assert eight_ball['label'] == '!8ball'
        assert eight_ball['state'].effective_enabled is True
        loyalty = next(s for s in sections if s['key'] == 'loyalty')
        assert 'Loyalty points' in loyalty['groups']
        assert {(t['kind'], t['name']) for t in loyalty['toggles']} == {('feature', 'points'), ('global_group', 'points')}
    finally:
        clear_profiles()


def test_notebook_renders_existing_forms_once_and_honors_deep_link():
    try:
        context, groups, states = settings_context('connections')
        html = templates.env.get_template('channel/settings.html').render(**context)
        assert html.count('class="settings-menu-section"') == 9
        assert 'role="tablist"' not in html
        assert 'role="tabpanel"' not in html
        assert html.count('id="protected-users"') == 1
        assert html.count('id="youtube-integration"') == 1
        assert 'data-settings-page="connections" hidden' not in html
        assert 'data-settings-page="general" hidden' in html
        assert 'action="/channel/features/toggles"' in html
        assert 'action="/channel/customization"' in html
        assert 'action="/channel/custom-bot/connect"' in html
        assert 'name="csrf_token"' in html
        for name, entries in groups.items():
            if name in ('League of Legends', 'Overwatch'):
                continue
            for entry in entries:
                if entry.definition.key.startswith('automatic_shoutouts.'):
                    hidden = entry.definition.key.split('.')[-1] in {'native', 'chat_message', 'cooldown_minutes'}
                    assert html.count(f'data-setting-key="{entry.definition.key}"') == (0 if hidden else 1)
                    assert html.count(f'name="setting_name" value="{entry.definition.key}"') == (0 if hidden else 1)
                else:
                    assert html.count(f'name="setting_name" value="{entry.definition.key}"') == 1
    finally:
        clear_profiles()


def test_blocked_commands_share_prerequisite_links_at_category_top():
    try:
        context, _, _ = settings_context('chat')
        chat = next(section for section in context['settings_sections'] if section['key'] == 'chat')
        chat['blocked'] = True
        chat['blocked_by_profile'] = True
        chat['blocked_by_globals'] = True
        for toggle in chat['toggles']:
            toggle['state'] = SimpleNamespace(effective_enabled=False, blocked_by_profile=True, blocked_by_globals=True)
        html = templates.env.get_template('channel/settings.html').render(**context)
        chat_html = html.split('id="settings-chat"', 1)[1].split('id="settings-events"', 1)[0]
        assert chat_html.count('>Enable bot</a>') == 1
        assert chat_html.count('>Enable global commands</a>') == 1
        assert chat_html.index('>Enable bot</a>') < chat_html.index('class="settings-command-cluster"')
        assert 'Enable bot' not in templates.env.get_template('channel/settings_switch.html').module.status_switch(chat['toggles'][0])
        chat['blocked'] = False
        assert templates.env.get_template('channel/settings_switch.html').module.blocked_notice(chat).strip() == ''
    finally:
        clear_profiles()


@pytest.mark.parametrize('path', ['/channel/settings', '/channel/features', '/channel/customization'])
def test_settings_and_legacy_routes_require_authentication(path):
    from web.app import app
    with TestClient(app) as client:
        response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers['location'] == '/connect'


def test_header_controls_are_not_duplicated_in_standalone_rows():
    try:
        context, _, _ = settings_context()
        for section in context['settings_sections']:
            assigned = section['standalone_toggles'] + list(section['setting_toggles'].values()) + [t for group in section['group_toggles'].values() for t in group]
            assert Counter((t['kind'], t['name']) for t in assigned) == Counter((t['kind'], t['name']) for t in section['toggles'])
        timers = next(s for s in context['settings_sections'] if s['key'] == 'timers')
        assert timers['standalone_toggles'] == []
        assert timers['group_toggles'] == {}
        assert timers['toggles'] == []
        html = templates.env.get_template('channel/settings.html').render(**context)
        assert html.index('<div class="settings-pages"') < html.index('<nav class="settings-menu"')
        assert 'form="settings-toggle-feature-timers"' not in html
        assert 'data-timer-manager' in html
        assert '>Enable\n' not in html
    finally:
        clear_profiles()


def test_reorganized_sections_and_forms():
    try:
        context, _, _ = settings_context()
        assert [s['label'] for s in context['settings_sections']] == ['General', 'Chat', 'Stream Events', 'Shoutouts', 'Timers', 'Connections', 'Loyalty Points', 'Viewer Queue', 'Pets and Boss Hunt']
        html = templates.env.get_template('channel/settings.html').render(**context)
        general = html.split('id="settings-general"')[1].split('id="settings-chat"')[0]
        events = html.split('id="settings-events"')[1].split('id="settings-shoutouts"')[0]
        shoutouts = html.split('id="settings-shoutouts"')[1].split('id="settings-timers"')[0]
        assert 'automatic_shoutouts.raid' not in events
        assert 'automatic_shoutouts.raid' in shoutouts
        assert 'shoutout_messages.with_game' in shoutouts
        assert '>Shoutout messages</h4>' in shoutouts
        assert 'id="settings-group-incoming-raid-shoutouts"' in shoutouts
        assert 'id="settings-group-whitelist-shoutouts"' in shoutouts
        assert shoutouts.count('automatic-shoutout-section-heading settings-group-heading') == 2
        assert 'id="settings-group-automatic-shoutouts"' in shoutouts
        assert 'automatic-shoutout-heading settings-group-heading' in shoutouts
        assert '<h4>Interactive shoutouts</h4>' in shoutouts
        assert 'automatic-shoutout-subsection settings-group' not in shoutouts
        assert 'id="protected-users"' in general
        assert 'id="youtube-integration"' in general
        assert 'dashboard.follow_raid' not in general
        assert 'dashboard.follow_raid' in events
        assert 'id="settings-group-outgoing-raids"' in events
        assert '<h4>Outgoing raids</h4>' in events
        assert '<h4>Raid preferences</h4>' not in events
        raid_messages, raid_preferences = events.split('id="settings-group-follow-outgoing-raids"', 1)
        assert 'dashboard.follow_raid' not in raid_messages
        assert 'dashboard.follow_raid' in raid_preferences
        assert 'Follow outgoing raids' in raid_preferences
        for key, next_key in [('timers', 'connections'), ('loyalty', 'queue')]:
            page = html.split(f'id="settings-{key}"')[1].split(f'id="settings-{next_key}"')[0]
            assert '<details class="settings-group"' not in page
    finally:
        clear_profiles()


def test_games_only_contains_enabled_integrations():
    from bot.profiles import ProfileFeatureName
    try:
        _, groups, states = settings_context()
        profile_states = states[1]
        profile_states[ProfileFeatureName.LEAGUE] = SimpleNamespace(effective_enabled=True)
        profile_states[ProfileFeatureName.OVERWATCH] = SimpleNamespace(effective_enabled=False)
        groups.update({'League of Legends': [], 'Overwatch': []})
        sections = build_settings_sections(groups, *states)
        games = next(s for s in sections if s['key'] == 'games')
        assert 'League of Legends' in games['groups']
        assert 'Overwatch' not in games['groups']
        general = next(s for s in sections if s['key'] == 'general')
        assert any(t['name'] == 'league' for t in general['toggles'])
    finally:
        clear_profiles()


def test_related_response_switches_render_inside_their_message_cards():
    from dataclasses import replace
    try:
        context, _, _ = settings_context('events')
        events = next(section for section in context['settings_sections'] if section['key'] == 'events')
        assert events['setting_toggles']['community_messages.follow']['name'] == 'follow_responses'
        entries = events['groups']['Community messages']
        entries[0] = replace(entries[0], override_value='A custom follow response', effective_value='A custom follow response')
        html = templates.env.get_template('channel/settings.html').render(**context)
        card = html.split('data-setting-key="community_messages.follow"', 1)[1].split('</article>', 1)[0]
        assert 'form="settings-toggle-feature-follow_responses"' in card
        assert 'A custom follow response</textarea>' in card
        assert html.count('form="settings-toggle-feature-follow_responses"') == 1
        assert 'value="reset"' not in html
        assert 'Leave empty to send nothing.' not in html
        assert 'data-settings-finder' in html
        assert '<details class="settings-field-editor">' not in card
        assert '<div class="settings-field-body">' in card
        assert 'settings-finder-note' not in html
        for name in ('daily', 'first', 'second', 'vip', 'temporary_vip'):
            assert f'form="settings-toggle-feature-redeem_{name}"' in html
        assert 'settings-toggle-feature-redeems' not in html
    finally:
        clear_profiles()


def test_sidebar_navigation_and_group_descriptions_use_command_registry():
    from bot.command_registry import get_registered_definitions, CommandVisibility
    from bot.profiles import GlobalCommandGroup
    try:
        context, _, _ = settings_context()
        html = templates.env.get_template('channel/settings.html').render(**context)
        assert html.index('class="settings-tools"') < html.index('data-settings-finder hidden') < html.index('class="settings-menu"')
        assert '<summary>Settings menu</summary>' not in html
        assert 'aria-current="page"' in html
        assert 'Included commands (' in html
        assert 'href="?section=events#settings-group-shoutouts"' not in html
        assert 'href="?section=loyalty#setting-points-display_name"' not in html
        assert 'Customize social links' not in html
        assert 'Manage timers' not in html
        assert 'href="?section=connections#settings-control-global_group-socials"' not in html
        toggles = [toggle for section in context['settings_sections'] for toggle in section['toggles']]
        assert all(toggle['description'] for toggle in toggles)
        assert all(link[0] != toggle['section'] for toggle in toggles for link in toggle['related_settings'])
        socials = next(toggle for toggle in toggles if toggle['kind'] == 'global_group' and toggle['name'] == 'socials')
        assert socials['related_settings'] == []
        queue = next(toggle for toggle in toggles if toggle['kind'] == 'global_group' and toggle['name'] == 'viewer_queue')
        expected = [command.syntax for command in get_registered_definitions(ChannelProfile(channel_name='example')) if command.global_group is GlobalCommandGroup.VIEWER_QUEUE and command.visibility is CommandVisibility.PUBLIC]
        assert [command.syntax for command in queue['commands']] == expected
        assert '!join' in expected
    finally:
        clear_profiles()


def test_raid_messages_have_separate_groups_and_outgoing_fields_share_a_card():
    from dataclasses import replace

    try:
        context, _, _ = settings_context('events')
        events = next(section for section in context['settings_sections'] if section['key'] == 'events')
        outgoing_fields = events['groups']['Outgoing raid messages']
        assert [entry.definition.key for entry in outgoing_fields] == [
            'raid_messages.outgoing', 'raid_messages.outgoing_subscriber']
        outgoing_fields[1] = replace(outgoing_fields[1], effective_value='Custom subscriber raid message')
        assert 'Incoming raid messages' not in events['groups']
        assert events['group_toggles']['Outgoing raid messages'][0]['name'] == 'raid_responses'
        html = templates.env.get_template('channel/settings.html').render(**context)
        assert 'raid-message-fields toggle-card' in html
        assert 'id="settings-control-feature-incoming_raid_responses"' not in html
        assert 'name="setting_name" value="raid_messages.incoming"' not in html
        assert html.count('name="setting_name" value="automatic_shoutouts.raid_message"') == 1
        assert 'id="settings-control-feature-raid_responses"' in html
        outgoing = unescape(html.split('data-setting-key="raid_messages.outgoing"', 1)[1].split('</article>', 1)[0])
        subscriber = html.split('data-setting-key="raid_messages.outgoing_subscriber"', 1)[1].split('</article>', 1)[0]
        assert f'placeholder="{DEFAULT_OUTGOING_RAID_MESSAGE}" aria-label="Non-subscriber raid message"></textarea>' in outgoing
        assert '>Custom subscriber raid message</textarea>' in subscriber
    finally:
        clear_profiles()


@pytest.mark.parametrize("name, section_id", [("raid", "incoming-raid-shoutouts"), ("interactions", "whitelist-shoutouts")])
def test_disabled_shoutout_master_greys_its_whole_section(name, section_id):
    from dataclasses import replace
    try:
        context, _, _ = settings_context('shoutouts')
        section = next(item for item in context['settings_sections'] if item['key'] == 'shoutouts')
        settings = section['groups']['Automatic shoutouts']
        for index, setting in enumerate(settings):
            if setting.definition.key == f'automatic_shoutouts.{name}':
                settings[index] = replace(setting, effective_value=0)
        html = templates.env.get_template('channel/settings.html').render(**context)
        assert f'class="automatic-shoutout-section settings-group is-disabled" id="settings-group-{section_id}"' in html
    finally:
        clear_profiles()


def test_shoutout_list_reuses_user_rows_and_shared_picker_without_a_username_textarea():
    from dataclasses import replace
    try:
        context, _, _ = settings_context('shoutouts')
        section = next(item for item in context['settings_sections'] if item['key'] == 'shoutouts')
        entries = section['groups']['Automatic shoutouts']
        for index, entry in enumerate(entries):
            if entry.definition.key == 'automatic_shoutouts.users':
                entries[index] = replace(entry, effective_value='alice')
        context['shoutout_user_rows'] = {'automatic_shoutouts.users': [
            {'username': 'alice', 'display_name': 'Alice Display', 'user_id': '123', 'profile_image_url': 'https://example.com/alice.png'}]}
        html = templates.env.get_template('channel/settings.html').render(**context)
        assert 'data-user-login="alice"' in html
        assert 'Alice Display' in html and '(alice)' in html
        assert 'https://example.com/alice.png' in html
        assert html.count('data-user-search-local') == 2
        assert html.count('data-shoutout-list-value') == 2
        assert html.count('data-shoutout-autosave') == 1
        assert 'data-shoutout-user-query' not in html
        assert '<datalist' not in html
        assert html.count('<h4>Whitelisted users</h4>') == 1
        assert 'Require <a data-settings-link href="?section=shoutouts#whitelisted-users">whitelist</a>' in html
    finally:
        clear_profiles()


@pytest.mark.parametrize('raid, interactions', [(0, 0), (0, 1), (1, 0), (1, 1)])
def test_shoutout_whitelist_is_grey_only_when_both_masters_are_off(raid, interactions):
    from dataclasses import replace
    try:
        context, _, _ = settings_context('shoutouts')
        section = next(item for item in context['settings_sections'] if item['key'] == 'shoutouts')
        entries = section['groups']['Automatic shoutouts']
        values = {'automatic_shoutouts.raid': raid, 'automatic_shoutouts.interactions': interactions}
        for index, entry in enumerate(entries):
            if entry.definition.key in values:
                entries[index] = replace(entry, effective_value=values[entry.definition.key])
        html = templates.env.get_template('channel/settings.html').render(**context)
        disabled = ' is-disabled' if not raid and not interactions else ''
        assert f'class="automatic-shoutout-subsection{disabled}" id="settings-group-shoutout-whitelist"' in html
    finally:
        clear_profiles()


def test_ad_controls_are_in_stream_events_and_obs_exposes_one_url():
    try:
        context, _, _ = settings_context('events')
        context['widget_urls'] = {'dock': 'https://example.test/widgets/chat/private-token'}
        html = templates.env.get_template('channel/settings.html').render(**context)
        events = html.split('id="settings-events"')[1].split('id="settings-shoutouts"')[0]
        for key in ['ad_announcement_message', 'ad_warning_seconds', 'ad_message_type', 'ad_announcement_color']:
            assert f'name="setting_name" value="{key}"' in events
        assert 'value="announcement" selected' in events
        assert 'value="purple" selected' in events
        assert html.count('data-widget-url="dock"') == 1
        assert '?view=chat' not in html
        assert '?view=commands' not in html
        assert 'ad-announcement-settings.js' in html
    finally:
        clear_profiles()


def test_opening_messages_use_a_list_and_keep_existing_posts_in_order():
    try:
        context, _, _ = settings_context('events', 'Welcome!\nQ&A today')
        html = templates.env.get_template('channel/settings.html').render(**context)
        editor = html.split('data-opening-messages', 1)[1].split('</div>', 1)[0]
        assert 'data-entry-limit="1502"' in editor
        assert 'data-settings-list-value>Welcome!\nQ&A today</textarea>' in unescape(editor)
        assert 'three messages, one per line' not in html
    finally:
        clear_profiles()
