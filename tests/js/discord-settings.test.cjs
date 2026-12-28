const test = require('node:test');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch (_) {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

test('Discord channel settings preserve drafts, preview safely and retry disconnect on desktop and mobile',
    {skip: !chromium || !fs.existsSync(executablePath || '')}, async () => {
    const html = execFileSync(process.env.PYTHON || 'python', ['-c', `
from tests.test_settings_book import settings_context, templates, build_settings_sections
context, groups, states = settings_context()
context.update(settings_sections=build_settings_sections(groups, *states, include_discord=True), channel_root='/channel')
print(templates.env.get_template('channel/settings.html').render(**context))
`], {encoding: 'utf8', env: {...process.env, SESSION_SECRET: 'discord-ui-test'}});
    const browser = await chromium.launch({executablePath, headless: true});
    try {
        for (const width of [1440, 375]) {
            const page = await browser.newPage({viewport: {width, height: 850}, reducedMotion: 'reduce'});
            page.setDefaultTimeout(4000);
            const calls = [];
            const mappings = [];
            const server = {guild_id: '123456789012345678', channel_id: '123456789012345679',
                destination_id: 7, available: true, enabled: false, revision: 0};
            let configured = true;
            const errors = [];
            page.on('pageerror', error => errors.push(error.message));
            const events = Object.fromEntries(['stream', 'upload', 'clip', 'youtube_live', 'viewer_clip'].map(key => [key, {enabled: false, template: key + ' {title}'}]));
            const item = {id: 7, revision: 0, guild_id: '123456789012345678', channel_id: '123456789012345679', events};
            await page.route('**/*', route => {
                const request = route.request();
                const url = new URL(request.url());
                if (url.origin !== 'http://settings.test') return route.abort();
                if (url.pathname === '/channel/settings') return route.fulfill({contentType: 'text/html', body: html.replace(/<script src=[\s\S]*?<\/script>/g, '').replace(/<link[^>]*>/g, '')});
                if (!url.pathname.startsWith('/channel/api/discord')) return route.abort();
                const path = url.pathname.slice('/channel/api/discord'.length);
                const body = request.postDataJSON();
                if (path === '-commands') {
                    if (body) {
                        mappings.push(body);
                        if (body.revision !== server.revision) return route.fulfill({status: 409, json: {}});
                        server.enabled = body.enabled;
                        server.revision++;
                    }
                    return route.fulfill({json: {broadcaster_id: '10', servers: [server]}});
                }
                calls.push({path, body});
                if (!path) return route.fulfill({json: {configured, destinations: [item]}});
                if (path === '/preview') return route.fulfill({json: {content: '<img src=x> ' + 'a'.repeat(240)}});
                if (path === '/connect') return route.fulfill({json: {url: 'https://untrusted.test/oauth2/authorize'}});
                if (calls.filter(call => call.path === path).length === 1) {
                    return route.fulfill({status: 502, json: {detail: 'Temporary error'}});
                }
                if (path === '/7/save' && body.revision !== item.revision) {
                    return route.fulfill({status: 409, json: {detail: 'Settings changed elsewhere.'}});
                }
                if (path === '/7/save') item.revision++;
                return route.fulfill({json: {ok: true, revision: item.revision}});
            });
            async function openSettings(query = '') {
                await page.goto('http://settings.test/channel/settings' + query);
                for (const file of ['style', 'channel-settings']) await page.addStyleTag({path: 'web/static/css/' + file + '.css'});
                for (const file of ['channel-sidebar', 'channel-settings', 'settings-save', 'settings-finder', 'discord-settings']) {
                    await page.addScriptTag({path: 'web/static/js/' + file + '.js'});
                }
            }
            await openSettings();
            assert.deepEqual(calls, []);
            if (width < 900) await page.locator('[data-settings-menu-toggle]').click();
            await page.locator('[data-settings-tab=discord]').click();
            const root = page.locator('[data-discord-settings]');
            const stream = root.locator('[data-event=stream]');
            const input = stream.locator('textarea');
            await input.waitFor();
            assert.equal(await root.getByRole('switch').count(), 5);
            const enable = root.getByRole('button', {name: /Enable private commands/});
            const disable = root.getByRole('button', {name: /Disable private commands/});
            page.once('dialog', dialog => dialog.dismiss());
            await enable.click();
            assert.deepEqual(mappings, []);
            page.once('dialog', dialog => dialog.accept());
            await enable.click();
            await disable.waitFor();
            assert.deepEqual(mappings, [{destination_id: 7, broadcaster_id: '10', revision: 0, enabled: true, csrf_token: 'csrf-test'}]);
            server.revision++;
            await disable.click();
            await root.getByText('Reload servers', {exact:true}).click();
            await disable.click();
            await enable.waitFor();
            assert.equal(server.enabled, false);
            assert.equal(mappings.length, 3);
            await root.getByText('YouTube Community posts are unavailable', {exact: false}).waitFor();
            for (const event of ['youtube_live', 'viewer_clip']) {
                const card = root.locator('[data-event=' + event + ']');
                await card.getByRole('switch').click();
                await card.locator('[data-preview]').click();
                await card.locator('output').getByText('<img src=x>', {exact: false}).waitFor();
                assert.equal(calls.at(-1).body.event, event);
            }
            assert.equal(await root.locator('[aria-checked=true]').count(), 2);
            await root.locator('[data-cancel]').click();
            assert.equal(await root.locator('[aria-checked=true]').count(), 0);
            await input.fill('Draft');
            await root.locator('[data-connect]').click();
            await root.getByText('Save or cancel your Discord changes', {exact: false}).waitFor();
            assert.deepEqual(calls.map(call => call.path), ['', '/preview', '/preview']);
            await root.locator('[data-cancel]').click();
            assert.equal(await input.inputValue(), 'stream {title}');
            await input.fill('Live {streamer}');
            await stream.getByRole('switch').press('Space');
            await stream.locator('[data-preview]').click();
            await stream.getByText('<img src=x>', {exact: false}).waitFor();
            assert.equal(await stream.locator('img').count(), 0);
            assert.equal(await root.evaluate(node => node.scrollWidth > node.clientWidth + 1), false);
            await root.locator('[data-save]').click();
            await root.getByText('Temporary error').waitFor();
            assert.equal(await input.inputValue(), 'Live {streamer}');
            await root.locator('[data-save]').click();
            await root.getByText('Announcements saved.').waitFor();
            assert.deepEqual(calls.at(-1), {path: '/7/save', body: {revision: 0, events: {...events, stream: {enabled: true, template: 'Live {streamer}'}}, csrf_token: 'csrf-test'}});
            await root.locator('[data-connect]').click();
            await root.getByText('Invalid Discord authorization link.').waitFor();
            item.revision++;
            await input.fill('Stale draft');
            await root.locator('[data-save]').click();
            await root.getByText('Settings changed elsewhere.').waitFor();
            assert.equal(calls.at(-1).body.revision, 1);
            assert.equal(await input.inputValue(), 'Stale draft');
            assert.equal(await root.locator('[data-editor]').evaluate(el => el.inert), true);
            await root.locator('[data-refresh]').click();
            await root.getByText('Latest channel settings loaded.').waitFor();
            assert.equal(await root.locator('[data-editor]').evaluate(el => el.inert), false);
            assert.equal(await input.inputValue(), 'stream {title}');
            assert.equal(await stream.getByRole('switch').getAttribute('aria-checked'), 'false');
            // Removing OAuth client settings cannot strand a sending webhook.
            configured = false;
            item.events.stream.enabled = true;
            await page.reload();
            await openSettings('?section=discord');
            await root.getByText('New Discord connections are unavailable.').waitFor();
            assert.equal(await root.locator('[data-connect]').isDisabled(), true);
            await stream.getByRole('switch').click();
            await root.locator('[data-save]').click();
            await root.getByText('Announcements saved.').waitFor();
            assert.equal(calls.at(-1).body.events.stream.enabled, false);
            page.once('dialog', dialog => dialog.dismiss());
            await root.locator('[data-disconnect]').click();
            assert.equal(calls.at(-1).path, '/7/save');
            page.on('dialog', dialog => dialog.accept());
            await root.locator('[data-disconnect]').click();
            await root.getByText('Retry disconnect', {exact: true}).waitFor();
            assert.equal(await input.isVisible(), false);
            await root.locator('[data-disconnect]').click();
            await root.getByText('Channel disconnected.').waitFor();
            assert.equal(await root.locator('[data-editor]').count(), 0);
            assert.deepEqual(errors, []);
            await page.close();
        }
    } finally { await browser.close(); }
});
