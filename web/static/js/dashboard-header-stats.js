(() => {
    const container = document.querySelector("[data-dashboard-header-stats]");
    if (!container) return;
    const dashboard = container.closest(".channel-dashboard-layout, [data-stream-together-layout]") || document.querySelector("[data-dashboard-carousel]");
    if (!dashboard) return;
    const statsRow = container.closest(".dashboard-header-side");

    function updateDashboardStatsHeight() {
        if (statsRow) dashboard.style.setProperty("--dashboard-stats-height", `${statsRow.getBoundingClientRect().height}px`);
    }
    updateDashboardStatsHeight();
    if ("ResizeObserver" in window) {
        const observer = new ResizeObserver(updateDashboardStatsHeight);
        if (statsRow) observer.observe(statsRow);
    } else window.addEventListener("resize", updateDashboardStatsHeight);

    const storageKey = `ratsboombot:dashboard-stat-visibility:${container.dataset.channelId || "channel"}`;
    const refreshUrl = container.dataset.refreshUrl;
    const refreshInterval = 60000;
    const streamStatus = container.querySelector("[data-stream-status]");
    const streamStatusText = streamStatus?.querySelector("[data-stream-status-text]");
    const streamIndicator = streamStatus?.querySelector(".status-indicator");
    const stats = new Map(Array.from(container.querySelectorAll("[data-dashboard-stat]"), button => [
        button.dataset.dashboardStat, {
            button,
            value: button.querySelector("[data-dashboard-stat-value]"),
            label: button.querySelector("span")?.textContent.trim() || "Statistic"
        }
    ]));
    const viewers = stats.get("viewers");
    const viewerValue = viewers?.value;
    const pointsLost = document.querySelector("[data-dashboard-points-lost]");
    const pointsLostValue = pointsLost?.querySelector("[data-dashboard-stat-value]");
    const pointsLostCompact = pointsLost?.querySelector("[data-points-lost-compact]");
    const compactFormatter = new Intl.NumberFormat("en-US", {notation: "compact", maximumFractionDigits: 1});
    function updatePointsLost(displayValue, numericValue = Number(displayValue.replaceAll(",", ""))) {
        if (!pointsLostValue || !pointsLostCompact) return;
        if (pointsLostValue.textContent !== displayValue) pointsLostValue.textContent = displayValue;
        const compact = Number.isFinite(numericValue)
            ? compactFormatter.format(numericValue).toLowerCase() : displayValue;
        if (pointsLostCompact.dataset.pointsLostCompact !== compact) pointsLostCompact.dataset.pointsLostCompact = compact;
    }
    if (pointsLostValue) updatePointsLost(pointsLostValue.textContent.trim());
    let actualViewerCount = viewerValue?.textContent || "—";
    let actualStreamStatus = {
        isLive: streamStatus?.classList.contains("state-live") || false,
        startedAt: streamStatus?.dataset.startedAt || ""
    };
    let displayedStartMs = Date.parse(actualStreamStatus.startedAt);
    let previewActive = false;
    let hiddenStats = new Set();
    let refreshInProgress = false;
    const loadStatsOnOpen = container.dataset.loadStatsOnOpen !== undefined;
    let lastRefreshAt = loadStatsOnOpen ? 0 : Date.now();

    try {
        const stored = JSON.parse(window.localStorage.getItem(storageKey) || "[]");
        if (Array.isArray(stored)) hiddenStats = new Set(stored.filter(value => typeof value === "string"));
    } catch (_error) {
        hiddenStats = new Set();
    }

    function applyVisibility({button, value}, hidden) {
        if (value) value.hidden = hidden;
        button.classList.toggle("number-hidden", hidden);
        button.setAttribute("aria-pressed", String(hidden));
    }

    function updateStatTitle({button, value, label}) {
        button.title = `${label}: ${value?.textContent.trim() || "—"}`;
    }

    function formatUptime(startedAtMs) {
        const elapsed = Math.max(0, Math.floor((Date.now() - startedAtMs) / 1000));
        const hours = Math.floor(elapsed / 3600);
        const minutes = Math.floor((elapsed % 3600) / 60);
        const seconds = elapsed % 60;
        if (hours) return `${hours}h ${minutes}m`;
        if (minutes) return `${minutes}m ${seconds}s`;
        return `${seconds}s`;
    }

    function renderStreamStatus() {
        if (!streamStatusText) return;
        const isLive = streamStatus.classList.contains("state-live");
        const status = isLive ? "Online" : "Offline";
        const title = isLive && Number.isFinite(displayedStartMs) ? `Online · ${formatUptime(displayedStartMs)}` : status;
        const display = hiddenStats.has("stream_timer") ? status : title;
        if (streamStatusText.textContent !== display) streamStatusText.textContent = display;
        if (streamStatus.title !== title) streamStatus.title = title;
    }

    function renderStreamTimerPreference() {
        if (!streamStatus) return;
        const showTimer = !hiddenStats.has("stream_timer");
        streamStatus.setAttribute("aria-pressed", String(showTimer));
        streamStatus.setAttribute("aria-label", `${showTimer ? "Hide" : "Show"} online timer`);
        renderStreamStatus();
    }

    function applyStreamStatus(isLive, startedAt) {
        if (!streamStatus) return;
        if (streamStatus.classList.contains("state-live") !== isLive) {
            streamStatus.classList.toggle("state-live", isLive);
            streamStatus.classList.toggle("state-offline", !isLive);
            streamIndicator?.classList.toggle("online", isLive);
            streamIndicator?.classList.toggle("offline", !isLive);
        }
        if (streamStatus.dataset.startedAt !== startedAt) {
            streamStatus.dataset.startedAt = startedAt;
            displayedStartMs = Date.parse(startedAt);
        }
        renderStreamStatus();
    }

    // Browser-console preview only: no Twitch or server state is changed.
    window.dashboardLiveTest = {
        start(channelOrMinutes = 0, minutes = 0) {
            const testingChannel = typeof channelOrMinutes === "string";
            const login = testingChannel ? channelOrMinutes.replace(/^@/, "").trim().toLowerCase() : "";
            if (testingChannel && !/^[a-z0-9_]{1,25}$/.test(login)) {
                throw new TypeError("Enter a Twitch channel login, such as dashboardLiveTest.start('twitch').");
            }
            const elapsedMinutes = Number(testingChannel ? minutes : channelOrMinutes);
            if (!Number.isFinite(elapsedMinutes) || elapsedMinutes < 0) {
                throw new RangeError("Minutes must be a non-negative number.");
            }
            previewActive = true;
            applyStreamStatus(true, new Date(Date.now() - elapsedMinutes * 60000).toISOString());
            if (viewerValue) {
                viewerValue.textContent = (Math.floor(Math.random() * 500) + 1).toLocaleString();
                updateStatTitle(viewers);
            }
            if (testingChannel) window.dispatchEvent(new CustomEvent("dashboard-stream-test-start", {detail: {channel: login}}));
        },
        stop() {
            previewActive = false;
            applyStreamStatus(actualStreamStatus.isLive, actualStreamStatus.startedAt);
            if (viewerValue) {
                viewerValue.textContent = actualViewerCount;
                updateStatTitle(viewers);
            }
            window.dispatchEvent(new CustomEvent("dashboard-stream-test-stop", {detail: {isLive: actualStreamStatus.isLive}}));
            void refreshStats();
        }
    };

    function saveVisibility() {
        try {
            window.localStorage.setItem(storageKey, JSON.stringify(Array.from(hiddenStats)));
        } catch (_error) {
            // Keep the current choice for this page when storage is unavailable.
        }
    }

    streamStatus?.addEventListener("click", () => {
        if (hiddenStats.has("stream_timer")) hiddenStats.delete("stream_timer");
        else hiddenStats.add("stream_timer");
        renderStreamTimerPreference();
        saveVisibility();
    });

    stats.forEach((stat, key) => {
        applyVisibility(stat, hiddenStats.has(key));
        updateStatTitle(stat);
        stat.button.addEventListener("click", () => {
            if (hiddenStats.has(key)) hiddenStats.delete(key);
            else hiddenStats.add(key);
            applyVisibility(stat, hiddenStats.has(key));
            saveVisibility();
        });
    });

    async function refreshStats() {
        if (!refreshUrl || refreshInProgress || document.hidden) return;
        refreshInProgress = true;
        try {
            const response = await fetch(refreshUrl, {headers: {Accept: "application/json"}, cache: "no-store"});
            if (!response.ok) return;
            const payload = await response.json();
            (Array.isArray(payload.stats) ? payload.stats : []).forEach(stat => {
                const displayValue = String(stat.display_value ?? "—");
                if (stat.key === "points_lost") {
                    updatePointsLost(displayValue, stat.value);
                    return;
                }
                const target = stats.get(stat.key);
                const value = target?.value;
                if (stat.key === "viewers") actualViewerCount = displayValue;
                if (value && value.textContent !== displayValue && !(previewActive && stat.key === "viewers")) {
                    value.textContent = displayValue;
                    updateStatTitle(target);
                }
            });
            if (streamStatus && typeof payload.is_live === "boolean") {
                const liveChanged = actualStreamStatus.isLive !== payload.is_live;
                actualStreamStatus = {isLive: payload.is_live, startedAt: payload.started_at || ""};
                if (!previewActive) applyStreamStatus(actualStreamStatus.isLive, actualStreamStatus.startedAt);
                if (liveChanged) window.dispatchEvent(new CustomEvent("dashboard-stream-live-changed", {detail: {isLive: actualStreamStatus.isLive}}));
            }
            lastRefreshAt = Date.now();
        } catch (_error) {
            // Leave the last successful values visible until Twitch is reachable again.
        } finally {
            refreshInProgress = false;
        }
    }

    window.setInterval(refreshStats, refreshInterval);
    if (loadStatsOnOpen) void refreshStats();
    renderStreamTimerPreference();
    if (streamStatusText) window.setInterval(() => {
        if (!document.hidden && streamStatus.classList.contains("state-live")) renderStreamStatus();
    }, 1000);
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) return;
        renderStreamStatus();
        if (Date.now() - lastRefreshAt >= refreshInterval) refreshStats();
    });
})();
