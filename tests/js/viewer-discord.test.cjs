const test = require('node:test');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch (_) {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

test('Private Discord link confirmation, balances and unlink across desktop and mobile',
    {skip: !chromium || !fs.existsSync(executablePath || '')}, async () => {
    const html = execFileSync(process.env.PYTHON || 'python', ['-c', `
from jinja2 import Environment, FileSystemLoader
template = Environment(loader=FileSystemLoader("web/templates"),autoescape=True).get_template("viewer/empty.html")
print(template.render(url_for=lambda name,path: "/"+name+path, deployment_stamp=lambda:"test", discord_link_enabled=True,discord_viewer_binding="bound",csrf_token="fixture",display_name="Rat"))
`], {encoding: 'utf8'});
    const browser = await chromium.launch({executablePath});
    try {
        for (const width of [1440, 375]) {
            const page = await browser.newPage({viewport:{width,height:850},hasTouch:width<600});
            page.setDefaultTimeout(4000);
            const user = {id:'123',username:'<img src=x>'};
            let stale = false;
            const state = {twitch_login:'rat',binding:"bound",configured:true, pending:{...user,confirmation:'confirm1'}, linked:null};
            const posts = [];
            await page.route('**/*', route => {
                const req = route.request();
                const url = new URL(req.url());
                if (url.origin !== 'http://viewer.test') return route.abort();
                if (url.pathname === '/me') return route.fulfill({body:html, contentType:'text/html'});
                if (url.pathname.startsWith('/static/')) return route.fulfill({path:'web'+url.pathname});
                if (req.headers()['x-viewer-binding'] !== 'bound') return route.fulfill({status:409});
                if (url.pathname === '/me/api/discord') return route.fulfill({json:state});
                if (url.pathname === '/me/api/discord/profile') return route.fulfill({json:{
                    discord_id:stale?'456':'123',display_name:'Rat',channels:[{login:'stream',points:42,currency:'Cheese'}]}});
                if (req.method() !== 'POST') return route.abort();
                posts.push(req.postDataJSON());
                if (url.pathname.endsWith('/confirm')) Object.assign(state,{pending:null,linked:{...user,generation:'g1'}});
                if (url.pathname.endsWith('/unlink')) state.linked=null;
                return route.fulfill({json:{ok:true}});
            });
            await page.goto('http://viewer.test/me?discord_result=confirm');
            const card = page.locator('[data-viewer-discord]');
            const click = name => card.getByRole('button',{name,exact:true})[width<600?'tap':'click']();
            await card.getByText(/to Twitch @rat.*Discord ID and username/).waitFor();
            await click('Confirm link');
            await card.getByText(/Unlink first to switch/).waitFor();
            await click('View balances');
            await card.getByText('stream · 42 Cheese').waitFor();
            assert.equal(await card.locator('img').count(),0);
            assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
            stale = true;
            await click('View balances');
            await card.getByText(/Could not verify/).waitFor();
            assert.equal(await card.locator('li').count(),0);
            page.once('dialog', dialog => dialog.dismiss());
            await click('Unlink');
            assert.equal(posts.length,1);
            page.once('dialog', dialog => dialog.accept());
            await click('Unlink');
            await card.getByText(/Discord unlinked/).waitFor();
            await card.getByText('Link Discord',{exact:true}).waitFor();
            assert.deepEqual(posts,[{confirmation:'confirm1',csrf_token:'fixture'},{id:'123',generation:'g1',csrf_token:'fixture'}]);
            assert.equal(await card.locator('li').count(),0);
            await page.close();
        }
    } finally {await browser.close();}
});
