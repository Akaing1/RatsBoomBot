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
pages = {'/me': env.get_template('public/chatter_profile.html').render(profile=profile, account_mode=True)}
for channel in ['testchannel', 'second']:
    data = asyncio.run(stats.get_channel_profile('alice','testchannel'))
    data['channel'].update(login=channel, display_name=channel.title())
    data['achievements'] = dict(cards=[], unlocked=0, available=0)
    data['currency_name'] = 'stars' if channel=='second' else 'cheese'
    pages['/chatters/alice/channels/'+channel] = env.get_template('public/chatter_channel_profile.html').render(
        profile=data, owner_mode=True, gamble_signed_in=True, gamble_available=True,
        gamble_chance=0.5, community_login=channel, csrf_token='fixture')
print(json.dumps(pages))
`], {encoding:'utf8'}));
}

for (const width of [1440, 320]) {
    test('Viewer overlay, inline stats and activity at ' + width, {
        skip: !chromium || !fs.existsSync(executablePath || ''),
    }, async t => {
        const pages = profiles();
        const browser = await chromium.launch({executablePath});
        t.after(() => browser.close());
        const page = await browser.newPage({viewport:{width,height:800}, hasTouch:width<600, reducedMotion:'reduce'});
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
        if (width < 600) {
            await toggle.tap();
            const tools = await page.locator('.viewer-controls summary').first().boundingBox();
            await page.touchscreen.tap(tools.x + 10, tools.y + 10);
            assert.equal(await rail.isVisible(), false);
            assert.equal(await page.locator('.viewer-controls details[open]').count(), 0);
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
        assert.deepEqual(errors, []);
    });
}
