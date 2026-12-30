(() => {
    for (const time of document.querySelectorAll('[data-local]')) {
        const value = new Date(time.dateTime);
        const now = new Date(), yesterday = new Date(now);
        yesterday.setDate(now.getDate() - 1);
        const day = value.toDateString() === now.toDateString() ? 'Today'
            : value.toDateString() === yesterday.toDateString() ? 'Yesterday'
            : value.toLocaleDateString(undefined, {month:'short', day:'numeric'});
        time.textContent = day + ', ' + value.toLocaleTimeString(undefined, {hour:'numeric', minute:'2-digit'});
    }
    const panel = document.querySelector('.chat-panel');
    if (!panel) return;
    const bars = [...panel.querySelectorAll('[data-day]')];
    const metrics = panel.querySelectorAll('[data-metric]');
    const output = panel.querySelector('output');
    const date = new Intl.DateTimeFormat(undefined, {month: 'short', day: 'numeric', timeZone: 'UTC'});
    const number = new Intl.NumberFormat();
    function inspect(bar) {
        for (const item of bars) item.setAttribute('aria-pressed', String(item === bar));
        output.textContent = bar.getAttribute('aria-label');
    }
    function plot(button) {
        const metric = button.dataset.metric;
        const peak = Math.max(...bars.map(bar => Number(bar.dataset[metric])));
        panel.dataset.series = metric;
        for (const item of metrics) item.setAttribute('aria-pressed', String(item === button));
        for (const bar of bars) {
            bar.style.setProperty('--height', Number(bar.dataset[metric]) / peak * 100 + '%');
        }
    }
    for (const bar of bars) {
        const {day, messages, chatters, streams, claims} = bar.dataset;
        const detail = messages
            ? 'Messages ' + number.format(messages) + ' · Chatters ' + number.format(chatters)
            : 'No messages recorded';
        const label = date.format(new Date(day)) + ' UTC · ' + detail
            + (streams ? ' · Streams first seen ' + streams : '')
            + (claims ? ' · Redeem claims ' + claims : '');
        bar.addEventListener('keydown', event => {
            if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
            event.preventDefault();
            bars[bars.indexOf(bar) + (event.key === 'ArrowLeft' ? -1 : 1)]?.focus();
        });
        bar.setAttribute('aria-label', label);
        bar.title = label;
        for (const event of ['focus', 'click', 'mouseenter']) {
            bar.addEventListener(event, () => inspect(bar));
        }
    }
    for (const button of metrics) button.addEventListener('click', () => plot(button));
    plot(metrics[0]);
    inspect(bars.at(-1));
    const strip = panel.querySelector('.chat-bars');
    strip.scrollLeft = strip.scrollWidth;
})();
