const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {execFileSync} = require('node:child_process');
let chromium;
try { ({chromium} = require('playwright')); } catch (_) {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

function activity() {
    return execFileSync(process.env.PYTHON || 'python', ['-c', `
from jinja2 import Environment, FileSystemLoader
template = Environment(loader=FileSystemLoader('web/templates'), autoescape=True).get_template('public/chatter_activity.html')
print(template.render(gamble_available=True, gamble_signed_in=True, gamble_chance=0.5, csrf_token='test',
    deployment_stamp=lambda: 'test', profile=dict(channel=dict(login='garden', display_name='Garden'),
    current_points=9007199254740993, currency_name='Crumbs')))
`], {encoding: 'utf8'});
}

for (const width of [1280, 360]) {
    test(`Activity bets at ${width}px confirm the exact balance and submit once`, {
        skip: !chromium || !fs.existsSync(executablePath || ''),
    }, async t => {
        const browser = await chromium.launch({executablePath});
        t.after(() => browser.close());
        const page = await browser.newPage({viewport: {width, height: 800}, isMobile: width < 600, hasTouch: width < 600});
        const html = `<meta name="viewport" content="width=device-width,initial-scale=1">
            <link rel="stylesheet" href="/static/css/style.css">
            <link rel="stylesheet" href="/static/css/mod-access.css">
            <button data-chatter-tab="activity">Activity</button>${activity()}
            <script defer src="/static/js/chatter-tabs.js"></script>`;
        const wagers = [];
        await page.route('**/*', route => {
            const request = route.request();
            const path = new URL(request.url()).pathname;
            if (path === '/me/channels/garden/gamble' && request.method() === 'POST') {
                wagers.push(Object.fromEntries(new URLSearchParams(request.postData())));
                return route.fulfill({status: 204});
            }
            if (path === '/') return route.fulfill({contentType: 'text/html', body: html});
            if (path.startsWith('/static/')) return route.fulfill({path: 'web' + path});
            return route.abort();
        });
        await page.goto('https://viewer.test/?tab=activity');
        const button = name => page.getByRole('button', {name, exact: true});
        const press = name => width < 600 ? button(name).tap() : button(name).click();
        const dialog = page.getByRole('dialog');
        await press('Bet all');
        assert.match(await dialog.innerText(), /9,007,199,254,740,993 Crumbs.*entire balance/s);
        assert.ok(await button('Cancel').evaluate(el => el === document.activeElement));
        assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth));
        for (const label of ['Cancel', 'Confirm bet']) assert.ok((await button(label).boundingBox()).height >= 44);
        await press('Cancel');
        assert.ok(await dialog.isHidden());
        await press('Bet all');
        await page.keyboard.press('Escape');
        await dialog.waitFor({state: 'hidden'});
        assert.deepEqual(wagers, []);

        async function submit(name) {
            const sent = page.waitForResponse(response => response.request().method() === 'POST');
            await press(name);
            await sent;
            assert.ok(await button(name).isDisabled());
            assert.equal(await button(name).evaluate(el => {
                const duplicate = new Event('submit', {bubbles: true, cancelable: true});
                return el.form.dispatchEvent(duplicate);
            }), false);
        }
        await press('Bet all');
        await submit('Confirm bet');
        assert.deepEqual(wagers, [{csrf_token: 'test', amount: 'all', confirmed_amount: '9007199254740993'}]);
        await page.reload();
        await page.locator('#gamble-amount').fill('25');
        await submit('Place bet');
        assert.equal(wagers.length, 2);
        assert.deepEqual(wagers[1], {csrf_token: 'test', amount: '25'});
    });
}
