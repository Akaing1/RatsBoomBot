function initViewerRail() {
    const rail = document.getElementById('viewer-rail');
    const toggle = document.getElementById('rail-toggle');
    const edge = document.getElementById('rail-edge');
    if (!rail?.showModal || !toggle || !edge) return;

    rail.removeAttribute('open');
    document.documentElement.classList.add('viewer-rail-ready');
    toggle.setAttribute('aria-controls', rail.id);
    toggle.setAttribute('aria-haspopup', 'dialog');
    toggle.setAttribute('aria-expanded', 'false');
    const desktop = matchMedia('(min-width: 901px) and (hover: hover) and (pointer: fine)');
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    let leaveTimer;
    let previous;
    let armed = true;

    function show(proximity) {
        if (rail.open || document.querySelector('dialog:modal')) return;
        previous = proximity ? document.activeElement : toggle;
        armed = !proximity;
        toggle.setAttribute('aria-expanded', 'true');
        rail.showModal();
        rail.scrollTop = 0;
    }

    function dismiss() {
        if (!rail.open) return;
        clearTimeout(leaveTimer);
        leaveTimer = null;
        rail.close();
        toggle.setAttribute('aria-expanded', 'false');
        if (previous?.isConnected && previous !== document.body) previous.focus({preventScroll: true});
        else toggle.focus({preventScroll: true});
    }

    toggle.addEventListener('click', () => rail.open ? dismiss() : show(false));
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
    function stay() {
        clearTimeout(leaveTimer);
        leaveTimer = null;
    }
    function leave() {
        if (rail.open && !leaveTimer) leaveTimer = setTimeout(dismiss, 180);
    }
    rail.addEventListener('keydown', stay);
    rail.addEventListener('pointerdown', stay);

    document.addEventListener('pointermove', event => {
        if (!desktop.matches || event.pointerType !== 'mouse' || event.buttons) return;
        const distance = document.documentElement.clientWidth - event.clientX;
        if (distance > 48) armed = true;
        edge.classList.toggle('near', distance < 96);
        if (distance < 96) edge.style.setProperty('--pointer-y', event.clientY + 'px');
        if (rail.open) {
            // Measure the settled boundary, independent of the entrance transform.
            if (distance > rail.offsetWidth + 44) leave();
            else stay();
        } else if (armed && distance >= 0 && distance <= 22) show(true);
    }, {passive: true});
    document.documentElement.addEventListener('pointerleave', () => {
        edge.classList.remove('near');
        if (desktop.matches) leave();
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
