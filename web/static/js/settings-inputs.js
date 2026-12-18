(() => {
    'use strict';
    const book = document.querySelector('[data-settings-book]');
    if (!book) return;
    function grow(inputs) {
        const visible = [...inputs].filter(input => input.clientWidth);
        // Reset and measure together so resizing a section does not force a
        // separate layout for every text field.
        visible.forEach(input => { input.style.height = 'auto'; });
        const heights = visible.map(input => {
            const style = getComputedStyle(input);
            return input.scrollHeight + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
        });
        visible.forEach((input, index) => { input.style.height = `${heights[index]}px`; });
    }
    const growVisible = () => grow(book.querySelectorAll('textarea[data-settings-grow]'));
    book.addEventListener('input', event => { if (event.target.matches('textarea[data-settings-grow]')) grow([event.target]); });
    book.addEventListener('settings-section-changed', growVisible);
    let width;
    const observer = new ResizeObserver(entries => {
        const next = entries[0].contentRect.width;
        if (next !== width) { width = next; growVisible(); }
    });
    observer.observe(book);
    window.addEventListener('pagehide', () => observer.disconnect(), {once: true});
    book.querySelectorAll('[data-settings-list]').forEach(editor => {
        const value = editor.querySelector('[data-settings-list-value]');
        const messages = editor.hasAttribute('data-opening-messages');
        const field = messages ? 'textarea' : 'input';
        const list = document.createElement('div');
        list.className = 'settings-entry-list';
        const add = document.createElement('button');
        add.type = 'button'; add.className = 'button secondary'; add.textContent = messages ? '+ Add another message' : '+ Add entry';
        add.dataset.settingsAddEntry = '';
        function sync(reindex = false) {
            const rows = [...list.children];
            if (messages) add.disabled = rows.length >= 3;
            // The stored value uses Python splitlines(). Only row boundaries should create new posts.
            value.value = rows.map(row => {
                const text = row.querySelector(field).value.trim();
                return messages ? text.replace(/[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]+/g, ' ') : text;
            }).filter(Boolean).join('\n');
            if (reindex) rows.forEach((row, index) => {
                row.querySelector('span').textContent = index + 1;
                row.querySelector(field).setAttribute('aria-label', messages ? `${editor.dataset.entryLabel} ${index + 1}` : `${editor.dataset.entryLabel}, entry ${index + 1}`);
                const remove = row.querySelector('button');
                remove.setAttribute('aria-label', `Remove ${messages ? 'message' : 'entry'} ${index + 1}`);
                remove.disabled = rows.length === 1;
                remove.title = messages
                    ? (remove.disabled ? 'Clear the message to turn off opening messages' : 'Remove message')
                    : (remove.disabled ? 'Keep at least one entry' : 'Remove entry');
            });
            const input = rows[0].querySelector(field);
            input.setCustomValidity(value.value.length > Number(editor.dataset.entryLimit) ? `Keep the list to ${editor.dataset.entryLimit} characters or fewer.` : '');
        }
        function append(text = '') {
            const row = document.createElement('div'); row.className = 'settings-entry-row';
            const number = document.createElement('span'); number.setAttribute('aria-hidden', 'true');
            const input = document.createElement(field);
            input.className = 'profile-setting-input';
            input.maxLength = messages ? 500 : 100;
            if (messages) {
                input.rows = 1;
                input.dataset.settingsGrow = '';
            }
            input.value = text; input.placeholder = editor.dataset.entryPlaceholder;
            const remove = document.createElement('button');
            remove.type = 'button'; remove.className = 'button secondary settings-entry-remove'; remove.textContent = '×';
            remove.addEventListener('click', () => {
                const index = [...list.children].indexOf(row);
                row.remove(); sync(true);
                list.children[Math.min(index, list.children.length - 1)].querySelector(field).focus();
                value.dispatchEvent(new Event('input', {bubbles: true}));
            });
            input.addEventListener('input', () => sync());
            row.append(number, input, remove); list.append(row);
            return input;
        }
        const initial = value.value.split(/\r?\n/).filter(text => text.trim());
        (initial.length ? initial : ['']).forEach(append);
        value.hidden = true; editor.append(list, add); sync(true);
        add.addEventListener('click', () => { const input = append(); sync(true); input.focus(); });
        editor.addEventListener('settings-reset-list', () => {
            list.replaceChildren();
            const entries = value.value.split(/\r?\n/).filter(text => text.trim());
            (entries.length ? entries : ['']).forEach(append);
            sync(true);
        });
    });
    growVisible();
})();
