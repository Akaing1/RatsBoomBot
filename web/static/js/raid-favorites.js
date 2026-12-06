(() => {
    const changed = 'raid-favorites-changed';
    window.createRaidFavorites = (channelId, csrfToken) => {
        const legacyKey = `ratsboombot:raid-favorites:${channelId}`;
        const changeKey = `${legacyKey}:changed`;
        let queue = Promise.resolve();
        let pendingRefresh;

        async function request(payload) {
            const response = await fetch('/channel/api/raid-favorites', {
                cache: 'no-store',
                ...(payload && {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken},
                    body: JSON.stringify({channelId, ...payload})})
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.detail || 'Raid favorites could not be synced.');
            return data.favorites;
        }
        function enqueue(task) {
            const result = queue.then(task);
            queue = result.catch(() => {});
            return result;
        }
        function legacyFavorites() {
            try {
                const saved = JSON.parse(localStorage.getItem(legacyKey) || '[]');
                if (Array.isArray(saved)) return [...new Set(saved.filter(id => typeof id === 'string' && /^\d{1,25}$/.test(id)))].slice(0, 100);
            } catch (_) { /* Browser storage may be unavailable. */ }
            return [];
        }
        async function migrate() {
            const legacy = legacyFavorites();
            if (!legacy.length) return null;
            const favorites = await request({legacy});
            try { localStorage.removeItem(legacyKey); } catch (_) {}
            notify();
            return favorites;
        }
        function notify() {
            try { localStorage.setItem(changeKey, String(Date.now())); } catch (_) {}
        }
        return {
            hasLegacy: () => legacyFavorites().length > 0,
            migrate: () => enqueue(migrate),
            refresh(onMigrationError) {
                if (pendingRefresh) return pendingRefresh;
                const result = enqueue(async () => {
                    try {
                        const migrated = await migrate();
                        if (migrated) return migrated;
                    } catch (error) {
                        if (!onMigrationError) throw error;
                        onMigrationError(error);
                    }
                    return request();
                }).finally(() => { if (pendingRefresh === result) pendingRefresh = null; });
                pendingRefresh = result;
                return result;
            },
            set(userId, saved) {
                pendingRefresh = null;
                return enqueue(async () => {
                    const favorites = await request({userId, saved});
                    notify();
                    return favorites;
                });
            },
            notifyImport() {
                notify();
                window.dispatchEvent(new Event(changed));
            },
            subscribe(listener) {
                window.addEventListener(changed, listener);
                function onStorage(event) { if (event.key === changeKey) listener(); }
                window.addEventListener('storage', onStorage);
                return () => {
                    window.removeEventListener('storage', onStorage);
                    window.removeEventListener(changed, listener);
                };
            }
        };
    };
})();
