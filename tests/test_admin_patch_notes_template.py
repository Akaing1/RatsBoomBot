from jinja2 import Environment, FileSystemLoader, select_autoescape

from web.shared.markdown import render_markdown


def render(notes, editing_note=None, discord_enabled=False):
    env = Environment(loader=FileSystemLoader('web/templates'), autoescape=select_autoescape())
    env.filters['markdown'] = render_markdown
    env.globals.update(url_for=lambda name, path: '/' + name + path,
                       deployment_stamp=lambda: 'test', app_version='17.0.1')
    return env.get_template('admin/patch_notes.html').render(
        active_page='patch_notes', administrator=None, discord_enabled=discord_enabled, csrf_token='test-token', notes=notes, editing_note=editing_note)


def note(**changes):
    return dict(slug='test-note', title='<Unsafe title>', synopsis='<Summary>',
                body='## Changes\n\n<script>bad()</script>\n\n- **New feature**',
                version=None, published_at=None) | changes


def test_draft_preview_is_sanitized_and_publish_form_keeps_csrf():
    html = render([note()])
    assert '&lt;Unsafe title&gt;' in html
    assert '&lt;Summary&gt;' in html
    assert '<script>' not in html
    assert '<h2>Changes</h2>' in html
    assert '<strong>New feature</strong>' in html
    assert 'action="/admin/patch-notes/test-note/publish"' in html
    publish_form = html.split('action="/admin/patch-notes/test-note/publish"', 1)[1].split('</form>', 1)[0]
    assert 'name="csrf_token" value="test-token"' in publish_form
    assert 'send its Discord announcement if configured?' in html


def test_published_note_links_to_public_page_without_publish_action():
    html = render([note(published_at='2026-10-30', version='17.0.0')])
    assert 'href="/patch-notes/test-note"' in html
    assert 'action="/admin/patch-notes/test-note/publish"' not in html
    assert 'Published 2026-10-30' in html


def test_empty_archive_still_allows_creating_a_draft():
    html = render([])
    assert 'No patch notes yet' in html
    assert 'action="/admin/patch-notes/save"' in html


def test_editor_prefills_content_without_breaking_textarea_and_keeps_slug():
    editing = note(body='</textarea><script>bad()</script>', published_at='2026-10-30')
    html = render([editing], editing_note=editing)
    assert 'action="/admin/patch-notes/test-note/edit"' in html
    assert '&lt;/textarea&gt;&lt;script&gt;' in html
    assert '<script>' not in html
    assert 'Save changes' in html
    assert 'Saving updates the public note immediately.' in html
    assert 'action="/admin/patch-notes/test-note/delete"' in html
    assert 'Existing Discord announcements remain.' in html


def test_discord_status_and_retry_are_scoped_to_unconfirmed_published_notes():
    published = note(published_at="2026-12-22")
    assert "DISCORD_PATCH_NOTES_WEBHOOK_URL" in render([published])
    assert "Send to Discord" not in render([published])
    assert "Send to Discord" not in render([note()], discord_enabled=True)
    html = render([published], discord_enabled=True)
    assert "No delivery record" in html
    assert 'action="/admin/patch-notes/test-note/announce"' in html
    html = render([published | {"discord_announced_at": "2026-12-22"}], discord_enabled=True)
    assert "Discord confirmed" in html and "Send to Discord" not in html
