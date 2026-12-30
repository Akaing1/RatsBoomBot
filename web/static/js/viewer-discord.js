(() => {
    const panel = document.querySelector('[data-viewer-discord]');
    if (!panel?.dataset.binding) return;
    const status = panel.querySelector('[role=status]');
    const actions = panel.querySelector('[data-actions]');
    const balances = panel.querySelector('[data-balances]');
    const outcome = new URL(location.href).searchParams.get('discord_result');
    let busy = false;

    async function request(path, data) {
        const response = await fetch('/me/api/discord' + path, {
            cache: 'no-store', redirect: 'error',
            headers: {'X-Viewer-Binding': panel.dataset.binding, ...(data && {'Content-Type': 'application/json'})},
            ...(data && {method: 'POST',
                body: JSON.stringify({...data, csrf_token: panel.dataset.csrf})}),
        });
        if (!response.ok) throw Error();
        return response.json();
    }

    function button(label, action, primary = false) {
        const control = document.createElement('button');
        control.type = 'button';
        control.className = 'button ' + (primary ? 'primary' : 'secondary');
        control.textContent = label;
        control.onclick = async () => {
            if (busy) return;
            busy = true;
            actions.inert = true;
            try {
                await action();
            } catch {
                balances.hidden = true;
                balances.replaceChildren();
                status.textContent = 'Could not verify the result. Reload your account to check the link.';
            } finally {
                busy = false;
                actions.inert = false;
                status.focus({preventScroll: true});
            }
        };
        actions.append(control);
    }

    async function change(action, data) {
        await request('/' + action, data);
        await load(action);
    }

    async function load(action) {
        const {configured, linked, pending, binding, twitch_login} = await request('');
        if (binding !== panel.dataset.binding) throw Error();
        if (!configured && !linked && !pending) { panel.hidden = true; return; }
        panel.hidden = false;
        actions.replaceChildren();
        balances.hidden = true;
        balances.replaceChildren();
        if (pending) {
            status.textContent = 'Link Discord @' + pending.username + ' (' + pending.id + ') to Twitch @' + twitch_login + '? We save your Discord ID and username. In connected servers, /profile and /points show your Twitch login and balance privately. No spending or transfers.';
            const data = {confirmation: pending.confirmation};
            button('Confirm link', () => change('confirm', data), true);
            button('Cancel', () => change('cancel', data));
        } else if (linked) {
            status.textContent = 'Linked to @' + linked.username + ' on Twitch @' + twitch_login + '. Balances are read-only. Unlink first to switch Discord accounts.';
            button('View balances', async () => {
                const profile = await request('/profile');
                if (profile.discord_id !== linked.id) throw Error();
                const items = profile.channels.map(channel => {
                    const li = document.createElement('li');
                    li.textContent = channel.login + ' · ' + Number(channel.points).toLocaleString() + ' ' + channel.currency;
                    return li;
                });
                balances.replaceChildren(...items);
                balances.hidden = !items.length;
                status.textContent = profile.display_name + (items.length ? ' · Linked to @' + linked.username : ' · No channel balances yet.');
            });
            button('Unlink', () => {
                if (confirm('Unlink Discord @' + linked.username + ' from Twitch @' + twitch_login + '? Private commands will stop. Your Twitch points stay unchanged.')) return change('unlink', {id: linked.id, generation: linked.generation});
            });
        } else {
            status.textContent = action === 'unlink' ? 'Discord unlinked. You can link a different account now.'
                : action === 'cancel' || (action === 'initial' && outcome === 'cancelled') ? 'Link cancelled. No account was linked.'
                : action === 'initial' && outcome === 'error' ? 'Discord authorization failed. Check that this Discord account is not linked elsewhere and try again.'
                : 'Connect your Discord identity to this Twitch account. Review the link before confirming.';
            button('Link Discord', async () => {
                const url = new URL((await request('/connect', {})).url);
                if (url.origin !== 'https://discord.com' || !/^\/(api\/)?oauth2\/authorize$/.test(url.pathname)
                    || url.searchParams.getAll('scope').join(' ') !== 'identify') throw Error();
                location.assign(url.href);
            }, true);
        }
        if (action === 'initial' && outcome) status.focus();
    }
    load('initial').catch(() => {
        panel.hidden = false;
        status.textContent = 'Discord account information is unavailable. Reload to try again.';
    });
})();
