(() => {
    const day = 86400000;
    // Keep the stored reporting date intact even west of the date boundary.
    const date = options => new Intl.DateTimeFormat(undefined, {...options, timeZone:'UTC'});
    const month = date({month:'short'});
    const label = date({month:'short', day:'numeric', year:'numeric'});
    const weekday = date({weekday:'short'});

    function draw(root) {
        const {start, today, counts} = JSON.parse(root.dataset.chatDays);
        const grid = root.querySelector('.days-grid');
        if (grid.childElementCount) return;
        const first = Date.parse(start), last = Date.parse(today);
        const values = Object.values(counts).filter(n => n > 0);
        const total = values.reduce((sum, n) => sum + n, 0);
        root.querySelector('.days-summary').textContent = total
            ? total.toLocaleString() + (total === 1 ? ' message' : ' messages') + ' across ' +
              values.length + (values.length === 1 ? ' day' : ' days') + ' · 16 weeks'
            : 'No messages recorded in the last 16 weeks';
        const buttons = [];
        const output = root.querySelector('output');
        let selected;
        function describe(button) {
            output.textContent = button.getAttribute('aria-label');
        }
        function choose(button) {
            if (selected) selected.tabIndex = -1;
            selected = button;
            button.tabIndex = 0;
            describe(button);
        }
        function caption(row, column, text) {
            const el = document.createElement('span');
            el.style.gridArea = row + ' / ' + column;
            if (column === 1) el.className = 'days-weekday';
            el.textContent = text;
            el.setAttribute('aria-hidden', 'true');
            grid.append(el);
        }
        for (let time = first; time <= last; time += day) {
            const d = new Date(time), index = buttons.length;
            const row = index % 7 + 2, column = Math.floor(index / 7) + 2;
            if (column === 2) caption(row, 1, row % 2 === 0 ? weekday.format(d) : '');
            if (row === 2 && column < 17 && (index === 0 || (d.getUTCDate() <= 7 && column > 3)))
                caption(1, column, month.format(d));
            const count = counts[d.toISOString().slice(0, 10)] || 0;
            const tile = document.createElement('button');
            tile.type = 'button';
            tile.tabIndex = -1;
            tile.style.gridArea = row + ' / ' + column;
            tile.dataset.level = [1, 5, 15, 40].filter(n => count >= n).length;
            const detail = count ? count.toLocaleString() + (count === 1 ? ' message' : ' messages') : 'None recorded';
            tile.setAttribute('aria-label', label.format(d) + ' · ' + detail);
            tile.onmouseenter = () => describe(tile);
            tile.onmouseleave = () => describe(selected);
            tile.onfocus = tile.onclick = () => choose(tile);
            tile.onkeydown = event => {
                const offset = {ArrowLeft:-7, ArrowRight:7, ArrowUp:-1, ArrowDown:1, Home:-index, End:buttons.length-1-index}[event.key];
                if (!Number.isInteger(offset)) return;
                event.preventDefault();
                buttons[index + offset]?.focus();
            };
            buttons.push(tile);
            grid.append(tile);
        }
        choose(buttons.at(-1));
        const scroller = grid.parentElement;
        scroller.scrollLeft = scroller.scrollWidth;
        root.querySelector('.days-note').textContent = 'Reporting days may differ from local dates. Blank days may predate tracking.';
    }
    function render() { document.querySelectorAll('[data-chat-days]').forEach(draw); }
    render();
    document.addEventListener('viewer-content', render);
})();
