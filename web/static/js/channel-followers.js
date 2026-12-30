(() => {
    const root = document.querySelector('[data-followers]');
    if (!root) return;
    const following = root.dataset.directory === 'following';
    const endpoint = root.dataset.directoryUrl;
    const members = following ? 'followed channels' : 'followers';
    const form = root.querySelector('[data-followers-controls]'), body = root.querySelector('[data-followers-rows]');
    const status = root.querySelector('[data-followers-status]'), warning = root.querySelector('[data-followers-warning]');
    const prev = root.querySelector('[data-followers-prev]'), next = root.querySelector('[data-followers-next]');
    const refresh = root.querySelector('[data-followers-refresh]');
    const rolesMenu = root.querySelector('.followers-roles-menu');
    function syncRoleCount() {
        const count = rolesMenu.querySelectorAll('input:checked').length;
        rolesMenu.querySelector('[data-followers-role-count]').textContent = count ? `(${count})` : '';
    }
    function closeRolesOutside(event) { if (!rolesMenu.contains(event.target)) rolesMenu.open = false; }
    document.addEventListener('pointerdown', closeRolesOutside);
    rolesMenu.addEventListener('keydown', event => {
        if (event.key === 'Escape' && rolesMenu.open) { event.preventDefault(); rolesMenu.open = false; rolesMenu.querySelector('summary').focus(); }
    });
    rolesMenu.addEventListener('change', syncRoleCount);
    syncRoleCount();
    const expanded = new Set();
    const panel = root.querySelector('.followers-table-wrap'), table = panel.querySelector('table');
    let columnCount, botColumns = false, switchingColumns = false, slideFrame = 0, sizedWidth = 0, snapTimer, draggingColumns = false, pendingHash = false;
    const favoriteKey = `ratsboombot:raid-favorites:${root.dataset.channelId}`;
    const favoriteSync = window.createRaidFavorites?.(root.dataset.channelId, root.dataset.csrfToken);
    let favorites = readFavorites();
    function readFavorites() {
        try {
            const saved = JSON.parse(localStorage.getItem(favoriteKey) || '[]');
            return new Set(Array.isArray(saved) ? saved.filter(id => typeof id === 'string' && /^\d{1,25}$/.test(id)).slice(0, 100) : []);
        } catch (_) { return new Set(); }
    }
    let pendingFavorite = null, shoutoutsEnabled = false;
    const shoutoutSaving = new Set();
    const shoutoutsSavedDuringLoad = new Map();
    function closeFavoriteConfirmation(event) {
        if (pendingFavorite === null) return;
        if (event && event.target.closest('.follower-favorite-action') === pendingFavorite) return;
        pendingFavorite = null;
        for (const action of body.querySelectorAll('.follower-favorite-action.is-confirming')) {
            action.classList.remove('is-confirming');
            const button = action.querySelector('.follower-favorite-remove'); button.disabled = true; button.tabIndex = -1;
        }
    }
    document.addEventListener('pointerdown', closeFavoriteConfirmation);
    const standardColumns = [['name', 'Name'], ['raid_favorite', '★'], ['roles', 'Roles'], ['messages', 'Messages'], ['followed_at', 'Following Since'], ['last_seen', 'Last Active']];
    const visibleStandardColumns = () => shoutoutsEnabled ? [...standardColumns.slice(0, 2), ['automatic_shoutout', 'Shoutouts'], ...standardColumns.slice(2)] : standardColumns;
    const slidingFraction = () => shoutoutsEnabled ? .56 : .66;
    const extraColumns = [
        ['first_redeems', 'First redeems'], ['check_ins', 'Check-ins'],
        ['achievement_count', 'Achievements', 'Unique achievements unlocked in this channel.'],
        ['points', 'Current points'], ['lifetime_points', 'Points earned'],
        ['points_spent', 'Points spent', 'Historical spending totals are not recorded.'],
        ['watch_minutes', 'Watch time'],
    ];
    const sortableColumns = new Set([...standardColumns, ...extraColumns].map(([key]) => key));
    sortableColumns.add('automatic_shoutout');
    function writeLocation(replace = false) {
        const url = new URL(location.href);
        const params = new URLSearchParams({columns: botColumns ? 'bot' : 'standard', sort: form.elements.sort.value,
            direction: form.elements.direction.value, page: String(page)});
        if (form.elements.page_size.value !== '25') params.set('page_size', form.elements.page_size.value);
        url.hash = params.toString();
        if (url.href !== location.href) {
            if (replace) history.replaceState(history.state, '', url);
            else history.pushState(history.state, '', url);
        }
    }
    function restoreLocation(initial = false) {
        if (switchingColumns) { pendingHash = true; return; }
        const params = new URLSearchParams(location.hash.slice(1));
        const sort = sortableColumns.has(params.get('sort')) ? params.get('sort') : 'followed_at';
        const direction = params.get('direction') === 'asc' ? 'asc' : 'desc';
        const showBot = params.get('columns') === 'bot';
        const requestedPage = Number(params.get('page'));
        const nextPage = /^[1-9]\d*$/.test(params.get('page') || '') && Number.isSafeInteger(requestedPage) ? requestedPage : 1;
        const requestedSize = params.get('page_size');
        const size = ['10', '25', '50', '100'].includes(requestedSize) ? requestedSize : '25';
        const changed = sort !== form.elements.sort.value || direction !== form.elements.direction.value
            || nextPage !== page || size !== form.elements.page_size.value;
        form.elements.sort.value = sort; form.elements.direction.value = direction;
        form.elements.page_size.value = size;
        page = nextPage;
        if (initial) { botColumns = showBot; return; }
        if (showBot !== botColumns) switchColumns(showBot, false, false);
        if (changed && !stopped) { closeAllStats(); clearTimeout(debounce); load(); }
    }
    function onHashChange() { restoreLocation(); }
    window.addEventListener('hashchange', onHashChange);
    function buildColumns() {
        const columns = [...visibleStandardColumns(), ['next', ''], ['back', ''], ...extraColumns];
        columnCount = columns.length;
        const header = table.tHead.rows[0], group = table.querySelector('colgroup');
        header.replaceChildren(); group.replaceChildren();
        for (const [key, label] of columns) {
            const col = document.createElement('col');
            col.dataset.fraction = key === 'name' ? '28' : key === 'raid_favorite' ? '6' : key === 'automatic_shoutout' ? '10' : ['next', 'back'].includes(key) ? '4' : standardColumns.some(([id]) => id === key) ? String(shoutoutsEnabled ? 13 : 15.5) : String((shoutoutsEnabled ? 52 : 62) / 7);
            group.append(col);
            const th = document.createElement('th'); th.scope = 'col';
            if (['next', 'back'].includes(key)) {
                th.className = 'followers-switch-header';
                const button = document.createElement('button'), arrow = document.createElement('span');
                button.type = 'button'; button.className = 'followers-columns-toggle'; button.dataset.followersView = key === 'next' ? 'bot' : 'standard';
                button.setAttribute('aria-label', key === 'next' ? 'Show RatsBoomBot columns' : 'Show standard columns'); button.title = key === 'next' ? 'RatsBoomBot columns' : 'Standard columns';
                arrow.dataset.followersColumnsArrow = ''; arrow.setAttribute('aria-hidden', 'true'); arrow.textContent = key === 'next' ? '›' : '‹';
                button.append(arrow); th.append(button); header.append(th); continue;
            }
            th.dataset.followersColumn = key;
            const button = document.createElement('button'), icon = document.createElement('span');
            button.type = 'button'; button.dataset.followersSort = key; button.append(document.createTextNode(label));
            if (key === 'raid_favorite') button.dataset.sortLabel = 'Raid favorites';
            if (key === 'automatic_shoutout') { button.dataset.sortLabel = 'Automatic shoutouts'; button.title = 'Automatic shoutouts'; }
            icon.setAttribute('aria-hidden', 'true'); icon.textContent = '↕'; button.append(icon); th.append(button);
            header.append(th);
        }
        syncColumnView(); sizeColumns();
    }
    function syncColumnView() {
        table.dataset.columns = panel.dataset.columns = botColumns ? 'bot' : 'standard';
        for (const button of table.querySelectorAll('[data-followers-view]')) {
            button.toggleAttribute('data-followers-columns', button.dataset.followersView !== (botColumns ? 'bot' : 'standard'));
            button.disabled = switchingColumns;
        }
    }
    function columnViewWidth() { return Math.max(1080, panel.clientWidth); }
    function sizeColumns() {
        const width = columnViewWidth();
        if (width === sizedWidth) return;
        sizedWidth = width; table.style.width = `${width * (1 + slidingFraction())}px`;
        table.style.setProperty('--followers-view-width', `${width}px`);
        table.style.setProperty('--followers-name-width', `${width * .28}px`);
        table.style.setProperty('--followers-favorite-width', `${width * .06}px`);
        for (const col of table.querySelectorAll('col')) col.style.width = `${width * Number(col.dataset.fraction) / 100}px`;
        if (!switchingColumns) panel.scrollLeft = botColumns ? width * slidingFraction() : 0;
    }
    async function switchColumns(showBot, focus = false, updateLocation = true) {
        if (switchingColumns) return;
        clearTimeout(snapTimer);
        switchingColumns = true;
        botColumns = showBot; syncColumnView();
        if (updateLocation) writeLocation();
        try {
            const from = panel.scrollLeft, to = botColumns ? columnViewWidth() * slidingFraction() : 0;
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) panel.scrollLeft = to;
            else await new Promise(resolve => {
                const start = performance.now();
                function step(now) {
                    const progress = Math.min(1, (now - start) / 320), eased = progress * progress * (3 - 2 * progress);
                    panel.scrollLeft = from + (to - from) * eased;
                    if (progress < 1 && !stopped) slideFrame = requestAnimationFrame(step); else resolve();
                }
                slideFrame = requestAnimationFrame(step);
            });
        } finally {
            switchingColumns = false; syncColumnView();
            if (focus && !stopped) table.querySelector('[data-followers-columns]').focus({preventScroll: true});
            if (pendingHash && !stopped) { pendingHash = false; restoreLocation(); }
        }
    }
    panel.addEventListener('click', event => {
        const button = event.target.closest('[data-followers-view]');
        if (button) switchColumns(button.dataset.followersView === 'bot', true);
    });
    function scheduleColumnSnap() {
        clearTimeout(snapTimer);
        if (switchingColumns || draggingColumns || stopped) return;
        snapTimer = setTimeout(() => {
            const right = columnViewWidth() * slidingFraction(), showBot = panel.scrollLeft >= right / 2;
            if (Math.abs(panel.scrollLeft - (showBot ? right : 0)) > 1 || botColumns !== showBot) switchColumns(showBot);
        }, 150);
    }
    panel.addEventListener('scroll', scheduleColumnSnap, {passive: true});
    panel.addEventListener('pointerdown', () => { draggingColumns = true; clearTimeout(snapTimer); });
    function endColumnDrag() { if (draggingColumns) { draggingColumns = false; scheduleColumnSnap(); } }
    document.addEventListener('pointerup', endColumnDrag);
    document.addEventListener('pointercancel', endColumnDrag);
    const rendered = new Map(), heights = new Map(), images = new Map(), imageQueue = new Set(), imageRetry = new Map(), partners = new Map();
    function partnerMarker(name, enabled) {
        const text = name.querySelector('.follower-person-text');
        const label = text.textContent;
        if (text.querySelector('.follower-partner')) text.textContent = label;
        if (!enabled) return;
        const badge = document.createElement('span'); badge.className = 'follower-partner';
        badge.title = 'Twitch Partner'; badge.setAttribute('role', 'img'); badge.setAttribute('aria-label', 'Twitch Partner');
        badge.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 1 3 3 4-.2.2 4 3 3-3 3-.2 4-4-.2-3 3-3-3-4 .2-.2-4-3-3 3-3 .2-4 4 .2z"/><path d="m7.5 12 3 3 6-6" fill="none" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
        // Keep the final grapheme and badge together even when the login wraps.
        const last = typeof Intl.Segmenter === 'function'
            ? new Intl.Segmenter().segment(label).containing(label.length - 1)?.segment
            : Array.from(label).at(-1);
        const tail = document.createElement('span');
        tail.className = 'follower-partner-tail';
        tail.append(last || '', badge);
        text.replaceChildren(label.slice(0, label.length - (last?.length || 0)), tail);
    }
    let rows = [], rowsSignature = '', renderDay = '', offsets = [0], page = 1, controller, timer, debounce, sequence = 0, frame = 0, windowDirty = true;
    let imageTimer, imageController, imageBusy = false, stopped = false;
    const avatarObserver = new IntersectionObserver(entries => {
        for (const entry of entries) if (entry.isIntersecting) {
            avatarObserver.unobserve(entry.target);
            imageQueue.add(entry.target.dataset.followerAvatar);
        }
        if (imageQueue.size) { clearTimeout(imageTimer); imageTimer = setTimeout(loadImages, 50); }
    }, {rootMargin: '120px'});
    function applyImage(img, url) {
        if (!url || img.getAttribute('src') === url) return;
        try { if (new URL(url).protocol === 'https:') img.src = url; } catch (_) {}
    }
    async function loadImages() {
        if (imageBusy || stopped) return;
        const mounted = new Set([...body.querySelectorAll('[data-follower-avatar]')].map(img => img.dataset.followerAvatar));
        const ids = [...imageQueue].filter(id => mounted.has(id) && !images.has(id) && (imageRetry.get(id) || 0) <= Date.now()).slice(0, 100);
        imageQueue.clear();
        if (!ids.length) return;
        imageBusy = true; imageController = new AbortController();
        try {
            const response = await fetch(`${endpoint}/profiles?${new URLSearchParams({ids: ids.join(',')})}`, {signal: imageController.signal, headers: {Accept: 'application/json'}});
            if (!response.ok) throw new Error('Profile pictures unavailable');
            const data = await response.json();
            const found = new Map((data.profiles || []).map(item => [item.id, item.profile_image_url]));
            for (const profile of data.profiles || []) partners.set(profile.id, profile.is_partner === true);
            for (const id of ids) images.set(id, found.get(id) || '');
            const requested = new Set(ids);
            for (const img of body.querySelectorAll('[data-follower-avatar]')) if (requested.has(img.dataset.followerAvatar)) {
                applyImage(img, images.get(img.dataset.followerAvatar));
                partnerMarker(img.closest('.follower-person').querySelector('.follower-name'), partners.get(img.dataset.followerAvatar));
            }
        } catch (error) { if (error.name !== 'AbortError') for (const id of ids) imageRetry.set(id, Date.now() + 30_000); }
        finally { imageBusy = false; if (imageQueue.size && !stopped) imageTimer = setTimeout(loadImages, 50); }
    }
    function scheduleRender() { if (!frame && !stopped) frame = requestAnimationFrame(() => { frame = 0; renderWindow(); }); }
    function rebuildOffsets() {
        windowDirty = true;
        offsets = [0]; let extraRows = 0;
        rows.forEach((item, index) => {
            const measured = heights.get(item.user_id) || {};
            const pair = rendered.get(index);
            const visibleDetails = expanded.has(item.user_id) || pair && !pair.details.hidden;
            offsets.push(offsets[index] + (measured.row || 68) + (visibleDetails ? measured.details || 170 : 0));
            if (pair) { pair.row.setAttribute('aria-rowindex', String(index + extraRows + 2)); pair.details.setAttribute('aria-rowindex', String(index + extraRows + 3)); }
            if (visibleDetails) extraRows++;
        });
        table.setAttribute('aria-rowcount', String(rows.length + extraRows + 1));
    }
    function indexAt(position) {
        let index = 0;
        while (index < rows.length - 1 && offsets[index + 1] <= position) index++;
        return index;
    }
    const rowObserver = new ResizeObserver(entries => {
        const top = body.getBoundingClientRect().top;
        const anchor = indexAt(Math.max(0, -top)), previous = offsets[anchor] || 0;
        let changed = false;
        for (const entry of entries) {
            const node = entry.target, item = rows[Number(node.dataset.followerIndex)];
            if (!item || !node.isConnected || node.hidden) continue;
            const height = entry.borderBoxSize?.[0]?.blockSize || entry.contentRect.height, key = node.classList.contains('follower-details') ? 'details' : 'row';
            const measured = heights.get(item.user_id) || {};
            if (height > 0 && Math.abs((measured[key] || 0) - height) > .5) { measured[key] = height; heights.set(item.user_id, measured); changed = true; }
        }
        if (changed) {
            rebuildOffsets();
            const delta = (offsets[anchor] || 0) - previous;
            if (top < 0 && delta) window.scrollBy({top: delta, behavior: 'instant'});
            scheduleRender();
        }
    });
    const numberFormat = new Intl.NumberFormat();
    const number = value => numberFormat.format(Number(value || 0));
    const watchTime = value => `${number(Math.floor((value || 0) / 60))}h ${number((value || 0) % 60)}m`;
    function statValue(item, key, expanded = false) {
        if (key === 'watch_minutes') return watchTime(item[key]);
        if (key === 'points_spent' && item[key] == null) return expanded ? 'Not recorded' : '—';
        return number(item[key]);
    }
    const dateCache = new Map();
    function date(value, dateOnly = false) {
        if (!value) return '—';
        const key = `${dateOnly}:${value}`;
        if (dateCache.has(key)) return dateCache.get(key);
        const parsed = new Date(/Z$|[+-]\d\d:\d\d$/.test(value) ? value : value.replace(' ', 'T') + 'Z');
        const text = Number.isNaN(parsed.getTime()) ? '—' : dateOnly ? parsed.toLocaleDateString() : parsed.toLocaleString();
        if (dateCache.size >= 256) dateCache.delete(dateCache.keys().next().value);
        dateCache.set(key, text);
        return text;
    }
    function cell(row, text) { const node = document.createElement('td'); node.textContent = text; if (text === '—') node.className = 'follower-empty'; row.append(node); return node; }
    function roleTags(item) {
        const group = document.createElement('div'); group.className = 'follower-roles';
        const labels = item.role_labels || [];
        for (const label of labels) { const tag = document.createElement('span'); tag.className = 'follower-role-tag'; tag.textContent = label; tag.title = label; group.append(tag); }
        if (!labels.length) { group.textContent = '—'; group.classList.add('is-empty'); }
        return group;
    }
    function ensureDetails(item, details) {
        if (details.firstChild) return;
        const detailCell = cell(details, ''); detailCell.colSpan = columnCount;
        const list = document.createElement('dl');
        const pairs = [...extraColumns.map(([key, label, tooltip]) => [label, statValue(item, key, true), key === 'watch_minutes' ? watchTime(item[key]) : tooltip]),
            ['First seen in channel', date(item.first_seen)], ['Last active in channel', date(item.last_seen)], ['Twitch user ID', item.user_id]];
        for (const [title, value, tooltip] of pairs) {
            const group = document.createElement('div'), term = document.createElement('dt'), description = document.createElement('dd');
            term.textContent = title; description.textContent = value;
            if (tooltip) description.title = tooltip;
            group.append(term, description); list.append(group);
        }
        const roleGroup = document.createElement('div'), roleTitle = document.createElement('dt'), roleValue = document.createElement('dd');
        roleTitle.textContent = 'Roles'; roleValue.append(roleTags(item)); roleGroup.append(roleTitle, roleValue); list.append(roleGroup);
        const heading = document.createElement('h4'); heading.className = 'follower-stats-heading'; heading.textContent = 'RatsBoomBot stats';
        const content = document.createElement('div'); content.className = 'follower-detail-content'; content.append(heading, list); detailCell.append(content);
    }
    function syncSortHeaders() {
        root.querySelectorAll('[data-followers-sort]').forEach(button => {
            const selected = button.dataset.followersSort === form.elements.sort.value;
            const ascending = form.elements.direction.value === 'asc';
            button.closest('th').setAttribute('aria-sort', selected ? ascending ? 'ascending' : 'descending' : 'none');
            button.querySelector('span').textContent = selected ? ascending ? '▲' : '▼' : '↕';
            const label = button.dataset.sortLabel || button.firstChild.textContent.trim();
            const nextAscending = selected ? !ascending : ['name', 'label'].includes(button.dataset.followersSort);
            button.setAttribute('aria-label', `${label}: sort ${nextAscending ? 'ascending' : 'descending'}`);
        });
    }
    function createRow(item, index) {
            const row = document.createElement('tr'), details = document.createElement('tr');
            row.dataset.followerIndex = details.dataset.followerIndex = String(index);
            details.className = 'follower-details'; details.id = `follower-${item.user_id}`; details.hidden = !expanded.has(item.user_id);
            const person = document.createElement('div'); person.className = 'follower-person';
            const toggle = document.createElement('button'); toggle.className = 'follower-expand'; toggle.type = 'button';
            toggle.setAttribute('aria-label', `Details for ${item.login || item.name}`);
            const name = document.createElement('a'); name.className = 'follower-name';
            name.href = `https://www.twitch.tv/${encodeURIComponent(item.login || item.name)}`;
            name.target = '_blank'; name.rel = 'noopener noreferrer';
            const avatar = document.createElement('span'); avatar.className = 'follower-avatar'; avatar.dataset.initial = [...item.name][0] || '?'; avatar.setAttribute('aria-hidden', 'true');
            const img = document.createElement('img'); img.width = img.height = 34; img.alt = ''; img.loading = 'lazy'; img.decoding = 'async'; img.dataset.followerAvatar = item.user_id;
            avatar.append(img);
            const username = item.login || '', displayName = item.name || username;
            const text = document.createElement('span'); text.className = 'follower-person-text';
            text.textContent = username && displayName.toLowerCase() !== username.toLowerCase() ? `${displayName} (${username})` : username || displayName;
            toggle.setAttribute('aria-expanded', String(!details.hidden)); toggle.setAttribute('aria-controls', details.id);
            name.append(text);
            partnerMarker(name, item.is_partner ?? partners.get(item.user_id));
            person.append(toggle, avatar, name); cell(row, '').append(person);
            const favorite = document.createElement('button'); favorite.type = 'button'; favorite.className = 'follower-favorite';
            favorite.textContent = favorites.has(item.user_id) ? '★' : '☆';
            favorite.setAttribute('aria-label', `Raid favorite: ${item.login || item.name}`);
            favorite.setAttribute('aria-pressed', String(favorites.has(item.user_id)));
            const action = document.createElement('div'), strip = document.createElement('div'), remove = document.createElement('button');
            action.className = 'follower-favorite-action'; action.dataset.userId = item.user_id; strip.className = 'follower-favorite-strip';
            remove.type = 'button'; remove.className = 'follower-favorite-remove'; remove.textContent = '×'; remove.disabled = true; remove.tabIndex = -1;
            remove.title = 'Are you sure you want to remove this raid favorite?'; remove.setAttribute('aria-label', `Confirm removing ${item.login || item.name} from raid favorites`);
            strip.append(favorite, remove); action.append(strip);
            cell(row, '').className = 'follower-favorite-cell'; row.lastElementChild.append(action);
            if (shoutoutsEnabled) {
                const holder = document.createElement('div'), track = document.createElement('div');
                holder.className = 'follower-favorite-action follower-shoutout-action'; holder.dataset.userId = item.user_id;
                track.className = 'follower-favorite-strip';
                const control = root.querySelector('[data-followers-shoutout-toggle]').content.firstElementChild.cloneNode(true);
                control.classList.toggle('live', item.automatic_shoutout);
                control.setAttribute('aria-checked', String(item.automatic_shoutout));
                control.setAttribute('aria-label', `Automatic shoutout: ${item.login || item.name}`);
                control.title = 'Automatic shoutout'; control.disabled = shoutoutSaving.has(item.user_id);
                const confirm = remove.cloneNode(true); confirm.title = 'Remove from automatic shoutouts?';
                confirm.setAttribute('aria-label', `Confirm removing ${item.login || item.name} from automatic shoutouts`);
                track.append(control, confirm); holder.append(track);
                cell(row, '').className = 'follower-shoutout-cell'; row.lastElementChild.append(holder);
            }
            cell(row, '').append(roleTags(item));
            cell(row, number(item.messages)).className = 'follower-number';
            const followed = cell(row, date(item.followed_at, true));
            followed.classList.add('follower-date');
            if (followed.textContent !== '—') {
                const days = Math.max(0, Math.floor((Date.now() - new Date(item.followed_at).getTime()) / 86_400_000));
                followed.title = `${date(item.followed_at)}\nFollowing for ${days ? `${number(days)} ${days === 1 ? 'day' : 'days'}` : 'less than a day'}`;
            }
            const lastSeen = cell(row, date(item.last_seen, true));
            lastSeen.classList.add('follower-date');
            if (lastSeen.textContent !== '—') lastSeen.title = date(item.last_seen);
            cell(row, '').className = 'follower-switch-cell';
            cell(row, '').className = 'follower-switch-cell';
            for (const [key, , tooltip] of extraColumns) {
                const metric = cell(row, statValue(item, key)); metric.classList.add('follower-number');
                if (key === 'watch_minutes') metric.title = watchTime(item[key]);
                else if (tooltip) metric.title = tooltip;
            }
            if (!details.hidden) ensureDetails(item, details);
            if (images.has(item.user_id)) applyImage(img, images.get(item.user_id)); else avatarObserver.observe(img);
            rowObserver.observe(row); rowObserver.observe(details);
            return {row, details, favorite, userId: item.user_id, signature: renderDay + JSON.stringify(item)};
    }
    function spacer(height) {
        const row = document.createElement('tr'); row.className = 'follower-spacer'; row.setAttribute('aria-hidden', 'true'); row.setAttribute('role', 'presentation');
        const td = cell(row, ''); td.colSpan = columnCount; td.style.height = `${Math.max(0, height)}px`; return row;
    }
    function renderWindow() {
        const bodyTop = body.getBoundingClientRect().top;
        const top = Math.max(0, -bodyTop), bottom = Math.max(0, window.innerHeight - bodyTop);
        const start = Math.max(0, indexAt(top) - 3), end = Math.min(rows.length, indexAt(bottom) + 4);
        const indices = new Set(Array.from({length: Math.max(0, end - start)}, (_, index) => start + index));
        const focused = document.activeElement.closest?.('[data-follower-index]');
        if (focused && body.contains(focused)) indices.add(Number(focused.dataset.followerIndex));
        if (!windowDirty && indices.size === rendered.size && [...indices].every(index => rendered.has(index))) return;
        for (const [index, pair] of rendered) if (!indices.has(index)) {
            rowObserver.unobserve(pair.row); rowObserver.unobserve(pair.details); avatarObserver.unobserve(pair.row.querySelector('img'));
            pair.row.remove(); pair.details.remove(); rendered.delete(index);
        }
        const desired = []; let previous = 0;
        for (const index of [...indices].sort((a, b) => a - b)) {
            if (index >= rows.length) continue;
            if (offsets[index] > previous) desired.push(spacer(offsets[index] - previous));
            if (!rendered.has(index)) rendered.set(index, createRow(rows[index], index));
            const pair = rendered.get(index); desired.push(pair.row, pair.details); previous = offsets[index + 1];
        }
        if (offsets[rows.length] > previous) desired.push(spacer(offsets[rows.length] - previous));
        if (!rows.length) { const row = document.createElement('tr'); cell(row, `No ${members} to display.`).colSpan = columnCount; desired.push(row); }
        const keep = new Set(desired);
        for (const node of [...body.children]) if (!keep.has(node)) node.remove();
        desired.forEach((node, index) => { if (body.children[index] !== node) body.insertBefore(node, body.children[index] || null); });
        rebuildOffsets();
        windowDirty = false;
    }
    function render(nextRows) {
        renderDay = new Date().toDateString();
        const signature = renderDay + JSON.stringify(nextRows);
        if (signature === rowsSignature) return;
        closeFavoriteConfirmation();
        rowsSignature = signature;
        const same = rows.length === nextRows.length && rows.every((item, index) => item.user_id === nextRows[index].user_id);
        if (same) {
            for (const [index, pair] of rendered) {
                if (pair.signature === renderDay + JSON.stringify(nextRows[index])) continue;
                rowObserver.unobserve(pair.row); rowObserver.unobserve(pair.details); avatarObserver.unobserve(pair.row.querySelector('img'));
                pair.row.remove(); pair.details.remove(); rendered.delete(index);
            }
            rows = nextRows; rebuildOffsets(); renderWindow();
            return;
        }
        rowObserver.disconnect(); avatarObserver.disconnect(); rendered.clear(); body.replaceChildren();
        rows = nextRows; body.dataset.totalRows = String(rows.length); rebuildOffsets();
        if (panel.getBoundingClientRect().top < 0) window.scrollTo({top: window.scrollY + panel.getBoundingClientRect().top, behavior: 'instant'});
        renderWindow();
    }
    async function load(force = false) {
        clearTimeout(timer); controller?.abort(); controller = new AbortController();
        shoutoutsSavedDuringLoad.clear();
        const request = ++sequence;
        syncSortHeaders();
        prev.disabled = next.disabled = true; refresh.disabled = true; root.setAttribute('aria-busy', 'true');
        const params = new URLSearchParams(new FormData(form)); params.set('page', String(page));
        if (favorites.size && (form.elements.raid_favorites.checked || form.elements.sort.value === 'raid_favorite')) params.set('favorites', [...favorites].join(','));
        if (force) params.set('refresh', 'true');
        try {
            const response = await fetch(`${endpoint}?${params}`, {signal: controller.signal, cache: 'no-store', headers: {Accept: 'application/json'}});
            const data = await response.json();
            if (request !== sequence) return;
            if (!response.ok) throw new Error(data.detail || `Could not load ${members}.`);
            const enabled = data.automatic_shoutouts_enabled === true;
            if (enabled !== shoutoutsEnabled) {
                closeFavoriteConfirmation(); shoutoutsEnabled = enabled; sizedWidth = 0;
                rowsSignature = ''; rowObserver.disconnect(); avatarObserver.disconnect(); rendered.clear(); body.replaceChildren();
                root.querySelector('[data-followers-shoutout-filter]').hidden = !enabled;
                if (!enabled) form.elements.automatic_shoutouts.checked = false;
                syncRoleCount(); buildColumns(); syncSortHeaders();
            }
            for (const item of data.rows) {
                if (shoutoutsSavedDuringLoad.has(item.user_id)) item.automatic_shoutout = shoutoutsSavedDuringLoad.get(item.user_id);
            }
            if (!data.loading && page !== data.page) {
                page = data.page;
                writeLocation(true);
            }
            render(data.rows);
            status.textContent = data.loading ? data.total > 0 && data.loaded >= data.total ? 'Loading channel details…' : `Loading ${members}… ${number(data.loaded)} of ${number(data.total)}` : `${number(data.count)} matching ${members} · ${number(data.total)} total`;
            warning.textContent = [data.error, ...(data.warnings || [])].filter(Boolean).join(' '); warning.hidden = !warning.textContent;
            root.querySelector('[data-followers-page]').textContent = `Page ${data.page} of ${data.pages}`;
            prev.disabled = data.page <= 1 || page !== data.page;
            next.disabled = data.page >= data.pages || page !== data.page;
            timer = setTimeout(() => { if (!document.hidden) load(); }, data.loading ? 1500 : 30000);
        } catch (error) {
            if (error.name === 'AbortError' || request !== sequence) return;
            status.textContent = 'Unable to update the follower list.'; warning.textContent = error.message; warning.hidden = false;
            timer = setTimeout(() => { if (!document.hidden) load(); }, 30000);
        } finally { if (request === sequence) { refresh.disabled = false; root.removeAttribute('aria-busy'); } }
    }
    function closeAllStats() {
        expanded.clear();
        for (const {row, details} of rendered.values()) {
            details.querySelector('.follower-detail-content')?.getAnimations().forEach(animation => {
                animation.onfinish = null; animation.cancel();
            });
            details.hidden = true;
            row.querySelector('.follower-expand').setAttribute('aria-expanded', 'false');
        }
        rebuildOffsets(); scheduleRender();
    }
    form.addEventListener('submit', event => event.preventDefault());
    table.tHead.addEventListener('click', event => {
        const button = event.target.closest('[data-followers-sort]');
        if (!button || switchingColumns) return;
        closeAllStats();
        clearTimeout(debounce);
        const sort = button.dataset.followersSort;
        form.elements.direction.value = form.elements.sort.value === sort
            ? form.elements.direction.value === 'asc' ? 'desc' : 'asc'
            : sort === 'name' ? 'asc' : 'desc';
        form.elements.sort.value = sort; page = 1; writeLocation(); load();
    });
    function resetPage() {
        if (page === 1) return;
        page = 1;
        writeLocation();
    }
    form.addEventListener('change', event => { if (event.target === form.elements.search) return; closeAllStats(); clearTimeout(debounce); resetPage(); load(); });
    form.elements.page_size.addEventListener('change', () => { closeAllStats(); clearTimeout(debounce); page = 1; writeLocation(); load(); });
    form.elements.search.addEventListener('input', () => { closeAllStats(); clearTimeout(debounce); clearTimeout(timer); controller?.abort(); sequence++; resetPage(); debounce = setTimeout(() => load(), 250); });
    prev.addEventListener('click', () => { page--; writeLocation(); load(); });
    next.addEventListener('click', () => { page++; writeLocation(); load(); });
    function loadWithFavorites(force = false) {
        const favoritesRequired = form.elements.raid_favorites.checked || form.elements.sort.value === 'raid_favorite';
        if (favoritesRequired) refreshFavorites(false).then(() => { if (!stopped) load(force); });
        else {
            load(force);
            refreshFavorites();
        }
    }
    refresh.addEventListener('click', () => loadWithFavorites(true));
    function refreshVisibleFollowers() {
        if (!document.hidden && !stopped) loadWithFavorites();
    }
    document.addEventListener('visibilitychange', refreshVisibleFollowers);
    window.addEventListener('scroll', scheduleRender, {passive: true});
    window.addEventListener('resize', scheduleRender);
    const panelObserver = new ResizeObserver(() => { sizeColumns(); scheduleRender(); }); panelObserver.observe(panel);
    function updateFavorites(next, reload = true) {
        if (next.size === favorites.size && [...next].every(id => favorites.has(id))) return;
        const previous = favorites;
        favorites = next;
        closeFavoriteConfirmation();
        if (form.elements.raid_favorites.checked || form.elements.sort.value === 'raid_favorite') { if (reload) load(); return; }
        for (const {favorite, userId} of rendered.values()) {
            const selected = favorites.has(userId);
            if (selected === previous.has(userId)) continue;
            favorite.textContent = selected ? '★' : '☆';
            favorite.setAttribute('aria-pressed', String(selected));
        }
    }
    function showFavoriteError(error) {
        warning.textContent = error.message;
        warning.hidden = false;
    }
    async function refreshFavorites(reload = true) {
        if (!favoriteSync) return;
        try {
            const saved = await favoriteSync.refresh(error => { if (!stopped) showFavoriteError(error); });
            if (!stopped) updateFavorites(new Set(saved), reload);
        } catch (error) { if (!stopped) showFavoriteError(error); }
    }
    async function saveFavorite(userId, removing) {
        if (favoriteSync) {
            try {
                const saved = await favoriteSync.set(userId, !removing);
                if (!stopped) updateFavorites(new Set(saved));
            } catch (error) { if (!stopped) showFavoriteError(error); }
            return;
        }
        const updated = new Set(favorites);
        if (removing) updated.delete(userId);
        else if (updated.size < 100) updated.add(userId);
        else { warning.textContent = 'You can save up to 100 raid favorites.'; warning.hidden = false; return; }
        try { localStorage.setItem(favoriteKey, JSON.stringify([...updated])); }
        catch (_) { warning.textContent = 'Raid favorites could not be saved in this browser.'; warning.hidden = false; return; }
        updateFavorites(updated);
    }
    async function saveShoutout(item, enabled) {
        if (shoutoutSaving.has(item.user_id)) return;
        shoutoutSaving.add(item.user_id); closeFavoriteConfirmation();
        const control = body.querySelector(`.follower-shoutout-action[data-user-id="${item.user_id}"] .follower-shoutout`);
        if (control) control.disabled = true;
        try {
            const response = await fetch(`${endpoint}/automatic-shoutout`, {method: 'POST', headers: {Accept: 'application/json'},
                body: new URLSearchParams({user_id: item.user_id, enabled: String(enabled), csrf_token: root.dataset.csrfToken})});
            const data = await response.json();
            if (!response.ok) throw new Error(data.detail || 'Automatic shoutouts could not be saved.');
            if (stopped) return;
            shoutoutsSavedDuringLoad.set(item.user_id, data.enabled);
            const index = rows.findIndex(row => row.user_id === item.user_id);
            if (index === -1) return;
            rows[index].automatic_shoutout = data.enabled;
            rowsSignature = renderDay + JSON.stringify(rows);
            const pair = rendered.get(index);
            if (pair) {
                const toggle = pair.row.querySelector('.follower-shoutout');
                toggle?.classList.toggle('live', data.enabled);
                toggle?.setAttribute('aria-checked', String(data.enabled));
                pair.signature = renderDay + JSON.stringify(rows[index]);
            }
        } catch (error) { if (!stopped) { warning.textContent = error.message; warning.hidden = false; } }
        finally {
            shoutoutSaving.delete(item.user_id);
            const current = body.querySelector(`.follower-shoutout-action[data-user-id="${item.user_id}"] .follower-shoutout`);
            if (current) current.disabled = false;
        }
    }
    body.addEventListener('click', event => {
        const row = event.target.closest('[data-follower-index]');
        if (!row || row.classList.contains('follower-details') || event.target.closest('a,input,select,textarea')) return;
        const index = Number(row.dataset.followerIndex), item = rows[index], pair = rendered.get(index);
        if (!pair || pair.row !== row) return;
        const button = event.target.closest('button');
        if (button?.matches('.follower-favorite,.follower-shoutout')) {
            const isShoutout = button.classList.contains('follower-shoutout');
            if (!(isShoutout ? item.automatic_shoutout : favorites.has(item.user_id))) {
                if (isShoutout) saveShoutout(item, true); else saveFavorite(item.user_id, false);
                return;
            }
            if (pendingFavorite === button.closest('.follower-favorite-action')) { closeFavoriteConfirmation(); return; }
            closeFavoriteConfirmation(); pendingFavorite = button.closest('.follower-favorite-action');
            const action = button.closest('.follower-favorite-action'), remove = action.querySelector('.follower-favorite-remove');
            action.classList.add('is-confirming'); remove.disabled = false; remove.tabIndex = 0;
        } else if (button?.classList.contains('follower-favorite-remove')) {
            if (pendingFavorite === button.closest('.follower-favorite-action')) {
                if (pendingFavorite.classList.contains('follower-shoutout-action')) saveShoutout(item, false);
                else saveFavorite(item.user_id, true);
            }
        } else if (!button || button.classList.contains('follower-expand')) {
            const open = !expanded.has(item.user_id), wasHidden = pair.details.hidden;
            if (open) ensureDetails(item, pair.details);
            const content = pair.details.querySelector('.follower-detail-content');
            const height = wasHidden ? 0 : content.getBoundingClientRect().height;
            const opacity = wasHidden ? 0 : Number(getComputedStyle(content).opacity);
            content.getAnimations().forEach(animation => animation.cancel());
            pair.details.hidden = false;
            if (open) expanded.add(item.user_id); else expanded.delete(item.user_id);
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) pair.details.hidden = !open;
            else {
                const animation = content.animate([{height: `${height}px`, opacity, overflow: 'clip'},
                    {height: `${open ? content.scrollHeight : 0}px`, opacity: open ? 1 : 0, overflow: 'clip'}],
                    {duration: 180, easing: 'ease-out', fill: 'forwards'});
                animation.onfinish = () => {
                    pair.details.hidden = !open;
                    animation.cancel();
                    rebuildOffsets(); scheduleRender();
                };
            }
            row.querySelector('.follower-expand').setAttribute('aria-expanded', String(open));
            rebuildOffsets(); scheduleRender();
        }
    });
    body.addEventListener('load', event => {
        if (event.target.matches('[data-follower-avatar]')) event.target.parentElement.classList.add('is-loaded');
    }, true);
    body.addEventListener('error', event => {
        if (event.target.matches('[data-follower-avatar]')) { event.target.parentElement.classList.remove('is-loaded'); event.target.removeAttribute('src'); }
    }, true);
    function syncFavoriteStorage(event) { if (event.key === favoriteKey || event.key === null) updateFavorites(readFavorites()); }
    if (!favoriteSync) window.addEventListener('storage', syncFavoriteStorage);
    const onFavoritesChanged = () => refreshFavorites();
    const unsubscribeFavorites = favoriteSync?.subscribe(onFavoritesChanged);
    window.addEventListener('focus', onFavoritesChanged);
    body.addEventListener('keydown', event => {
        if (event.key === 'Escape' && event.target.closest('.follower-favorite-action')) {
            event.preventDefault(); closeFavoriteConfirmation(); event.target.closest('.follower-favorite-action').querySelector('.follower-favorite,.follower-shoutout').focus(); return;
        }
        const lastControl = shoutoutsEnabled ? '.follower-shoutout' : '.follower-favorite';
        if (event.key !== 'Tab' || event.ctrlKey || event.altKey || event.metaKey || !event.target.matches(event.shiftKey ? '.follower-expand' : lastControl)) return;
        const index = Number(event.target.closest('[data-follower-index]').dataset.followerIndex) + (event.shiftKey ? -1 : 1);
        if (index < 0 || index >= rows.length || rendered.has(index)) return;
        event.preventDefault();
        window.scrollTo({top: window.scrollY + body.getBoundingClientRect().top + offsets[index] - 8, behavior: 'instant'});
        renderWindow(); rendered.get(index)?.row.querySelector(event.shiftKey ? lastControl : '.follower-expand').focus({preventScroll: true});
    });
    window.addEventListener('pagehide', () => {
        stopped = true;
        clearTimeout(timer); clearTimeout(debounce); clearTimeout(imageTimer); clearTimeout(snapTimer);
        cancelAnimationFrame(frame); cancelAnimationFrame(slideFrame);
        controller?.abort(); imageController?.abort();
        avatarObserver.disconnect(); rowObserver.disconnect(); panelObserver.disconnect();
        document.removeEventListener('pointerdown', closeRolesOutside);
        document.removeEventListener('pointerdown', closeFavoriteConfirmation);
        document.removeEventListener('pointerup', endColumnDrag); document.removeEventListener('pointercancel', endColumnDrag);
        window.removeEventListener('storage', syncFavoriteStorage);
        unsubscribeFavorites?.();
        window.removeEventListener('focus', onFavoritesChanged);
        document.removeEventListener('visibilitychange', refreshVisibleFollowers);
        window.removeEventListener('hashchange', onHashChange);
        window.removeEventListener('scroll', scheduleRender); window.removeEventListener('resize', scheduleRender);
    });
    restoreLocation(true); buildColumns(); loadWithFavorites();
})();
