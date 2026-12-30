const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
let chromium;
try { ({chromium} = require('playwright')); } catch {}
const executablePath = process.env.CHAT_TEST_BROWSER_PATH || chromium?.executablePath();

test('command editor builds branches, preserves drafts, tests without saving and recovers failed saves', {skip:!chromium || !fs.existsSync(executablePath || '')}, async()=>{
    const browser = await chromium.launch({executablePath, headless:true, args:['--no-sandbox']});
    try {
        const page = await browser.newPage({viewport:{width:1280,height:1000}});
        const errors=[];page.on('pageerror',e=>errors.push(e.message));
        const calls=[],payloads=[];let failSave=true;
        await page.route('http://editor.test/**',async route=>{
            if(route.request().url().endsWith('/commands/counters'))return route.fulfill({json:{counters:{wins:9}}});
            if(!route.request().url().endsWith('/commands'))return route.fulfill({body:'<html></html>',contentType:'text/html'});
            const data=new URLSearchParams(route.request().postData()||'');calls.push(data.get('action')||'list');if(data.get('action')==='save')payloads.push(Object.fromEntries(data));
            if(route.request().method()==='GET')return route.fulfill({json:{items:[]}});
            if(data.get('action')==='test')return route.fulfill({json:{messages:['Welcome Guest!'],trace:['has_argument: True','Send message']}});
            if(failSave){failSave=false;return route.fulfill({status:409,json:{detail:'Reload before saving.'}});}
            return route.fulfill({json:{revision:1}});
        });
        await page.goto('http://editor.test/channel/for-you');
        await page.setContent(`<body><main style="max-width:1100px;margin:40px auto;padding:20px"><h2>For You</h2><div data-workspace-page data-csrf="secret"><button data-workspace-tab="commands">Custom Commands</button>${fs.readFileSync('web/templates/channel/command_editor.html','utf8')}</div></main></body>`);
        for(const path of ['web/static/css/style.css','web/static/css/command-editor.css'])await page.addStyleTag({path});
        await page.addScriptTag({path:'web/static/js/command-canvas-model.js'});
        await page.addScriptTag({path:'web/static/js/command-editor.js'});
        await page.getByRole('button',{name:'Custom Commands',exact:true}).click();
        await page.getByRole('button',{name:'+ Add command',exact:true}).click();
        await page.getByLabel('Command name (without !)').fill('welcome');
        await page.getByLabel('Message',{exact:true}).fill('Hello {user}');
        await page.getByRole('button',{name:'Manage Counters',exact:true}).click();
        await page.getByText('Saved values refreshed.',{exact:true}).waitFor();
        assert.equal(await page.locator('.cc-counter-value').textContent(),'9');
        await page.getByRole('button',{name:'Close counter manager'}).click();
        assert.equal(await page.getByLabel('Command name (without !)').inputValue(),'welcome');
        assert.equal(await page.getByLabel('Message',{exact:true}).inputValue(),'Hello {user}');

        assert.equal(await page.getByRole('button',{name:'+ Repeat',exact:true}).count(),0);
        await page.getByRole('button',{name:'+ Counter',exact:true}).click();
        await page.getByLabel('Counter name',{exact:true}).fill('wins');
        await page.getByRole('combobox',{name:'Operation',exact:true}).selectOption('set');
        await page.getByLabel('Value',{exact:true}).fill('4');
        const counterNode=page.getByRole('button',{name:'Counter 2',exact:true});
        await counterNode.click({button:'right'});
        await page.getByRole('menuitem',{name:'Delete',exact:true}).click();
        await page.getByRole('button',{name:'+ Random Number',exact:true}).click();
        await page.getByLabel('Result name',{exact:true}).fill('dice');
        await page.getByLabel('Minimum',{exact:true}).fill('1');
        await page.getByLabel('Maximum',{exact:true}).fill('6');
        await page.getByRole('button',{name:'Send message 1',exact:true}).click();
        assert.equal(await page.getByLabel('Insert a value').locator('option[value="random.dice"]').count(),0);
        await page.getByRole('button',{name:'Random Number 2',exact:true}).click({button:'right'});
        await page.getByRole('menuitem',{name:'Delete',exact:true}).click();
        const firstNode=page.getByRole('button',{name:'Send message 1',exact:true});
        await firstNode.click({button:'right'});
        await page.getByRole('menuitem',{name:'Copy',exact:true}).click();
        await firstNode.focus();await page.keyboard.press('Shift+F10');
        await page.getByRole('menuitem',{name:'Duplicate',exact:true}).click();
        assert.equal(await page.locator('.cc-node').count(),2);
        await page.getByRole('button',{name:'Send message 2',exact:true}).click({button:'right'});
        await page.getByRole('menuitem',{name:'Delete',exact:true}).click();
        assert.equal(await page.locator('.cc-node').count(),1);
        await firstNode.click({button:'right'});await page.keyboard.press('Escape');
        assert.equal(await page.getByRole('menu').count(),0);
        assert.equal(await page.getByLabel('Channel cooldown (seconds)').inputValue(),'0');
        await page.getByRole('button',{name:'+ If / else',exact:true}).click();
        await page.getByRole('button',{name:'True +',exact:true}).click();
        await page.getByRole('button',{name:'+ Send message',exact:true}).click();
        await page.getByLabel('Message',{exact:true}).fill('Welcome {arg1}!');
        assert.equal(await page.locator('.cc-node').count(),3);
        assert.equal(await page.getByLabel('Message',{exact:true}).count(),1);
        await page.getByLabel('Test arguments').fill('Guest');
        await page.getByRole('button',{name:'Run test',exact:true}).click();
        await page.getByText('Welcome Guest!',{exact:true}).waitFor();
        assert.deepEqual(calls,['list','test']);
        await page.getByRole('button',{name:'Full screen',exact:true}).click();
        assert.equal(await page.locator('.cc-expanded').count(),1);
        assert.equal(await page.getByText('Command sandbox',{exact:true}).count(),1);
        const columns=await page.locator('.cc-studio').evaluate(n=>getComputedStyle(n).gridTemplateColumns.split(' ').length);
        assert.equal(columns,3);
        assert.equal(await page.getByLabel('Test arguments').inputValue(),'Guest');
        await page.keyboard.press('Escape');assert.equal(await page.locator('.cc-expanded').count(),0);
        await page.getByRole('button',{name:'Save',exact:true}).click();
        await page.getByText('Reload before saving.',{exact:true}).first().waitFor();
        assert.equal(await page.getByLabel('Command name (without !)').inputValue(),'welcome');
        page.once('dialog',dialog=>dialog.dismiss());
        await page.getByRole('button',{name:'Cancel',exact:true}).click();
        assert.equal(await page.locator('.cc-editor').count(),1);
        if(process.env.COMMAND_EDITOR_SCREENSHOT)await page.screenshot({path:process.env.COMMAND_EDITOR_SCREENSHOT,fullPage:true});
        await page.getByRole('button',{name:'Save',exact:true}).click();
        await page.getByText('Command saved.',{exact:true}).waitFor();
        assert.equal(await page.locator('.cc-editor').count(),0);
        assert.equal(await page.getByRole('switch').getAttribute('aria-checked'),'false');
        await page.getByRole('button',{name:'Edit',exact:true}).click();
        assert.equal(await page.getByLabel('Command name (without !)').isDisabled(),false);
        await page.getByLabel('Command name (without !)').fill('renamed');
        await page.getByRole('switch').click();
        assert.equal(await page.getByRole('switch').getAttribute('aria-checked'),'true');
        // Layout changes are saved independently from sequence order.
        const node=page.getByRole('button',{name:'Send message 1',exact:true});
        await node.scrollIntoViewIfNeeded();
        const before=await node.evaluate(n=>({x:parseFloat(n.style.left),y:parseFloat(n.style.top)}));
        const box=await node.boundingBox();
        await page.mouse.move(box.x+30,box.y+25);await page.mouse.down();
        await page.mouse.move(box.x+130,box.y+45,{steps:10});await page.mouse.up();
        await page.getByRole('button',{name:'Save',exact:true}).click();
        await page.getByText('Command saved.',{exact:true}).waitFor();
        const saved=payloads.at(-1),definition=JSON.parse(saved.definition);
        assert.equal(saved.original_name,'welcome');assert.equal(definition.name,'renamed');
        assert.equal(definition.cooldown,0);assert.equal(definition.enabled,true);
        assert.equal(definition.blocks[0].message,'Hello {user}');
        assert.ok(definition.blocks[0].position.x>before.x);
        assert.ok(definition.blocks[0].position.y>before.y);
        assert.equal(definition.blocks[1].then[0].message,'Welcome {arg1}!');
        assert.deepEqual(errors,[]);
    } finally {await browser.close();}
});

test('counter saves distinguish blank from zero and preserve other drafts on success and failure',
    {skip: !chromium || !fs.existsSync(executablePath || '')}, async () => {
    const browser = await chromium.launch({executablePath, headless: true});
    try {
        const page = await browser.newPage();
        const posts = [];
        await page.route('http://editor.test/**', route => {
            const request = route.request();
            if (!request.url().includes('/api/')) return route.fulfill({contentType: 'text/html', body: '<html></html>'});
            if (request.method() === 'GET') return route.fulfill({json: {items: [], counters: {goals: 20, wins: 9}}});
            const {name, value} = Object.fromEntries(new URLSearchParams(request.postData()));
            posts.push([name, value]);
            if (posts.length === 1) return route.fulfill({status: 409, json: {detail: 'Save failed.'}});
            return route.fulfill({json: {name, value: Number(value)}});
        });
        await page.goto('http://editor.test/channel/for-you');
        await page.setContent(`<div data-workspace-page data-csrf="test">
            <button data-workspace-tab="commands">Custom Commands</button>
            ${fs.readFileSync('web/templates/channel/command_editor.html', 'utf8')}</div>`);
        for (const path of ['web/static/js/command-canvas-model.js', 'web/static/js/command-editor.js']) {
            await page.addScriptTag({path});
        }
        await page.locator('[data-workspace-tab]').click();
        await page.getByRole('button', {name: 'Manage Counters'}).click();
        await page.getByText('Saved values refreshed.').waitFor();
        const goals = page.getByLabel('Value for goals');
        const wins = page.getByLabel('Value for wins');
        const saveWins = page.locator('.cc-counter-card').filter({has: wins}).getByText('Save', {exact: true});
        await goals.fill('31');
        await wins.fill('');
        await saveWins.click();
        await page.getByText('Enter a whole number', {exact: false}).waitFor();
        assert.deepEqual(posts, []);
        assert.equal(await goals.inputValue(), '31');
        await wins.fill('0');
        await saveWins.click();
        await page.getByText('Save failed.').waitFor();
        assert.equal(await goals.inputValue(), '31');
        assert.equal(await wins.inputValue(), '0');
        await saveWins.click();
        await page.getByText('Saved wins.').waitFor();
        assert.deepEqual(posts, [['wins', '0'], ['wins', '0']]);
        assert.equal(await goals.inputValue(), '31');
        assert.equal(await wins.inputValue(), '0');
    } finally { await browser.close(); }
});

test('an older refresh cannot undo a save and blank Set blocks require an explicit number',
    {skip: !chromium || !fs.existsSync(executablePath || '')}, async () => {
    const browser = await chromium.launch({executablePath, headless: true});
    try {
        const page = await browser.newPage();
        page.setDefaultTimeout(10000);
        const definitions = [];
        let delay = false, release;
        const pending = new Promise(done => { release = done; });
        await page.route('http://editor.test/**', async route => {
            const request = route.request();
            if (!request.url().includes('/api/')) return route.fulfill({contentType: 'text/html', body: '<html></html>'});
            if (request.method() === 'GET') {
                if (delay) await pending;
                return route.fulfill({json: {items: [], counters: {wins: 9}}});
            }
            const {definition, value} = Object.fromEntries(new URLSearchParams(request.postData()));
            if (definition) definitions.push(JSON.parse(definition));
            return route.fulfill({json: {revision: 10, value: Number(value)}});
        });
        await page.goto('http://editor.test/channel/for-you');
        await page.setContent(`<main><div data-workspace-page data-csrf="test">
            <button data-workspace-tab="commands">Custom Commands</button>
            ${fs.readFileSync('web/templates/channel/command_editor.html', 'utf8')}</div></main>`);
        for (const path of ['web/static/js/command-canvas-model.js', 'web/static/js/command-editor.js'])
            await page.addScriptTag({path});
        await page.locator('[data-workspace-tab]').click();
        await page.locator('[data-command-manage-counters]').click();
        await page.getByText('Saved values refreshed.').waitFor();
        delay = true;
        const refresh = page.getByText('Refresh counters', {exact: true});
        await refresh.click();
        const wins = page.getByLabel('Value for wins');
        await wins.fill('32');
        await page.locator('.cc-counter-card').getByText('Save', {exact: true}).click();
        await page.getByText('Saved wins.').waitFor();
        release();
        await refresh.waitFor();
        assert.equal(await wins.inputValue(), '32');
        await page.locator('[data-counter-close]').click();
        await page.getByText('+ Add command', {exact: true}).click();
        await page.getByLabel('Command name (without !)').fill('example');
        await page.getByText('+ Counter', {exact: true}).click();
        await page.getByRole('combobox', {name: 'Operation'}).selectOption('set');
        const value = page.getByLabel('Value', {exact: true});
        const save = page.getByRole('button', {name: 'Save', exact: true});
        for (const invalid of ['', '1.5', '1000000001']) {
            await value.fill(invalid);
            await page.getByText('Run test', {exact: true}).click();
            await save.click();
            await page.locator('[data-command-feedback]').filter({hasText: 'Enter a whole number between -1 billion'}).waitFor();
        }
        assert.deepEqual(definitions, []);
        await value.fill('0');
        await save.click();
        await page.getByText('Command saved.').waitFor();
        assert.deepEqual(definitions.map(d => d.blocks.at(-1).value), [0]);
    } finally { await browser.close(); }
});

test('preview follows test inputs and missing bounds or cooldown cannot silently become zero',
    {skip: !chromium || !fs.existsSync(executablePath || '')}, async () => {
    const browser = await chromium.launch({executablePath, headless:true});
    try {
        const page = await browser.newPage();
        page.setDefaultTimeout(4000);
        const posts=[];
        let release;
        const pending=new Promise(resolve=>{release=resolve;});
        await page.route('http://editor.test/**', async route=>{
            const req=route.request();
            if(!req.url().includes('/api/'))return route.fulfill({contentType:'text/html',body:'<html></html>'});
            if(req.method()==='GET')return route.fulfill({json:{items:[{revision:1,command:{
                name:'roll',permission:'moderator',enabled:false,cooldown:30,
                blocks:[{type:'random_number',name:'roll',min:1,max:100},{type:'reply',message:'{arg.mention}'}]
            }}]}});
            const data=Object.fromEntries(new URLSearchParams(req.postData()));
            posts.push(JSON.parse(data.definition));
            if(posts.length===2)await pending;
            return route.fulfill({json:data.action==='save'?{revision:2}:{trace:['Send message'],messages:['  ']}});
        });
        await page.goto('http://editor.test/channel/for-you');
        await page.setContent(`<main><div data-workspace-page data-csrf="test">
            <button data-workspace-tab="commands">Custom Commands</button>
            ${fs.readFileSync('web/templates/channel/command_editor.html', 'utf8')}</div></main>`);
        for(const path of ['web/static/js/command-canvas-model.js','web/static/js/command-editor.js'])
            await page.addScriptTag({path});
        await page.locator('[data-workspace-tab]').click();
        await page.getByText('Edit',{exact:true}).click();
        const run=page.getByText('Run test',{exact:true}), result=page.locator('[data-test-result]');
        const role=page.getByLabel('Test viewer role');
        await role.selectOption('moderator');
        await run.click();
        await page.getByText(/Skipped an empty reply/).waitFor();
        await role.selectOption('everyone');
        assert.equal(await result.textContent(),'');
        const requested=page.waitForRequest(r=>r.method()==='POST');
        await run.click();
        await requested;
        await page.getByLabel('Test arguments').fill('different');
        await page.getByLabel('Test username').fill('Another');
        release();
        await page.waitForFunction(()=>!document.querySelector('[data-run-test]').disabled);
        assert.equal(await result.textContent(),'');
        assert.equal(await page.locator('[data-command-dirty]').textContent(),'');
        const save=page.getByText('Save',{exact:true});
        for(const label of ['Channel cooldown (seconds)','Minimum','Maximum']){
            const field=page.getByLabel(label);
            await field.fill('');
            await run.click();
            await save.click();
            assert.match(await page.locator('[data-command-status]').textContent(),/whole number/);
            await field.fill('0');
        }
        await save.click();
        await page.locator('[data-command-status]').getByText('Command saved.').waitFor();
        assert.equal(posts.length,3);
        assert.deepEqual([posts[2].cooldown,posts[2].blocks[0].min,posts[2].blocks[0].max],[0,0,0]);
    } finally {await browser.close();}
});
