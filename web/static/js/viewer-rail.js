function initViewerRail() {
    const rail = document.getElementById('viewer-rail');
    const toggle = document.getElementById('rail-toggle');
    const edge = document.getElementById('rail-edge');
    const close = document.getElementById('rail-close');
    if (!rail?.showModal || !toggle || !edge || !close) return;

    rail.removeAttribute('open');
    document.documentElement.classList.add('viewer-rail-ready');
    toggle.setAttribute('aria-controls', rail.id);
    toggle.setAttribute('aria-haspopup', 'dialog');
    toggle.setAttribute('aria-expanded', 'false');
    const desktop = matchMedia('(min-width: 901px) and (hover: hover) and (pointer: fine)');
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    let hovering = false;
    let previous;
    let armed = true;

    function show(proximity) {
        if (rail.open || document.querySelector('dialog:modal')) return;
        previous = proximity ? document.activeElement : toggle;
        hovering = proximity;
        armed = !proximity;
        toggle.setAttribute('aria-expanded', 'true');
        rail.showModal();
        rail.scrollTop = 0;
    }

    function dismiss() {
        if (!rail.open) return;
        rail.close();
        toggle.setAttribute('aria-expanded', 'false');
        if (previous?.isConnected && previous !== document.body) previous.focus({preventScroll: true});
        else if (!hovering) toggle.focus({preventScroll: true});
        hovering = false;
    }

    toggle.addEventListener('click', () => show(false));
    close.addEventListener('click', dismiss);
    rail.addEventListener('cancel', event => {
        event.preventDefault();
        dismiss();
    });
    // Only dismiss on completed clicks, so the underlying page never receives the tap.
    rail.addEventListener('click', event => {
        if (event.target.closest('.community-bar a')) dismiss();
        if (event.target !== rail) return;
        const box = rail.getBoundingClientRect();
        if (event.clientX < box.left || event.clientX > box.right ||
            event.clientY < box.top || event.clientY > box.bottom) dismiss();
    });
    // Once the visitor interacts, keep the dialog open until explicitly dismissed.
    for (const type of ['keydown', 'pointerdown', 'focusin']) {
        rail.addEventListener(type, event => {
            if (type !== 'focusin' || event.target !== close) hovering = false;
        });
    }

    document.addEventListener('pointermove', event => {
        if (!desktop.matches || event.pointerType !== 'mouse' || event.buttons) return;
        const distance = document.documentElement.clientWidth - event.clientX;
        if (distance > 48) armed = true;
        edge.classList.toggle('near', distance < 96);
        if (distance < 96) edge.style.setProperty('--pointer-y', event.clientY + 'px');
        if (hovering && event.clientX < rail.getBoundingClientRect().left - 8) dismiss();
        else if (armed && distance >= 0 && distance <= 22) show(true);
    }, {passive: true});
    document.documentElement.addEventListener('pointerleave', () => {
        edge.classList.remove('near');
        if (hovering) dismiss();
    });

    // Reuse a fixed set of nodes. CSS owns animation timing, including idle pauses.
    for (let i = 0; i < 6; i++) {
        const mote = document.createElement('i');
        mote.style.setProperty('--n', i);
        edge.append(mote);
    }
    for (let i = 0; i < 2; i++) {
        const pulse = document.createElement('span');
        const relocate = () => { pulse.style.top = (5 + Math.random() * 90) + '%'; };
        relocate();
        pulse.addEventListener('animationiteration', relocate);
        edge.append(pulse);
    }

    function updateMotion() {
        edge.classList.toggle('moving', desktop.matches && !reduced.matches && !document.hidden);
    }
    desktop.addEventListener('change', updateMotion);
    reduced.addEventListener('change', updateMotion);
    document.addEventListener('visibilitychange', updateMotion);
    updateMotion();
}

if (document.getElementById('viewer-rail')) initViewerRail();
else document.addEventListener('viewer-shell', initViewerRail, {once: true});
