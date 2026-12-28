const test = require('node:test');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

test('YouTube disconnect treats the channel title as text and respects Cancel', {
    skip: !chromium || !fs.existsSync(executablePath || ''),
}, async () => {
    const title = `Rat's "Live" & <Friends>`;
    const html = execFileSync('python', ['-c', `
import sys
from jinja2 import Environment, FileSystemLoader
template = Environment(loader=FileSystemLoader("web/templates"), autoescape=True).get_template("shared/youtube_settings.html")
print(template.render(settings_notebook=True, youtube_chat=dict(connected=True, configured=True, channel_title=sys.argv[1])))
`, title], {encoding: 'utf8'});
    const browser = await chromium.launch({executablePath});
    try {
        const page = await browser.newPage();
        await page.setContent(html);
        for (const accept of [false, true]) {
            let prompt;
            page.once('dialog', async dialog => {
                prompt = dialog.message();
                await (accept ? dialog.accept() : dialog.dismiss());
            });
            const allowed = await page.locator('form').evaluate(form =>
                form.dispatchEvent(new Event('submit', {cancelable: true})));
            assert.equal(prompt, 'Disconnect ' + title + ' from combined chat?');
            assert.equal(allowed, accept);
        }
    } finally { await browser.close(); }
});
