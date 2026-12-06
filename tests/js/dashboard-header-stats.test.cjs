const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

for (const {name, key, label, loadOnOpen} of [
    {name: 'stat toggles and refreshes still work after moving into the mobile sidebar', key: 'viewers', label: 'Viewers'},
    {name: 'Stream Together fills missing stats immediately and keeps visibility preferences', key: 'followers', label: 'Followers', loadOnOpen: true}
]) test(name, async () => {
    let currentValue = '12';
    let valueWrites = 0;
    const value = {
        get textContent() { return currentValue; },
        set textContent(text) { currentValue = text; valueWrites++; },
        hidden: false
    };
    const classes = new Set();
    let click;
    const attributes = {};
    const button = {
        dataset: {dashboardStat: key},
        classList: {toggle(name, enabled) { if (enabled) classes.add(name); else classes.delete(name); }},
        querySelector(selector) { return selector === 'span' ? {textContent: label} : value; },
        setAttribute(name, content) { attributes[name] = content; },
        addEventListener(event, handler) { if (event === 'click') click = handler; }
    };
    const dashboard = {style: {setProperty() {}}, querySelector() { return null; }};
    const fullPoints = {textContent: '2,500'};
    const compactPoints = {dataset: {}};
    const points = {querySelector: selector => selector === '[data-points-lost-compact]' ? compactPoints : fullPoints};
    const container = {
        dataset: {channelId: 'test', refreshUrl: '/stats', ...(loadOnOpen ? {loadStatsOnOpen: ''} : {})},
        closest() { return null; },
        querySelectorAll() { return [button]; },
        querySelector(selector) {
            if (selector === '[data-stream-status]') return null;
            return selector.includes('[data-dashboard-stat-value]') ? value : button;
        }
    };
    const timers = [];
    const storage = new Map();
    const context = {
        document: {hidden: false, querySelector(selector) {
            if (selector === '[data-dashboard-header-stats]') return container;
            return selector === '[data-dashboard-points-lost]' ? points : dashboard;
        }, addEventListener() {}},
        window: {localStorage: {getItem(key) { return storage.get(key); }, setItem(key, content) { storage.set(key, content); }}, setInterval(callback) { timers.push(callback); }, addEventListener() {}},
        CSS: {escape: String},
        fetch: async () => ({ok: true, json: async () => ({stats: [
            {key, display_value: '42'}, {key: 'points_lost', value: 1234567, display_value: '1,234,567'}
        ]})})
    };
    vm.runInNewContext(fs.readFileSync('web/static/js/dashboard-header-stats.js', 'utf8'), context);
    assert.equal(compactPoints.dataset.pointsLostCompact, '2.5k');
    if (loadOnOpen) {
        await new Promise(setImmediate);
        assert.equal(value.textContent, '42');
    }
    assert.equal(typeof click, 'function');
    click();
    assert.equal(value.hidden, true);
    assert.equal(attributes['aria-pressed'], 'true');
    assert.deepEqual(JSON.parse([...storage.values()][0]), [key]);
    await timers[0]();
    assert.equal(value.textContent, '42');
    assert.equal(fullPoints.textContent, '1,234,567');
    assert.equal(compactPoints.dataset.pointsLostCompact, '1.2m');
    assert.equal(button.title, `${label}: 42`);
    await timers[0]();
    assert.equal(valueWrites, 1);
    click();
    assert.equal(value.hidden, false);
});
