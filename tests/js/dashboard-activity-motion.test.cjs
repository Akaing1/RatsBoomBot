const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

test('moderation headings append the target after a dot for any targeted action', () => {
    const template = fs.readFileSync('web/templates/channel/dashboard.html', 'utf8');
    const script = template.slice(template.indexOf('        function renderModActions(actions)'),
        template.indexOf('        async function reviewAutomod('));
    const createElement = () => ({children: [], dataset: {}, appendChild(child) { this.children.push(child); }});
    const content = {...createElement(), replaceChildren() { this.children.length = 0; }};
    const render = vm.runInNewContext(`${script}\nrenderModActions`, {
        document: {createElement}, modActionContent: content, moderationIcon: createElement, appendActivityTime() {},
    });
    render([
        {action: 'VIP', target: 'Display Name (viewer)', target_login: 'viewer'},
        {action: 'Unvip', target_login: 'viewer'},
        {action: 'Mod', target: 'viewer'},
        {action: 'Unmod', target: 'viewer'},
        {action: 'Warn', target: 'another_viewer'},
        {action: 'Clear'},
    ]);
    const headings = content.children[0].children.map(row => row.children[1].children[0].textContent);
    assert.deepEqual(headings, [
        'VIP · Display Name (viewer)', 'Unvip · viewer', 'Mod · viewer', 'Unmod · viewer',
        'Warn · another_viewer', 'Clear',
    ]);
});

test('stream event preview adds samples to the shared feed and retains them across polling', () => {
    const template = fs.readFileSync('web/templates/channel/dashboard.html', 'utf8');
    const preview = template.slice(template.indexOf('        function renderActivityWithSamples()'),
        template.indexOf('        function renderModeration(data)'));
    const window = {};
    vm.runInNewContext(fs.readFileSync('web/static/js/dashboard-test-names.js', 'utf8'), {window});
    const calls = {};
    const refresh = vm.runInNewContext(`
        let latestActivity = [];
        const testStreamEvents = [];
        let testEventSequence = 0;
        ${preview}
        entries => { latestActivity = entries; renderActivityWithSamples(); }
    `, {window, Math: {random: () => 0, floor: Math.floor, min: Math.min},
        console: {info() {}}, renderAllActivity: entries => { calls.all = entries; }});
    const command = {kind: 'command', occurred_at: '2000-01-01T00:00:00Z'};
    const realFollow = {kind: 'follow', occurred_at: '2100-01-01T00:00:00Z'};
    refresh([command]);
    const debug = window.dashboardActivityDebug;
    const [raidId] = debug.streamEvent('raid');
    assert.equal(calls.all[0].id, raidId);
    assert.equal(calls.all[0].event_text, 'test_squid raided with 25 viewers.');
    assert.equal(calls.all[1], command);
    const sampleIds = debug.streamEvent();
    assert.equal(sampleIds.length, 7);
    const samples = calls.all.filter(entry => sampleIds.includes(entry.id));
    assert.equal(new Set(samples.map(entry => entry.username)).size, 7);
    assert.equal(samples.find(entry => entry.kind === 'sub').event_text, 'test_mina subscribed at Tier 1.');
    assert.equal(samples.find(entry => entry.kind === 'sub_gift').event_text, 'test_pee gifted a Tier 1 sub to test_squid.');
    refresh([realFollow, command]);
    assert.equal(calls.all[0], realFollow);
    assert.equal(calls.all.length, 10);
    assert.throws(() => debug.streamEvent('unknown'), /Use all or/);
});

test('activity filters reuse rows, mix categories, retain scroll, and share read state', () => {
    function classes() {
        const names = new Set();
        return {contains: name => names.has(name), toggle: (name, active) => active ? names.add(name) : names.delete(name)};
    }
    const inputs = ['stream-events', 'redeems', 'commands'].map(activityFilterOption => {
        const label = {classList: classes(), querySelector: () => input};
        const input = {dataset: {activityFilterOption}, checked: true, closest: () => label};
        return input;
    });
    const toggle = {classList: classes(), setAttribute() {}};
    const options = new EventTarget();
    const clear = new EventTarget();
    const rows = [['stream-events', 'follow'], ['stream-events', 'raid'], ['commands', 'command']]
        .map(([activitySource, activityKey]) => ({dataset: {activitySource, activityKey}, classList: {contains: () => false}}));
    let rendered = [];
    let rowQueries = 0;
    const content = {scrollTop: 0, closest: () => null, contains: row => rendered.includes(row), querySelector: () => null,
        querySelectorAll: selector => {
            if (!selector.startsWith('[data-activity-source]')) return [];
            rowQueries++;
            return rendered;
        }};
    const scroller = {update() {}};
    let intersect;
    class IntersectionObserver {
        constructor(callback) { intersect = callback; }
        observe() {}
        unobserve() {}
        disconnect() {}
    }
    const template = fs.readFileSync('web/templates/channel/dashboard.html', 'utf8');
    const script = template.slice(template.indexOf('        const allActivitySources'), template.indexOf('        function renderActivityWithSamples()'));
    const render = vm.runInNewContext(`
        let lastAllActivitySignature = null;
        let activityRowCache = new Map();
        function renderFeed(entries) {
            recordRendered(entries);
            activityRowCache = new Map(entries.map(row => [row.dataset.activityKey, {row}]));
        }
        ${script}\nrenderAllActivity`, {
        document: new EventTarget(), window: new EventTarget(), IntersectionObserver, allActivityContent: content,
        activityFilter: {dataset: {channelId: 'test'}}, activityFilterInputs: inputs, activityFilterToggle: toggle, activityFilterOptions: options,
        activityFilterCount: {}, activityFilterClear: clear, allActivityScroller: scroller, renderEmptyState() {},
        renderTopScroller: (_, callback) => callback(), recordRendered: entries => { rendered = entries; }
    });
    const show = (target, intersectionRatio = 1) => intersect([{target, intersectionRatio}]);

    render([]);
    render(rows);
    assert.equal(rowQueries, 0);
    content.scrollTop = 60;
    inputs[0].checked = false;
    options.dispatchEvent(new Event('change'));
    assert.deepEqual(rows.map(row => row.hidden), [true, true, false]);
    assert.equal(content.scrollTop, 0);
    show(rows[2]);
    assert.equal(inputs[0].closest().classList.contains('has-unseen'), true);
    assert.equal(toggle.classList.contains('has-unseen'), true);
    clear.dispatchEvent(new Event('click'));
    assert.deepEqual(rows.map(row => row.hidden), [false, false, false]);
    assert.equal(content.scrollTop, 60);
    assert.equal(toggle.classList.contains('has-unseen'), false);
    show(rows[0]);
    show(rows[1], 0);
    assert.equal(scroller.hasUnseen, true);
    show(rows[1]);
    assert.equal(scroller.hasUnseen, false);
    const solo = new Event('contextmenu', {cancelable: true});
    Object.defineProperty(solo, 'target', {value: inputs[2]});
    options.dispatchEvent(solo);
    assert.deepEqual(inputs.map(input => input.checked), [false, false, true]);
    assert.equal(solo.defaultPrevented, true);
    options.dispatchEvent(solo);
    assert.ok(inputs.every(input => input.checked));
});

test('activity updates retain unchanged rows and only rebuild changed content', () => {
    const template = fs.readFileSync('web/templates/channel/dashboard.html', 'utf8');
    const code = template.slice(template.indexOf('        let activityRowCache'), template.indexOf('        function buildActivityRow'));
    const children = [];
    const list = {children, get firstElementChild() { return children[0] || null; },
        insertBefore(row, cursor) { row.remove(); children.splice(cursor ? children.indexOf(cursor) : children.length, 0, row); }};
    const render = vm.runInNewContext(`${code}\nrenderFeed`, {
        document: {createElement: () => list}, allActivityContent: {replaceChildren() {}}, window: {}, activityMatches: () => true,
        buildActivityRow: entry => ({dataset: {}, textContent: entry.detail, querySelector: () => null,
            remove() { const index = children.indexOf(this); if (index >= 0) children.splice(index, 1); },
            get nextElementSibling() { return children[children.indexOf(this) + 1] || null; }})
    });
    const prior = {kind: 'command', id: 'a', detail: 'First'};
    const survivor = {kind: 'command', id: 'b', detail: 'Second'};
    render([prior, survivor]);
    const newEntry = {kind: 'command', id: 'c', detail: 'Third'};
    const sameRow = children[1];
    render([newEntry, {...prior, detail: 'Changed'}, {...survivor}]);
    assert.deepEqual(children.map(row => row.textContent), ['Third', 'Changed', 'Second']);
    assert.equal(children[2], sameRow);
    render([newEntry, survivor]);
    assert.deepEqual(children.map(row => row.textContent), ['Third', 'Second']);
    assert.equal(children[1], sameRow);
});

function setup(reduced = false) {
    const timers = [];
    const window = {
        matchMedia: () => ({matches: reduced}),
        getComputedStyle: () => ({paddingTop: '13px', paddingBottom: '13px'}),
        setTimeout: callback => { timers.push(callback); },
        requestAnimationFrame: () => 1,
        cancelAnimationFrame() {}
    };
    vm.runInNewContext(fs.readFileSync('web/static/js/dashboard-activity-motion.js', 'utf8'), {window, performance: {now: () => 0}, WeakMap, WeakSet, Set});
    const container = {
        items: [], scrollTop: 0, isConnected: true, hidden: false,
        closest() { return this.hidden ? {} : null; },
        querySelectorAll() { return this.items; },
        querySelector(selector) { return selector === '.activity-list' ? this : null; },
        getBoundingClientRect() { return {top: 0}; },
        addEventListener() {}, removeEventListener() {},
        insertBefore(row, next) {
            row.parentElement = this;
            const index = this.items.indexOf(next);
            if (index < 0) this.items.push(row);
            else this.items.splice(index, 0, row);
        }
    };
    function row(id) {
        const classes = new Set();
        return {
            dataset: {activityKey: id}, parentElement: container, isConnected: true,
            classList: {contains: name => classes.has(name), add: name => classes.add(name), remove: (...names) => names.forEach(name => classes.delete(name))},
            style: {setProperty() {}},
            getBoundingClientRect() { return {height: 54, top: 0, bottom: 54}; },
            addEventListener() {}, removeEventListener() {}, setAttribute() {},
            remove() { container.items = container.items.filter(item => item !== this); this.isConnected = false; }
        };
    }
    return {motion: window.dashboardActivityMotion, container, row, timers};
}

test('activity scroll updates avoid geometry reads at the top and retain a reused visible row when scrolled', () => {
    const source = fs.readFileSync('web/templates/channel/dashboard.html', 'utf8');
    const code = source.slice(source.indexOf('        function renderTopScroller('), source.indexOf('        const allActivityScroller'));
    const render = vm.runInNewContext(`${code}\nrenderTopScroller`, {window: {}});
    let writes = 0;
    const atTop = {get scrollTop() { return 0; }, set scrollTop(_) { writes++; },
        get scrollHeight() { assert.fail('A following feed does not need its previous height'); },
        getBoundingClientRect() { assert.fail('A following feed does not need an anchor'); }};
    render({element: atTop, update() {}}, () => {}, true);
    assert.equal(writes, 0);

    let top = 8;
    const row = {getBoundingClientRect: () => ({top, bottom: top + 24})};
    const scrolled = {scrollTop: 120, scrollHeight: 300, getBoundingClientRect: () => ({top: 0}),
        contains: item => item === row, querySelectorAll: () => [row],
        querySelector() { assert.fail('The existing row is still attached'); }};
    render({element: scrolled, update() {}}, () => { top += 30; }, true);
    assert.equal(scrolled.scrollTop, 150);
});

test('initial history and unchanged polling do not fold every row again', () => {
    const {motion, container, row} = setup();
    const first = row('a');
    motion.reconcile(container, () => { container.items = [first]; });
    assert.equal(first.classList.contains('is-activity-appearing'), false);
    const refreshed = row('a');
    motion.reconcile(container, () => { container.items = [refreshed]; });
    assert.equal(refreshed.classList.contains('is-activity-appearing'), false);
});

test('new events fold in and removed events slide out without replaying survivors', () => {
    const {motion, container, row, timers} = setup();
    const removed = row('a');
    motion.reconcile(container, () => { container.items = [removed, row('b')]; });
    const added = row('c');
    const survivor = row('b');
    motion.reconcile(container, () => { container.items = [added, survivor]; });
    assert.equal(added.classList.contains('is-activity-appearing'), true);
    assert.equal(survivor.classList.contains('is-activity-appearing'), false);
    assert.equal(removed.classList.contains('is-activity-removing'), true);
    assert.equal(removed.inert, true);
    timers.forEach(callback => callback());
    assert.equal(container.items.includes(removed), false);
    assert.equal(added.classList.contains('is-activity-appearing'), false);
});

test('AutoMod removal stays visible during the exit then removes the row', () => {
    const {motion, container, row, timers} = setup();
    const held = row('held');
    container.items = [held];
    motion.remove(container, held);
    assert.equal(container.items.includes(held), true);
    assert.equal(held.classList.contains('is-activity-removing'), true);
    timers.forEach(callback => callback());
    assert.equal(container.items.length, 0);
});

test('new-entry highlight clears independently of the folding animation', () => {
    const {motion, row, timers} = setup();
    const entry = row('new');
    motion.highlight(entry);
    assert.equal(entry.classList.contains('is-new-entry'), true);
    timers.forEach(callback => callback());
    assert.equal(entry.classList.contains('is-new-entry'), false);
    const reduced = setup(true);
    const quiet = reduced.row('quiet');
    reduced.motion.highlight(quiet);
    assert.equal(quiet.classList.contains('is-new-entry'), false);
});

test('reduced motion and hidden panels remove immediately', () => {
    for (const reduced of [true, false]) {
        const {motion, container, row} = setup(reduced);
        container.hidden = !reduced;
        const held = row('held');
        container.items = [held];
        motion.remove(container, held);
        assert.equal(container.items.length, 0);
    }
});

test('switching tabs cancels the prior transition and respects reduced motion', () => {
    let played = 0, cancelled = 0;
    const panel = {animate() { played++; return {cancel() { cancelled++; }}; }};
    const {motion} = setup();
    motion.switchTab(panel);
    motion.switchTab(panel);
    assert.equal(played, 2);
    assert.equal(cancelled, 1);
    setup(true).motion.switchTab(panel);
    assert.equal(played, 2);
});
