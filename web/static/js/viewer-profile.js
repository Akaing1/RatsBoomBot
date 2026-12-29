(() => {
    // Enhance the same authorized HTML used by chat links. Never cache another
    // community's controls, balance, or transaction result between selections.
    const initial = document.querySelector('main[data-viewer]');
    const menus = () => document.querySelectorAll('.viewer-controls details[open]');
    document.addEventListener('click', event => {
        for (const menu of menus()) if (!menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || document.querySelector('dialog:modal')) return;
        for (const menu of menus()) {
            menu.open = false;
            menu.querySelector('summary').focus();
        }
    });
    if (!initial) return;
    const globalPath = '/chatters/' + encodeURIComponent(initial.dataset.viewer);
    const direct = initial.dataset.community;
    const home = direct ? globalPath : location.pathname;
    const parse = async (path, signal) => {
        const response = await fetch(path, {signal, redirect: 'error', cache: 'no-store', mode: 'same-origin'});
        if (!response.ok) throw new Error('Unavailable profile');
        const page = new DOMParser().parseFromString(await response.text(), 'text/html');
        const main = page.querySelector('main[data-viewer]');
        if (!main || main.dataset.viewer !== initial.dataset.viewer || main.dataset.owner !== initial.dataset.owner)
            throw new Error('Profile or session changed');
        page.querySelectorAll('script').forEach(node => node.remove());
        return page;
    };

    function installChannel(content, main, nav) {
        const section = document.createElement('section');
        section.className = 'viewer-channel';
        section.append(nav, ...main.childNodes);
        content.replaceChildren(section);
    }

    function bind() {
        const select = document.getElementById('viewer-community');
        const content = document.getElementById('viewer-content');
        const status = document.getElementById('viewer-status');
        const global = document.createDocumentFragment();
        const links = document.querySelectorAll('.community-bar a');
        let pending;
        function mark(path) {
            select.value = path;
            const signIn = document.querySelector('.viewer-menu a[href^="/me/connect?"]');
            if (signIn) signIn.href = '/me/connect?next=' + encodeURIComponent(path || globalPath);
            for (const link of links) {
                if (link.pathname === path) link.setAttribute('aria-current', 'page');
                else link.removeAttribute('aria-current');
            }
        }
        if (direct) {
            global.append(...content.childNodes);
            const option = Array.from(select.options).find(o => o.value.endsWith('/' + direct));
            if (!option) select.add(new Option(initial.querySelector('h1').textContent, location.pathname));
            mark(option?.value || location.pathname);
            installChannel(content, initial, document.querySelector('.community-header-links'));
        }
        select.parentElement.hidden = false;
        async function choose(path) {
            pending?.abort();
            const request = pending = new AbortController();
            // Detach the global tabs once, preserving pet and filter state.
            if (!global.childNodes.length)
                global.append(...content.childNodes);
            mark(path);
            content.replaceChildren();
            status.textContent = '';
            content.removeAttribute('aria-busy');
            if (!path) {
                content.append(global);
                history.replaceState(null, '', home);
            } else {
                const name = select.selectedOptions[0].textContent;
                status.textContent = 'Loading ' + name + '…';
                content.setAttribute('aria-busy', 'true');
                const timeout = setTimeout(() => request.abort(), 12000);
                try {
                    const page = await parse(path, request.signal);
                    if (request !== pending) return;
                    const main = page.querySelector('main[data-community]');
                    if (!main || !path.endsWith('/' + main.dataset.community)) throw new Error('Community changed');
                    installChannel(content, main, page.querySelector('.community-header-links'));
                    history.replaceState(null, '', path);
                    status.textContent = name + ' stats loaded';
                } catch {
                    if (request !== pending) return;
                    status.textContent = 'Could not load ' + name + '.';
                    const retry = document.createElement('button');
                    retry.className = 'button secondary';
                    retry.textContent = 'Retry';
                    retry.onclick = () => { select.focus(); choose(path); };
                    content.append(retry);
                } finally {
                    clearTimeout(timeout);
                    if (request === pending) content.removeAttribute('aria-busy');
                }
            }
            document.dispatchEvent(new Event('viewer-content'));
            select.parentElement.scrollIntoView({block: 'start'});
        }
        select.onchange = () => {
            choose(select.value);
        };
        document.addEventListener('click', event => {
            const link = event.target.closest('.community-bar a, [data-viewer-channel]');
            if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.metaKey ||
                event.altKey || event.shiftKey || link.origin !== location.origin ||
                !Array.from(select.options).some(o => o.value === link.pathname)) return;
            event.preventDefault();
            choose(link.pathname);
            select.focus({preventScroll:true});
        });
    }

    if (!direct) return bind();
    // The original !stats page remains usable if the optional global shell fails.
    if (!AbortSignal.timeout) return;
    parse(globalPath, AbortSignal.timeout(10000)).then(page => {
        const layout = page.querySelector('.viewer-layout');
        if (!layout || !layout.querySelector('#viewer-content') || !initial.isConnected) return;
        const login = document.querySelector('.chatter-channel-auth');
        if (login) layout.querySelector('.viewer-menu a')?.replaceWith(login);
        const back = document.querySelector('.chatter-channel-back');
        if (back) layout.querySelector('.viewer-controls').append(back);
        document.querySelector('.site-header form[action="/me/logout"]')?.remove();
        initial.replaceWith(layout);
        bind();
        document.dispatchEvent(new Event('viewer-shell'));
        document.dispatchEvent(new Event('viewer-content'));
    }).catch(() => { /* Keep the server-rendered channel view. */ });
})();
