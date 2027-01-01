const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

test('analytics uses local report boundaries across clock changes and empty ranges', {
    skip: !chromium || !fs.existsSync(executablePath || ''),
}, async t => {
    const browser = await chromium.launch({executablePath});
    t.after(() => browser.close());
    for (const [timezoneId, day, tick, expected] of [
        ['America/New_York','2024-03-10','9','Mar 9, 2024, 7:00 PM – Mar 10, 2024, 8:00 PM'],
        ['America/New_York','2024-11-03','2','Nov 2, 2024, 8:00 PM – Nov 3, 2024, 7:00 PM'],
        ['Asia/Hong_Kong','2024-12-28','28','Dec 28, 2024, 8:00 AM – Dec 29, 2024, 8:00 AM'],
    ]) {
        const page = await browser.newPage({timezoneId, locale:'en-US'});
        const errors = [];
        page.on('pageerror', e => errors.push(e.message));
        await page.clock.setFixedTime(new Date('2026-07-04T12:00:00Z'));
        const report = '<p class="report-window"></p><p class="report-range"></p>';
        await page.setContent(report + `<section class="chat-panel"><button data-metric="messages"></button>
            <output></output><div class="chat-bars"><button data-day="${day}" data-messages="1" data-chatters="1"><time></time></button></div></section>`);
        await page.addScriptTag({path:'web/static/js/analytics.js'});
        const read = async selector => (await page.locator(selector).textContent()).replace(/\s+/g, ' ');
        assert.doesNotMatch(await read('.report-range'), /\d+:\d+|UTC|GMT/);
        assert.equal(await read('time'), tick);
        assert.ok((await read('output')).includes(expected));
        const note = await read('.report-window');
        assert.doesNotMatch(note, /UTC|GMT/);
        for (const time of expected.match(/\d+:00 [AP]M/g)) assert.ok(note.includes(time));
        await page.setContent(report + '<time data-local datetime="2026-07-04T12:00:00Z"></time><time data-local datetime="2026-07-03T12:00:00Z"></time>');
        await page.addScriptTag({path:'web/static/js/analytics.js'});
        assert.match(await read('time:first-of-type'), /^Today$/);
        assert.match(await read('time:last-of-type'), /^Yesterday$/);
        assert.equal(await read('.report-range'), '');
        assert.deepEqual(errors, []);
        await page.close();
    }
});

test('private hub preserves the selected report and supports touch and keyboard inspection', {
    skip: !chromium || !fs.existsSync(executablePath || ''),
}, async t => {
    const html = require('node:child_process').execFileSync(process.env.PYTHON || 'python', ['-c', `
from jinja2 import Environment, FileSystemLoader
env = Environment(loader=FileSystemLoader('web/templates'), autoescape=True)
series = [dict(day=f'2025-11-0{i}', messages=i, chatters=1, streams=1, claims=1) for i in range(1, 8)]
print(env.get_template('channel/analytics.html').render(deployment_stamp=lambda:'fixture', days=7,
    activity=dict(series=series, messages=28, unique=1, returning=1),
    observed=dict(streams={'day':7}, claims={'day':7}, categories=[dict(category='Art', samples=2)],
                  latest='2025-11-02T09:30:00Z', year=2025, commands=9)))
`]);
    const browser = await chromium.launch({executablePath});
    t.after(() => browser.close());
    const page = await browser.newPage({viewport:{width:320,height:780},hasTouch:true,timezoneId:'Asia/Hong_Kong'});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/me/analytics') return route.fulfill({contentType:'text/html',body:html});
        if (path.startsWith('/static/')) return route.fulfill({path:'web'+path});
        return route.abort();
    });
    await page.goto('https://viewer.test/me/analytics?days=7');
    assert.equal(await page.locator('.chat-bars svg').count(), 6);
    await page.locator('[data-day]').first().tap();
    await page.locator('.chart-tip').waitFor();
    await page.keyboard.press('Escape');
    assert.ok(await page.locator('.chart-tip').isHidden());
    await page.locator('[data-day]').first().press('ArrowRight');
    assert.match(await page.locator('output').innerText(), /Messages 2/);
    await page.getByLabel("Inspect reporting day").selectOption("2025-11-05");
    assert.match(await page.locator("output").innerText(), /Messages 5/);
    await page.locator("summary").tap();
    assert.equal(await page.locator("tbody tr").count(),7);
    await page.locator('[data-view=chat]').tap();
    await page.waitForURL(/view=chat/);
    assert.equal(await page.locator('.chat-panel').getAttribute('data-series'),'chatters');
    assert.match(await page.locator('[data-days="30"]').getAttribute('href'), /view=chat/);
    await page.locator('[data-metric=claims]').tap();
    assert.equal(await page.locator('.chat-panel').getAttribute('data-series'),'claims');
    await page.locator('[data-view=streams]').tap();
    await page.waitForURL(/view=streams/);
    assert.equal(await page.locator('.chat-panel').getAttribute('data-series'),'streams');
    assert.match(await page.locator('output').innerText(), /Streams first seen 1$/);
    assert.doesNotMatch(await page.locator('body').innerText(), /UTC|GMT|Discover|Favorites/);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(errors, []);
});
