const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();
test('directory stays usable on desktop, Fold and touch with affirmative consent', {
    skip: !chromium || !fs.existsSync(executablePath || ''),
}, async t => {
    const html = require('node:child_process').execFileSync(process.env.PYTHON || 'python', ['-c', `
import jinja2
template = jinja2.Environment(loader=jinja2.FileSystemLoader('web/templates'), autoescape=True).get_template('channel/community.html')
print(template.render(deployment_stamp=lambda: 'test', own_login='example', entries=[dict(login='a'*25,display='A'*25)]))
`], {encoding:'utf8'});
    const browser = await chromium.launch({executablePath});
    t.after(() => browser.close());
    for (const width of [1440,720,320]) {
        const page = await browser.newPage({viewport:{width,height:740},hasTouch:width<1000});
        await page.setContent(html);
        for (const file of ['analytics','community']) await page.addStyleTag({path:'web/static/css/'+file+'.css'});
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        const box = page.getByRole('checkbox');
        assert.equal(await box.evaluate(el => el.checkValidity()),false);
        if (width<1000) await box.tap();
        else { await box.focus(); await page.keyboard.press('Space'); }
        assert.equal(await box.isChecked(),true);
        await page.close();
    }
});
