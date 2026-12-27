const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch (_) {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

test('dismissed category searches and blank titles restore the latest saved values', {skip: !chromium || !fs.existsSync(executablePath || '')}, async () => {
    const browser = await chromium.launch({executablePath, headless: true});
    try {
        const page = await browser.newPage({reducedMotion: 'reduce'});
        const saves = [];
        let finishSearch;
        const pendingSearch = new Promise(resolve => { finishSearch = resolve; });
        await page.route('http://metadata.test/**', async route => {
            const request = route.request();
            if (request.method() === 'POST') {
                const game = request.postData().includes('name="field"\r\n\r\ngame');
                saves.push(game ? 'game' : 'title');
                return route.fulfill({json: {value: game ? 'New category' : 'New title', box_art_url: 'http://metadata.test/new.svg', announcement_sent: true}});
            }
            if (request.url().includes('/games')) {
                const query = new URL(request.url()).searchParams.get('query');
                if (query === 'search text') await pendingSearch;
                const more_games = Array.from({length: 8}, (_, index) => ({name: `${query || 'Extra'} category ${index + 1}`}));
                const option = {name: 'New category', box_art_url: 'http://metadata.test/new.svg'};
                const games = query ? [option] : [{name: 'Most recently streamed'}, {name: 'Previously streamed'}, option];
                return route.fulfill({json: {games, more_games}});
            }
            if (request.url().endsWith('.svg')) return route.fulfill({contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="30"/>'});
            return route.fulfill({body: '<html></html>', contentType: 'text/html'});
        });
        await page.goto('http://metadata.test/');
        // Match the dashboard's out-of-flow preview so pointerenter cannot move the option under the cursor.
        await page.setContent(`<style>
            [data-game-selection-preview] { position: relative; width: 20px; height: 30px; }
            [data-game-selection-preview] img { position: absolute; inset: 0; width: 100%; height: 100%; }
            .twitch-game-option, .twitch-game-more { display: block; width: 100%; min-height: 24px; }</style>
            <section data-channel-metadata data-update-url="/update" data-games-url="/games" data-csrf-token="test">
            <div contenteditable="true" data-channel-field="title">Original title</div>
            <div><img data-current-category-art src="http://metadata.test/original.svg"></div>
            <div contenteditable="true" data-channel-field="game">Original category</div>
            <div data-game-suggestions hidden><div data-game-selection-preview></div><div data-game-options style="height:60px;overflow:auto"></div></div>
            <p data-channel-metadata-status></p></section><button id="outside" style="position:fixed;top:0;right:0">Outside</button>`);
        await page.addScriptTag({path: 'web/static/js/dashboard-channel-metadata.js'});
        const game = page.locator('[data-channel-field="game"]');
        const title = page.locator('[data-channel-field="title"]');
        const outside = page.locator('#outside');
        const picker = page.locator('[data-game-suggestions]');
        await game.focus();
        await page.locator('.twitch-game-option').first().waitFor();
        assert.deepEqual(await page.locator('.twitch-game-option').allTextContents(),
            ['Most recently streamed', 'Previously streamed', 'New category']);
        await picker.getByRole('button', {name: 'More results (8)'}).click();
        const results = picker.locator('[data-game-options]');
        assert.ok(await results.evaluate(element => { element.scrollTop = 100; return element.scrollTop; }), 'Expanded results can scroll');
        const searchRequested = page.waitForRequest(request => new URL(request.url()).searchParams.get('query') === 'search text');
        await game.fill('search text');
        await searchRequested;
        assert.equal(await picker.isVisible(), true);
        assert.ok(await results.evaluate(element => element.scrollTop), 'Pending searches preserve scroll position');
        finishSearch();
        await picker.getByText('search text category 8', {exact: true}).waitFor();
        assert.equal(await results.evaluate(element => element.scrollTop), 0);
        assert.equal(await picker.getByRole('button', {name: 'Fewer results (8)'}).getAttribute('aria-expanded'), 'true');
        assert.equal(await page.locator('.twitch-game-option').first().textContent(), 'New category');
        await game.fill('');
        assert.deepEqual(await picker.locator('.twitch-game-option').allTextContents(),
            ['Most recently streamed', 'Previously streamed', 'New category']);
        assert.equal(await picker.getByRole('button', {name: 'More results (8)'}).getAttribute('aria-expanded'), 'false');
        assert.equal(await results.evaluate(element => element.scrollTop), 0);
        await outside.click();
        assert.equal(await game.textContent(), 'Original category');
        assert.equal(await picker.isVisible(), false);
        assert.match(await page.locator('[data-current-category-art]').getAttribute('src'), /original\.svg$/);
        assert.equal(saves.length, 0);
        await game.focus();
        // The dismissed picker's stale options remain in the DOM until the new search renders.
        await picker.waitFor({state: 'visible'});
        await picker.getByRole('option', {name: 'New category', exact: true}).click();
        await page.locator('[data-channel-metadata-status].success').waitFor();
        await page.waitForFunction(() => document.querySelector('[data-channel-field="game"]').textContent === 'New category');
        await game.fill('discard this');
        await page.evaluate(() => document.dispatchEvent(new Event('dashboard-carousel-card-changed')));
        assert.equal(await game.textContent(), 'New category');
        await title.fill('   ');
        await outside.click();
        assert.equal(await title.textContent(), 'Original title');
        assert.equal(await title.getAttribute('data-has-draft'), null);
        await title.fill('New title');
        await title.press('Enter');
        await page.waitForFunction(() => !document.querySelector('[data-channel-field="title"]').dataset.hasDraft);
        await title.fill('');
        await outside.click();
        assert.equal(await title.textContent(), 'New title');
        assert.deepEqual(saves, ['game', 'title']);
        await title.fill('Keep this draft');
        await outside.click();
        assert.equal(await title.textContent(), 'Keep this draft', 'Nonempty title drafts are retained');
    } finally { await browser.close(); }
});
