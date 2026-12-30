const test = require('node:test');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

function profiles() {
    return JSON.parse(execFileSync(process.env.PYTHON || 'python', ['-c', `
import asyncio, json, runpy
from jinja2 import Environment, FileSystemLoader
runpy.run_path('tests/conftest.py')
stats = runpy.run_path('tests/test_public_chatter_profiles.py')['FakeChatterStats']()
env = Environment(loader=FileSystemLoader('web/templates'), autoescape=True)
env.globals.update(url_for=lambda name,path: '/'+name+path, deployment_stamp=lambda:'test')
profile = asyncio.run(stats.get_global_profile('alice'))
profile['channels'].append(dict(profile['channels'][0], login='second', display_name='Second'))
profile['identity']['profile_image_url'] = None
from datetime import date, timedelta
start = date(2026, 9, 14)
days = dict(start=start.isoformat(), today='2026-12-30',
            counts={(start + timedelta(days=i)).isoformat(): i*i % 53 + 1 for i in range(108) if i % 3})
pages = {'/me': env.get_template('public/chatter_profile.html').render(profile=profile, account_mode=True, viewer_activity=days)}
pages['/me?owner'] = env.get_template('public/chatter_profile.html').render(
    profile=profile, account_mode=True, streamer_dashboard_url='/channel')
pages['/me/analytics'] = env.get_template('channel/analytics.html').render(
    days=7, activity=dict(messages=0), observed=None)
for channel in ['testchannel', 'second']:
    data = asyncio.run(stats.get_channel_profile('alice','testchannel'))
    data['channel'].update(login=channel, display_name=channel.title())
    data['achievements'] = dict(cards=[], unlocked=0, available=0)
    data['currency_name'] = 'stars' if channel=='second' else 'cheese'
    pages['/chatters/alice/channels/'+channel] = env.get_template('public/chatter_channel_profile.html').render(
        profile=data, owner_mode=True, viewer_activity=dict(days, counts={"2026-12-30":7}), gamble_signed_in=True, gamble_available=True,
        gamble_chance=0.5, community_login=channel, csrf_token='fixture')
pages['/chatters/alice'] = env.get_template('public/chatter_profile.html').render(profile=profile,account_mode=False)
pages['/chatters/alice/channels/public'] = env.get_template('public/chatter_channel_profile.html').render(
    profile=data, owner_mode=False, gamble_signed_in=False, gamble_available=False, community_login='second')
print(json.dumps(pages))
`], {encoding:'utf8'}));
}

for (const width of [1440, 768, 720, 390, 320]) {
    test('Viewer overlay, inline stats and activity at ' + width, {
        skip: !chromium || !fs.existsSync(executablePath || ''),
    }, async t => {
        const pages = profiles();
        const browser = await chromium.launch({executablePath});
        t.after(() => browser.close());
        const page = await browser.newPage({viewport:{width,height:800}, locale:'en-US',
            timezoneId:width <= 720 ? 'Asia/Hong_Kong' : 'America/Los_Angeles', hasTouch:width<=900, reducedMotion:'reduce'});
        page.setDefaultTimeout(5000);
        const errors = [];
        page.on('pageerror', e => errors.push(e.message));
        await page.route('**/*', async route => {
            const request = route.request();
            const path = new URL(request.url()).pathname;
            if (request.method() !== 'GET') { errors.push(request.method()); return route.abort(); }
            if (path.startsWith('/static/')) return route.fulfill({path:'web'+path});
            if (!pages[path]) return route.abort();
            if (path.endsWith('/testchannel')) await new Promise(resolve => setTimeout(resolve, 400));
            return route.fulfill({contentType:'text/html',body:pages[path]});
        });
        await page.goto('https://viewer.test/me');
        const tile = page.locator('.days-grid button').last();
        assert.equal(await page.locator('.days-grid button').count(),108);
        assert.equal(await tile.getAttribute('aria-label'), 'Dec 30, 2026 · 2 messages');
        await tile.focus();
        await page.keyboard.press('ArrowLeft');
        assert.match(await page.innerText('.chat-days output'), /^Dec 23, 2026 · /);
        assert.equal(await page.locator('.days-grid button:focus').getAttribute('aria-label'), await page.innerText('.chat-days output'));
        if (width <= 900) await tile.tap();
        else await tile.hover();
        assert.equal(await tile.getAttribute('aria-label'), await page.innerText('.chat-days output'));
        await page.evaluate(() => window.scrollTo(0, 0));
        const header = page.locator('.site-header-actions');
        assert.equal(await header.locator('.viewer-controls a[href="/patch-notes"] + .viewer-auth #rail-toggle + a[href="/me"] + form').count(), 1);
        assert.equal(await header.locator('form[action="/chatters"] input[name="q"]').count(), 1);
        assert.equal(await header.locator('form[action="/me/logout"]').count(), 1);
        assert.equal(await header.locator('#rail-toggle').count(), 1);
        assert.equal(await page.locator('.viewer-layout .viewer-controls, .viewer-controls details').count(),0);
        const search = await header.locator('.chatter-search').boundingBox();
        const boundary = await page.locator('.site-header').boundingBox();
        assert.ok(search.y > boundary.y + boundary.height);
        assert.ok(search.y + search.height <= (await page.locator('.viewer-layout').boundingBox()).y);
        if (width >= 591) {
            const input = await header.locator('.chatter-search input').boundingBox();
            const submit = await header.locator('.chatter-search button').boundingBox();
            const signOut = await header.locator('form[action="/me/logout"] button').boundingBox();
            const divider = await header.locator('.viewer-auth').evaluate(el =>
                el.getBoundingClientRect().left + parseFloat(getComputedStyle(el, '::before').marginLeft));
            assert.ok(Math.abs(input.x - divider) < 1);
            assert.ok(Math.abs(submit.x + submit.width - signOut.x - signOut.width) < 1);
            const patch = await header.locator('a[href="/patch-notes"]').boundingBox();
            const toggleBox = await header.locator('#rail-toggle').boundingBox();
            assert.ok(Math.abs(patch.y - toggleBox.y) < 3);
        }
        for(const control of await page.locator('.viewer-controls input:visible,.viewer-controls button:visible').all()){
            const box=await control.boundingBox();
            assert.ok(box.height>=44 && box.x>=0 && box.x+box.width<=width);
        }
        assert.ok(await page.getByRole('searchbox',{name:'Find a chatter'}).isVisible());
        assert.ok(await page.getByRole('button',{name:'Sign out'}).isVisible());
        const totals = await page.innerText('.viewer-totals');
        const geometry = () => page.locator('main').boundingBox();
        const before = await geometry();
        const toggle = page.locator('#rail-toggle');
        await toggle.focus();
        await page.keyboard.press('Enter');
        assert.deepEqual(await geometry(), before);
        await page.keyboard.press('Escape');
        assert.ok(await toggle.evaluate(el => el === document.activeElement));
        const rail = page.locator('#viewer-rail');
        assert.equal(await rail.locator('#rail-close').count(), 0);
        if (width <= 900) {
            await toggle.tap();
            const logout = await page.getByRole('button',{name:'Sign out'}).boundingBox();
            await page.touchscreen.tap(logout.x + 10, logout.y + 10);
            assert.equal(await rail.isVisible(), false);
            assert.deepEqual(errors, []);
            await toggle.tap();
        } else {
            await page.emulateMedia({reducedMotion:'no-preference'});
            await page.mouse.move(width-4,300);
            await rail.waitFor();
            const timing = await rail.evaluate(el => [
                getComputedStyle(el).animationDuration,
                getComputedStyle(el.querySelector('.community-bar')).animationDelay,
            ]);
            assert.ok(parseFloat(timing[1]) >= parseFloat(timing[0]));
            await page.mouse.move(200,300);
            await page.mouse.move(width-110,300);
            await page.waitForTimeout(230);
            assert.ok(await rail.isVisible());
            await page.mouse.move(200,300);
            await rail.waitFor({state:'hidden'});
            assert.deepEqual(await geometry(), before);
            await page.mouse.move(width-4,300);
        }
        await page.locator('#viewer-rail .community-bar a').first().click();
        await page.selectOption('#viewer-community', {label:'Second'});
        await page.getByText('Current stars').waitFor();
        assert.match(await page.innerText('.days-summary'), /^7 messages/);
        await tile.click();
        assert.equal(await page.innerText('.chat-days output'), 'Dec 30, 2026 · 7 messages');
        await page.waitForTimeout(450);
        assert.equal(await page.innerText('.viewer-totals'), totals);
        assert.equal(await page.getByText('Current cheese').count(), 0);
        await page.click('[data-chatter-tab="achievements"]');
        await page.click('[data-achievement-filter="chat"]');
        assert.equal(await page.getAttribute('[data-achievement-filter="chat"]','aria-pressed'), 'true');
        await page.click('[data-chatter-tab="activity"]');
        await page.click('[data-bet-all]');
        assert.match(await page.innerText('.gamble-confirm'), /500 stars/);
        await page.click('[data-cancel-bet]');
        await page.selectOption('#viewer-community', '');
        await page.locator('.viewer-breakdown').waitFor();
        assert.equal(await page.locator('[data-bet-all]').count(), 0);
        pages['/chatters/alice/channels/second']=pages['/chatters/alice/channels/public'];
        await page.goto('https://viewer.test/chatters/alice/channels/second');
        const login=page.locator('.viewer-controls').getByRole('link',{name:'Sign in with Twitch'});
        await login.waitFor();
        assert.equal(await header.locator('#rail-toggle').count(), 1);
        assert.equal(await page.locator('.viewer-controls').count(), 1);
        const next=async()=>new URL(await login.evaluate(a=>a.href)).searchParams.get('next');
        assert.equal(await next(),'/chatters/alice/channels/second');
        await page.selectOption('#viewer-community','');
        assert.equal(await next(),'/chatters/alice');
        assert.equal(await page.locator('form[action="/me/logout"]').count(),0);
        assert.deepEqual(errors, []);
    });
}

for (const width of [1440, 320]) {
    test('Owner retains dashboard without unfinished analytics in Communities at ' + width, {
        skip: !chromium || !fs.existsSync(executablePath || ''),
    }, async t => {
        const pages = profiles();
        const browser = await chromium.launch({executablePath});
        t.after(() => browser.close());
        const page = await browser.newPage({viewport: {width, height: 740}, hasTouch: width < 600});
        page.setDefaultTimeout(5000);
        await page.route('**/*', route => {
            const {pathname, search} = new URL(route.request().url());
            if (pathname.startsWith('/static/')) return route.fulfill({path: 'web' + pathname});
            const body = pages[pathname + search];
            return body ? route.fulfill({contentType: 'text/html', body}) : route.abort();
        });
        await page.goto('https://viewer.test/me');
        assert.equal(await page.locator('a[href="/me/analytics"]').count(), 0);
        await page.goto('https://viewer.test/me?owner');
        assert.ok(await page.getByRole('searchbox', {name: 'Find a chatter'}).isVisible());
        assert.ok(await page.getByRole('button', {name: 'Sign out'}).isVisible());
        const open = page.getByRole('button', {name: 'Communities'});
        if (width < 600) await open.tap();
        else await open.press('Enter');
        const rail = page.locator('#viewer-rail');
        assert.ok(await rail.getByRole('link', {name: /Streamer Dashboard/}).isVisible());
        assert.equal(await page.locator('a[href*="/analytics"]').count(), 0);
        await page.goto('https://viewer.test/me/analytics');
        assert.ok(await page.getByText('No chat activity recorded', {exact:false}).isVisible());
        assert.equal(await page.locator('a[href^="/me/analytics/community"]').count(), 0);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    });
}
