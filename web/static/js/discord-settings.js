(() => {
    'use strict';
    const root = document.querySelector('[data-discord-settings]');
    if (!root) return;
    const book = root.closest('[data-settings-book]');
    const connect = root.querySelector('[data-connect]');
    const retry = root.querySelector('[data-retry]');
    const status = root.querySelector('[data-status]');
    const destinations = root.querySelector('[data-destinations]');
    const dirty = new Set();
    const dot = book.querySelector('[data-settings-tab="discord"]').closest('.settings-menu-section').querySelector('.settings-dirty-dot');
    let loaded = false;

    async function request(path = '', body) {
        const response = await fetch('/channel/api/discord' + path, {
            cache: 'no-store', redirect: 'error',
            ...(body && {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({...body, csrf_token: root.dataset.csrf}),
            }),
        });
        const result = await response.json();
        if (!response.ok) {
            const error = new Error(typeof result.detail === 'string' ? result.detail : 'Discord request failed.');
            error.status = response.status;
            throw error;
        }
        return result;
    }

    function toggle(button, enabled) {
        button.classList.toggle('live', enabled);
        button.setAttribute('aria-checked', String(enabled));
        button.querySelector('.state-toggle-current').textContent = enabled ? 'Enabled' : 'Disabled';
        button.querySelector('.state-toggle-alternate').textContent = enabled ? 'Disable' : 'Enable';
    }

    const commands = root.querySelector('[data-command-panel]');
    const servers = commands.querySelector('[data-servers]');
    const message = commands.querySelector('[data-command-status]');
    const reload = commands.querySelector('[data-reload-servers]');
    let serverRequest = 0;

    function unavailable() {
        servers.replaceChildren();
        message.textContent = 'Could not verify command settings. Reload servers to check.';
        reload.hidden = false;
    }
    async function loadServers() {
        const current = ++serverRequest;
        servers.replaceChildren();
        reload.hidden = true;
        message.textContent = 'Checking servers…';
        commands.hidden = false;
        try {
            const {broadcaster_id, servers: entries} = await request('-commands');
            if (current !== serverRequest) return;
            message.textContent = '';
            commands.hidden = !entries.length;
            for (const item of entries) {
                const card = document.createElement('article');
                card.className = 'profile-setting-card';
                const title = document.createElement('strong');
                title.textContent = 'Server ' + item.guild_id + ' · Channel ' + item.channel_id;
                const button = document.createElement('button');
                button.className = 'button secondary';
                button.type = 'button';
                button.disabled = !item.available && !item.enabled;
                button.textContent = item.enabled ? 'Disable private commands' :
                    item.available ? 'Enable private commands' : 'Commands unavailable';
                button.setAttribute('aria-label', button.textContent + ' for server ' + item.guild_id);
                button.onclick = async () => {
                    if (current !== serverRequest || servers.inert) return;
                    const enabled = !item.enabled;
                    if (enabled && !confirm('Allow linked members to check their own Twitch login and balance across server ' + item.guild_id + '?')) return;
                    servers.inert = true;
                    try {
                        await request('-commands', {broadcaster_id, destination_id: item.destination_id,
                            revision: item.revision, enabled});
                        if (current !== serverRequest) return;
                        await loadServers();
                        if (current + 1 === serverRequest && reload.hidden) {
                            message.textContent = 'Private commands ' + (enabled ? 'enabled' : 'disabled') + ' for server ' + item.guild_id + '.';
                        }
                    } catch {
                        if (current === serverRequest) unavailable();
                    } finally {
                        servers.inert = false;
                    }
                };
                const actions = document.createElement('div');
                actions.className = 'toggle-actions';
                actions.append(button);
                card.append(title, actions);
                servers.append(card);
            }
        } catch {
            if (current === serverRequest) unavailable();
        }
    }
    reload.onclick = loadServers;

    function destination(item) {
        const card = root.querySelector('template').content.firstElementChild.cloneNode(true);
        const feedback = card.querySelector('[data-feedback]');
        const editor = card.querySelector('[data-editor]');
        const disconnect = card.querySelector('[data-disconnect]');
        const refresh = card.querySelector('[data-refresh]');
        const save = card.querySelector('[data-save]');
        const cancel = card.querySelector('[data-cancel]');
        const title = 'Server ' + item.guild_id + ' · Channel ' + item.channel_id;
        card.querySelector('h4').textContent = title;
        card.setAttribute('aria-label', title);
        const fields = [...card.querySelectorAll('[data-event]')].map(node => ({
            event: node.dataset.event, input: node.querySelector('textarea'),
            button: node.querySelector('[role=switch]'), preview: node.querySelector('[data-preview]'),
            output: node.querySelector('output'),
        }));
        function values() {
            return Object.fromEntries(fields.map(({event, input, button}) => [
                event, {enabled: button.getAttribute('aria-checked') === 'true', template: input.value},
            ]));
        }
        function track(changed) {
            if (changed) dirty.add(card); else dirty.delete(card);
            dot.hidden = !dirty.size;
            save.disabled = cancel.disabled = !changed;
        }
        function restore() {
            for (const {event, input, button, output} of fields) {
                input.value = item.events[event].template;
                toggle(button, item.events[event].enabled);
                output.textContent = '';
            }
            feedback.textContent = '';
            track(false);
        }
        function changed() {
            const events = values();
            track(fields.some(({event}) => events[event].enabled !== item.events[event].enabled ||
                events[event].template !== item.events[event].template));
            feedback.textContent = '';
        }
        for (const {event, input, button, preview, output} of fields) {
            input.addEventListener('input', () => { output.textContent = ''; changed(); });
            button.addEventListener('click', () => {
                toggle(button, button.getAttribute('aria-checked') !== 'true');
                changed();
            });
            preview.addEventListener('click', async () => {
                if (!input.reportValidity()) return;
                const template = input.value;
                preview.disabled = true;
                output.textContent = 'Preparing preview…';
                try {
                    const result = await request('/preview', {event, template});
                    if (input.value === template) output.textContent = result.content;
                } catch (error) {
                    if (input.value === template) output.textContent = error.message;
                } finally {
                    preview.disabled = false;
                }
            });
        }
        cancel.addEventListener('click', restore);
        save.addEventListener('click', async () => {
            if (card.inert || fields.some(({input}) => !input.reportValidity())) return;
            const events = values();
            card.inert = true;
            try {
                const result = await request('/' + item.id + '/save', {events, revision: item.revision});
                item.revision = result.revision;
                item.events = events;
                track(false);
                feedback.textContent = 'Announcements saved.';
            } catch (error) {
                if (error.status === 409) {
                    refresh.hidden = false;
                    editor.inert = true;
                }
                feedback.textContent = error.message;
            } finally {
                card.inert = false;
            }
        });
        refresh.addEventListener('click', async () => {
            if (card.inert) return;
            card.inert = true;
            try {
                const result = await request();
                const latest = result.destinations.find(row => row.id === item.id);
                if (!latest) {
                    track(false);
                    card.remove();
                    loadServers();
                    status.textContent = 'Channel disconnected.';
                    return;
                }
                item = latest;
                restore();
                editor.inert = false;
                refresh.hidden = true;
                if (item.revoking) { pending(); loadServers(); }
                else feedback.textContent = 'Latest channel settings loaded.';
            } catch (error) {
                feedback.textContent = error.message;
            } finally {
                card.inert = false;
            }
        });
        function pending() {
            refresh.hidden = true;
            track(false);
            editor.hidden = true;
            feedback.textContent = 'Disconnect incomplete. Retry to remove the webhook.';
            disconnect.textContent = 'Retry disconnect';
        }
        disconnect.addEventListener('click', async () => {
            if (card.inert || !confirm('Disconnect ' + title + ' and remove its announcement webhook?')) return;
            card.inert = true;
            try {
                await request('/' + item.id + '/disconnect', {});
                track(false);
                card.remove();
                loadServers();
                status.textContent = 'Channel disconnected.';
                connect.focus();
            } catch (error) {
                if (error.status === 502) pending();
                loadServers();
                feedback.textContent = error.message;
            } finally {
                card.inert = false;
            }
        });
        restore();
        if (item.revoking) pending();
        return card;
    }

    connect.addEventListener('click', async () => {
        if (dirty.size) {
            status.textContent = 'Save or cancel your Discord changes before connecting another channel.';
            return;
        }
        connect.disabled = true;
        try {
            const result = await request('/connect', {});
            const url = new URL(result.url);
            if (url.origin !== 'https://discord.com' || url.pathname !== '/oauth2/authorize') throw new Error('Invalid Discord authorization link.');
            location.assign(url.href);
            connect.disabled = false;
        } catch (error) {
            status.textContent = error.message;
            connect.disabled = false;
        }
    });
    async function load() {
        loaded = true;
        retry.hidden = true;
        try {
            const result = await request();
            destinations.replaceChildren(...result.destinations.map(destination));
            connect.disabled = !result.configured;
            if (result.destinations.length) loadServers();
            const messages = new Map([
                ['connected', 'Channel connected. Choose announcements and save to enable them.'],
                ['duplicate', 'That channel is already connected.'],
                ['error', 'Could not connect the channel. Try again.'],
            ]);
            const url = new URL(location.href);
            status.textContent = !result.configured ? 'New Discord connections are unavailable.' :
                messages.get(url.searchParams.get('discord_result')) || (result.destinations.length ? '' : 'No channels connected.');
            url.searchParams.delete('discord_result');
            history.replaceState(history.state, '', url);
        } catch {
            status.textContent = 'Could not load Discord settings.';
            retry.hidden = false;
        }
    }
    retry.addEventListener('click', load);
    book.addEventListener('settings-section-changed', event => {
        if (!loaded && event.detail?.key === 'discord') load();
    });
    if (!root.closest('[data-settings-page]').hidden) load();
    window.addEventListener('beforeunload', event => {
        if (dirty.size) { event.preventDefault(); event.returnValue = ''; }
    });
})();
