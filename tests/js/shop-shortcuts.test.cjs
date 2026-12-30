const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

test('one shop navigation follows Activity reading order across the mobile breakpoint', {
    skip: !chromium || !fs.existsSync(executablePath || ''),
}, async () => {
    const browser = await chromium.launch({executablePath});
    try {
        const page = await browser.newPage({viewport: {width: 375, height: 800}, hasTouch: true});
        await page.setContent(`
            <button data-chatter-tab="activity">Activity</button>
            <section class="activity-panel" data-chatter-panel="activity" hidden>
                <section class="activity-gamble"><button>Bet</button></section>
                <div class="activity-shop">
                    <div role="status">Sold</div>
                    <nav class="shop-shortcuts"><a href="#craft">Craft upgrades</a><a href="#sell">Sell weapons</a></nav>
                    <section id="craft"></section><section id="sell"></section>
                </div>
            </section>`);
        await page.addScriptTag({path: 'web/static/js/chatter-tabs.js'});
        await page.getByText('Activity').tap();
        for (const width of [375, 1366, 600, 601]) {
            await page.setViewportSize({width, height: 800});
            const selector = width <= 600 ? '.shop-shortcuts + .activity-gamble' : '[role=status] + .shop-shortcuts + #craft';
            await page.waitForSelector(selector, {state: 'attached', timeout: 2000});
            assert.equal(await page.locator('.shop-shortcuts').count(), 1);
            await page.getByText('Sell weapons').tap();
            assert.equal(await page.evaluate(() => location.hash), '#sell');
            assert.equal(await page.locator('.activity-panel').isVisible(), true);
        }
    } finally { await browser.close(); }
});
