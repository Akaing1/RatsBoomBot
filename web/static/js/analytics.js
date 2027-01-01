(() => {
    const now = new Date(), yesterday = new Date(now);
    yesterday.setDate(now.getDate() - 1);
    const clock = new Intl.DateTimeFormat(undefined, {hour:'numeric', minute:'2-digit'});
    const axis = new Intl.DateTimeFormat(undefined, {day:'numeric'});
    function localStamp(value, precise = false) {
        const day = value.toDateString() === now.toDateString() ? 'Today'
            : value.toDateString() === yesterday.toDateString() ? 'Yesterday'
            : value.toLocaleDateString(undefined, {month:'short', day:'numeric',
                year: value.getFullYear() === now.getFullYear() ? undefined : 'numeric'});
        return precise ? day + ', ' + clock.format(value) : day;
    }
    function bucket(day) {
        const start = new Date(day + 'T00:00:00Z');
        // Adjacent report boundaries stay 24 hours apart even when local clocks change.
        const end = new Date(start.getTime() + 86400000);
        return {start, end, label: localStamp(start, true) + ' – ' + localStamp(end, true)};
    }
    for (const time of document.querySelectorAll('[data-local]')) {
        const value = new Date(time.dateTime);
        if (Number.isFinite(value.getTime())) time.textContent = localStamp(value);
    }
    const panel = document.querySelector('.chat-panel');
    const bars = [...(panel?.querySelectorAll('[data-day]') ?? [])];
    const range = document.querySelector('.report-range');
    const note = document.querySelector('.report-window');
    const first = bars[0]?.dataset.day || range?.dataset.start;
    const last = bars.at(-1)?.dataset.day || range?.dataset.end;
    if (first && last) {
        const start = bucket(first).start, end = bucket(last).end;
        if (range) range.textContent = 'Reporting days · ' + localStamp(start) + ' – ' + localStamp(bucket(last).start);
        if (note) {
            const times = [...new Set([start, ...bars.map(bar => bucket(bar.dataset.day).start), end]
                .map(value => clock.format(value)))];
            note.textContent = 'Reporting days start at ' + times.join(' or ') + ' in your local time. The latest day is incomplete.';
        }
    }
    const links = [...document.querySelectorAll('[data-view]')];
    const requested = new URLSearchParams(location.search).get('view');
    const selected = links.find(link => link.dataset.view === requested) || links[0];
    const view = selected?.dataset.view;
    if (selected) {
        document.body.dataset.view = view;
        selected.setAttribute('aria-current', 'page');
        document.querySelector('h1').textContent = selected.textContent.trim();
        for (const rangeLink of document.querySelectorAll('[data-days]')) {
            rangeLink.search += '&view=' + view;
        }
    }
    const categories = [...document.querySelectorAll('.category')];
    if (categories.length) {
        const total = categories.reduce((sum, row) => sum + Number(row.dataset.count), 0);
        const colors = ['#65f0c3', '#ac99ff', '#ffbc80', '#87cdff', '#f197ba'];
        let offset = 0;
        const segments = categories.map((row, i) => {
            row.style.setProperty('--color', colors[i]);
            const start = offset;
            offset += Number(row.dataset.count) * 100 / total;
            return colors[i] + ' ' + start + '% ' + offset + '%';
        });
        document.querySelector('.ring').style.background = 'conic-gradient(' + segments.join(',') + ')';
    }
    if (view === 'chat') {
        document.querySelector('.categories')?.setAttribute('hidden', '');
        document.querySelector('.streams')?.setAttribute('hidden', '');
    } else if (view === 'streams') {
        document.querySelector('.community')?.setAttribute('hidden', '');
    }
    if (!bars.length) return;
    const metrics = panel.querySelectorAll('[data-metric]');
    const output = panel.querySelector('output');
    const number = new Intl.NumberFormat();
    const tip = panel.querySelector('.chart-tip');
    const picker = panel.querySelector('select');
    if (picker) {
        for (const bar of bars) {
            picker.add(new Option(localStamp(bucket(bar.dataset.day).start), bar.dataset.day));
        }
        picker.addEventListener('change', () => {
            const bar = bars[picker.selectedIndex];
            dismiss();
            inspect(bar);
            bar.scrollIntoView({block:'nearest', inline:'center'});
        });
    }
    function dismiss() {
        if (tip) tip.hidden = true;
    }
    function inspect(bar, showTip = false) {
        for (const item of bars) item.setAttribute('aria-pressed', String(item === bar));
        if (picker) picker.value = bar.dataset.day;
        output.textContent = bar.getAttribute('aria-label');
        if (!tip || !showTip) return;
        const plot = tip.parentElement.getBoundingClientRect();
        const point = bar.getBoundingClientRect();
        tip.hidden = false;
        tip.textContent = output.textContent;
        const preferred = point.left - plot.left + point.width / 2 - tip.offsetWidth / 2;
        tip.style.left = Math.max(0, Math.min(preferred, plot.width - tip.offsetWidth)) + 'px';
    }
    function plot(button) {
        const plotArea = panel.querySelector('.plot');
        dismiss();
        const metric = button.dataset.metric;
        const names = {messages:'Messages', chatters:'Chatters', streams:'Streams first seen', claims:'Redeem claims'};
        const peak = Math.max(...bars.map(bar => Number(bar.dataset[metric])));
        panel.dataset.series = metric;
        for (const item of metrics) item.setAttribute('aria-pressed', String(item === button));
        if (plotArea) plotArea.dataset.peak = number.format(peak);
        const ratio = bar => Number(bar.dataset[metric]) / peak * 100;
        bars.forEach((bar, index) => {
            const value = bar.dataset[metric];
            const detail = names[metric] + ' ' + (value ? number.format(value) : '· No record');
            bar.setAttribute('aria-label', bucket(bar.dataset.day).label + ' · ' + detail);
            if (bar.getAttribute('aria-pressed') === 'true') output.textContent = bar.getAttribute('aria-label');
            bar.style.setProperty('--height', ratio(bar) + '%');
            bar.querySelector('span')?.toggleAttribute('data-point', Boolean(bar.dataset[metric]));
            bar.querySelector('svg')?.remove();
            const next = bars[index + 1];
            if (metric !== 'messages' || !bar.dataset.messages || !next?.dataset.messages) return;
            // Connect adjacent measurements only. Missing days are not zeroes.
            const ns = 'http://www.w3.org/2000/svg';
            const svg = document.createElementNS(ns, 'svg');
            svg.setAttribute('aria-hidden', 'true');
            const line = document.createElementNS(ns, 'line');
            line.setAttribute('x2', '100%');
            line.setAttribute('y1', (100 - ratio(bar)) + '%');
            line.setAttribute('y2', (100 - ratio(next)) + '%');
            svg.append(line);
            bar.append(svg);
        });
    }
    for (const bar of bars) {
        const {day} = bar.dataset;
        const period = bucket(day);
        const tick = bar.querySelector('time');
        if (tick) {
            tick.dateTime = period.start.toISOString();
            tick.textContent = axis.format(period.start);
        }
        bar.addEventListener('keydown', event => {
            if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
            event.preventDefault();
            bars[bars.indexOf(bar) + (event.key === 'ArrowLeft' ? -1 : 1)]?.focus();
        });
        bar.addEventListener('blur', dismiss);
        bar.addEventListener('mouseleave', dismiss);
        bar.addEventListener('keydown', event => {
            if (event.key === 'Escape') dismiss();
        });
        for (const event of ['focus', 'click', 'mouseenter']) {
            bar.addEventListener(event, () => inspect(bar, true));
        }
    }
    for (const button of metrics) button.addEventListener('click', () => plot(button));
    if (view === 'streams' || view === 'chat') {
        for (const button of metrics) {
            button.hidden = (view === 'streams') !== (button.dataset.metric === 'streams');
        }
        const heading = panel.querySelector('h2');
        if (heading) heading.textContent = view === 'chat' ? 'Community activity' : 'Stream starts';
    }
    const initial = view === 'streams' ? 'streams' : view === 'chat' ? 'chatters' : 'messages';
    const preferred = [...metrics].find(button => button.dataset.metric === initial);
    const available = [...metrics].find(button => !button.hidden);
    if (!available) {
        panel.hidden = true;
        return;
    }
    plot(preferred || available);
    inspect(bars.at(-1));
    const strip = panel.querySelector('.chat-bars');
    strip.scrollLeft = strip.scrollWidth;
    strip.addEventListener('scroll', dismiss);
    window.addEventListener('resize', dismiss);
})();
