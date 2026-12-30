const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
    class Element {
        constructor() {
            this.children = []; this.dataset = {}; this.attributes = {}; this.handlers = {};
            this.style = {setProperty() {}};
            this.classList = {add() {}, remove() {}, toggle() {}};
            this.clientWidth = 640; this.clientHeight = 360;
        }
        append(...children) { children.forEach(child => this.insertBefore(child, null)); }
        insertBefore(child, before) {
            child.remove(); child.parentElement = this;
            this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, child);
        }
        moveBefore(child, before) { this.insertBefore(child, before); }
        remove() {
            if (this.parentElement) this.parentElement.children.splice(this.parentElement.children.indexOf(this), 1);
            this.parentElement = null;
        }
        replaceChildren() { [...this.children].forEach(child => child.remove()); }
        setAttribute(key, value) { this.attributes[key] = value; }
        getAttribute(key) { return this.attributes[key]; }
        removeAttribute(key) { delete this.attributes[key]; }
        addEventListener(name, fn) { this.handlers[name] = fn; }
        contains() { return false; }
        hidePopover() {}
        getBoundingClientRect() { return {width: this.clientWidth, height: this.clientHeight}; }
    }
    const panel = new Element(), stage = new Element(), grid = new Element();
    panel.append(stage); stage.append(grid);
    panel.querySelector = selector => selector === '[data-stream-cards]' ? grid : stage;
    const active = new Set(), created = [], destroyed = [];
    const window = {
        createDashboardParticipantOrder: () => ({sort() {}, destroy() {}}),
        createRaidPreviewPlayer(host, login, report) {
            assert.equal(active.has(login), false, 'Each participant has at most one player');
            active.add(login); created.push(login); report('');
            return {destroy() { active.delete(login); destroyed.push(login); }};
        }
    };
    vm.runInNewContext(fs.readFileSync('web/static/js/dashboard-stream-together-cards.js', 'utf8'), {
        window, document: {createElement: () => new Element()},
        ResizeObserver: class {observe() {} disconnect() {}},
        matchMedia: () => ({matches: true})
    });
    const cards = window.createStreamTogetherCards(panel, () => {});
    const model = ['1', '2', '3'].map(user_id => ({user_id, user_login: `person${user_id}`, is_streaming: true}));
    return {panel, grid, cards, model, active, created, destroyed};
}

test('split view plays every eligible participant and preserves players on refresh and reorder', () => {
    const {cards, model, active, created, destroyed} = setup();
    cards.update(model);
    assert.deepEqual([...active], ['person1', 'person2', 'person3']);
    cards.update(model.map(guest => ({...guest, thumbnail_url: 'updated'})));
    cards.update([...model].reverse());
    assert.equal(created.length, 3);
    assert.deepEqual(destroyed, []);
    cards.destroy();
    assert.equal(active.size, 0);
});

test('offline, simulated, hidden, removed or undersized participants stop independently', () => {
    const {panel, grid, cards, model, active, created} = setup();
    cards.update(model);
    cards.update(model.map(guest => ({...guest, test_mode: guest.user_id === '2'})));
    assert.deepEqual([...active], ['person1', 'person3']);
    cards.update(model);
    assert.equal(active.size, 3);
    const hide = panel.children[2].children[0];
    hide.handlers.click();
    assert.equal(active.has('person2'), false);
    assert.equal(active.size, 2);
    hide.handlers.click();
    assert.equal(active.size, 3);
    const third = grid.children.find(card => card.dataset.userId === '3');
    third.children[0].clientHeight = 299;
    cards.update(model);
    assert.equal(active.has('person3'), false);
    cards.update(model.map(guest => ({...guest, is_streaming: guest.user_id !== '2'})));
    assert.deepEqual([...active], ['person1']);
    cards.update(model.slice(0, 1));
    assert.deepEqual([...active], ['person1']);
    assert.equal(created.filter(login => login === 'person1').length, 1);
    cards.destroy();
    assert.equal(active.size, 0);
});
