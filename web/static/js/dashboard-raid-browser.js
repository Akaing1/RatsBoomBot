(() => {
    const dialog = document.querySelector("[data-raid-browser]");
    const opener = document.querySelector("[data-raid-browser-open]");
    if (!dialog || !opener) return;
    const search = dialog.querySelector("[data-raid-browser-search]");
    const filtersToggle = dialog.querySelector("[data-raid-filters-toggle]");
    const mobileLayout = () => window.innerWidth <= 750;
    let filtersOpen = false;
    let pendingFilters = false;
    function positionFilters() {
        if (filtersOpen && filtersToggle) dialog.style.setProperty("--raid-filter-top",
            `${filtersToggle.getBoundingClientRect().bottom - dialog.getBoundingClientRect().top + 8}px`);
    }
    function setFiltersOpen(open) {
        filtersOpen = open;
        dialog.classList.toggle("is-filters-open", open);
        filtersToggle?.setAttribute("aria-expanded", String(open));
        if (open) positionFilters();
        else { closeCategoryPicker(); closeTagDropdown(); }
    }
    function updateFilters() {
        if (mobileLayout()) { pendingFilters = true; return; }
        pendingFilters = false;
        load();
    }
    filtersToggle?.addEventListener("click", () => setFiltersOpen(!filtersOpen));
    window.addEventListener("resize", () => {
        schedulePreviewLayout();
        applyView();
        applySize();
        scheduleRender();
        if (mobileLayout()) { positionFilters(); return; }
        setFiltersOpen(false);
        if (pendingFilters && dialog.open) { pendingFilters = false; load(); }
    });
    const input = search.querySelector("input");
    const results = dialog.querySelector("[data-raid-browser-results]");
    const status = dialog.querySelector("[data-raid-browser-status]");
    const channelPreview = document.querySelector("[data-raid-preview]");
    const previewVideo = channelPreview?.querySelector("[data-raid-preview-video]");
    const previewChat = channelPreview?.querySelector("[data-raid-preview-chat]");
    const previewRaid = channelPreview?.querySelector("[data-raid-preview-raid]");
    const previewStatus = channelPreview?.querySelector("[data-raid-preview-status]");
    const previewFavorite = channelPreview?.querySelector("[data-raid-preview-favorite]");
    const favoriteIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2 3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/></svg>';
    const previewMenu = channelPreview?.querySelector("[data-raid-preview-menu]");
    let previewDetailsController = null;
    let previewSource = null;
    let previewLinkController = null, previewLinkLogin = "";
    let previewChatController = null;
    let previewPlayerController = null;
    const previewMain = channelPreview?.querySelector("[data-raid-preview-main]");
    const previewDetails = channelPreview?.querySelector("[data-raid-preview-details]");
    const previewFooter = channelPreview?.querySelector("[data-raid-preview-footer]");
    let previewLayoutFrame = 0;
    function fitPreviewWidth() {
        previewLayoutFrame = 0;
        if (!channelPreview?.open || mobileLayout() || !previewMain || !previewDetails) return;
        const details = previewDetails.getBoundingClientRect();
        const height = previewMain.clientHeight - (details.bottom - details.top);
        const rect = channelPreview.getBoundingClientRect();
        const chromeWidth = rect.right - rect.left - previewMain.clientWidth;
        if (height <= 0 || previewMain.clientWidth <= 0 || chromeWidth < 0) return;
        const width = Math.min(window.innerWidth - 48, Math.max(Math.ceil(300 * 16 / 9) + chromeWidth, Math.floor(height * 16 / 9 + chromeWidth)));
        channelPreview.style.setProperty("--raid-preview-width", `${width}px`);
    }
    function schedulePreviewLayout() {
        if (!previewLayoutFrame && channelPreview?.open) previewLayoutFrame = requestAnimationFrame(fitPreviewWidth);
    }
    if (channelPreview) {
        const observer = new ResizeObserver(schedulePreviewLayout);
        for (const element of [channelPreview, previewMain, previewDetails, previewFooter]) if (element) observer.observe(element);
    }
    function copyPreviewBadge(source) {
        if (!source) return null;
        const copy = source.cloneNode?.(true) || document.createElement("span");
        if (!source.cloneNode) { copy.className = source.className || ""; copy.textContent = source.textContent; }
        copy.classList.remove("raid-browser-tag-overflowed");
        return copy;
    }
    function refreshPreviewFavorite() {
        if (!previewSource || !previewFavorite) return;
        const pinned = favorites.has(previewSource.channel.id);
        previewFavorite.innerHTML = favoriteIcon;
        previewFavorite.title = pinned ? "Unfavorite" : "Favorite";
        previewFavorite.setAttribute("aria-label", previewFavorite.title);
        previewFavorite.setAttribute("aria-pressed", String(pinned));
    }
    async function loadPreviewFollowers(channel, badge) {
        previewDetailsController?.abort();
        const url = channelPreview.dataset.detailsUrl;
        if (!url) { badge.textContent = "Followers unavailable"; return; }
        const request = new AbortController(); previewDetailsController = request;
        const query = new URL(url, window.location.origin); query.searchParams.set("target_id", channel.id);
        badge.textContent = "Followers…";
        try {
            const response = await fetch(query, {signal: request.signal, cache: "no-store", headers: {Accept: "application/json"}});
            const payload = await response.json();
            if (request.signal.aborted || previewDetailsController !== request || previewSource?.channel.id !== channel.id) return;
            const count = payload.follower_count;
            badge.textContent = response.ok && Number.isInteger(count) && count >= 0
                ? `${count.toLocaleString()} followers` : "Followers unavailable";
        } catch (_) {
            if (!request.signal.aborted && previewDetailsController === request) badge.textContent = "Followers unavailable";
        }
    }
    function openChannelPreview(channel, source, raidButton, sourceCard) {
        if (!channelPreview || !dialog.open || !/^[A-Za-z0-9_]{1,25}$/.test(channel.login)) return;
        previewLinkController?.abort(); previewLinkController = null; previewLinkLogin = "";
        const hash = `${raidBrowserHash}?channel=${channel.login.toLowerCase()}`;
        if (window.location.hash !== hash) window.history.pushState(null, "", hash);
        previewSource = {source, raidButton, channel, sourceCard, isSelf: Boolean(channel.is_self)};
        const display = channel.display_name || channel.login;
        const identity = channelPreview.querySelector("[data-raid-preview-identity]");
        identity.replaceChildren();
        for (const selector of [".raid-browser-language", ".raid-browser-follow-badge"]) {
            const badge = copyPreviewBadge(sourceCard.querySelector(selector));
            if (badge) identity.append(badge);
        }
        if (/^https:\/\/static-cdn\.jtvnw\.net\//.test(channel.profile_image_url || "")) {
            const avatar = document.createElement("img"); avatar.src = channel.profile_image_url; avatar.alt = "";
            avatar.width = 40; avatar.height = 40; identity.append(avatar);
        }
        const link = document.createElement("a"); link.textContent = display;
        link.href = `https://www.twitch.tv/${encodeURIComponent(channel.login)}`;
        link.target = "_blank"; link.rel = "noopener noreferrer"; link.title = "Open channel"; identity.append(link);
        const verified = copyPreviewBadge(sourceCard.querySelector(".raid-browser-verified"));
        if (verified) identity.append(verified);
        const followers = document.createElement("span"); followers.className = "raid-preview-followers";
        identity.append(followers);
        channelPreview.querySelector("[data-raid-preview-stream-title]").textContent = channel.title || "";
        channelPreview.querySelector("[data-raid-preview-stream-title]").title = channel.title || "";
        channelPreview.querySelector("[data-raid-preview-meta]").textContent = channel.category || "No category";
        channelPreview.querySelector("[data-raid-preview-meta]").title = channelPreview.querySelector("[data-raid-preview-meta]").textContent;
        channelPreview.querySelector("[data-raid-preview-description]").textContent = channel.description || "";
        channelPreview.querySelector("[data-raid-preview-description]").title = channel.description || "";
        const badges = channelPreview.querySelector("[data-raid-preview-badges]"); badges.replaceChildren();
        const events = channelPreview.querySelector("[data-raid-preview-events]"); events.replaceChildren();
        for (const label of channel.events || []) {
            const badge = document.createElement("span"); badge.textContent = label; badge.title = label; events.append(badge);
        }
        const viewers = document.createElement("span"); viewers.className = "raid-preview-viewers";
        viewers.textContent = `${Math.max(0, Number(channel.viewers) || 0).toLocaleString()} viewers`; badges.append(viewers);
        const startedAt = Date.parse(channel.started_at);
        previewLiveTime = Number.isFinite(startedAt) ? createLiveTime("raid-preview-live-time", startedAt) : null;
        if (previewLiveTime) badges.append(previewLiveTime);
        const teams = channelPreview.querySelector("[data-raid-preview-teams]"); teams.replaceChildren();
        for (const label of channel.teams || []) {
            const badge = document.createElement("span"); badge.textContent = label; badge.title = label; teams.append(badge);
        }
        const tags = channelPreview.querySelector("[data-raid-preview-tags]"); tags.replaceChildren();
        for (const tag of sourceCard.querySelector(".raid-browser-tags")?.children || []) tags.append(copyPreviewBadge(tag));
        tags.title = [...tags.children].map(tag => tag.textContent).join(" · ");
        previewPlayerController?.destroy(); previewPlayerController = null;
        previewVideo.replaceChildren();
        if (!window.createRaidPreviewPlayer) {
            const playerUrl = new URL("https://player.twitch.tv/");
            playerUrl.search = new URLSearchParams({channel: channel.login,
                parent: new URL(window.location.origin).hostname, autoplay: "true", muted: "true"}).toString();
            const player = document.createElement("iframe"); player.src = playerUrl.href;
            player.title = `${display} stream`; player.allow = "autoplay; fullscreen";
            previewVideo.append(player);
        }
        previewChatController?.destroy();
        previewChatController = window.createRaidPreviewChat?.(previewChat, channel, dialog.dataset.csrfToken || "");
        previewRaid.disabled = startingRaid || Boolean(channel.is_self);
        previewStatus.textContent = "";
        previewStatus.classList.remove("error");
        if (previewMenu) previewMenu.open = false;
        refreshPreviewFavorite();
        if (!channelPreview.open) channelPreview.showModal();
        fitPreviewWidth();
        if (window.createRaidPreviewPlayer) {
            const blockedMessage = "Autoplay was blocked. Press Play in the video.";
            previewPlayerController = window.createRaidPreviewPlayer(previewVideo, channel.login, message => {
                if (!channelPreview.open) return;
                if (!previewStatus.textContent || previewStatus.textContent === blockedMessage) previewStatus.textContent = message;
            });
        }
        loadPreviewFollowers(channel, followers);
    }
    channelPreview?.querySelector("[data-raid-preview-back]").addEventListener("click", () => channelPreview.close());
    channelPreview?.querySelector("[data-raid-preview-close]").addEventListener("click", () => channelPreview.close());
    previewRaid?.addEventListener("click", () => previewSource?.raidButton.click());
    previewFavorite?.addEventListener("click", () => {
        previewSource?.sourceCard.querySelector(".raid-browser-pin")?.click(); refreshPreviewFavorite();
    });
    channelPreview?.querySelector("[data-raid-preview-block]").addEventListener("click", () => {
        const id = previewSource?.channel.id;
        if (previewMenu) previewMenu.open = false;
        if (id) blacklistChannel(id);
    });
    channelPreview?.addEventListener("pointerdown", event => {
        recordBackdropPress(channelPreview, event);
        if (previewMenu && !previewMenu.contains(event.target)) previewMenu.open = false;
    });
    channelPreview?.addEventListener("click", event => dismissOnBackdropClick(channelPreview, event));
    channelPreview?.addEventListener("pointercancel", () => backdropPresses.delete(channelPreview));
    channelPreview?.addEventListener("close", () => {
        if (dialog.open && raidBrowserRoute()?.channel === previewSource?.channel.login.toLowerCase()) {
            window.history.replaceState(null, "", raidBrowserHash);
        }
        backdropPresses.delete(channelPreview);
        previewDetailsController?.abort(); previewDetailsController = null;
        cancelAnimationFrame(previewLayoutFrame); previewLayoutFrame = 0;
        if (previewMenu) previewMenu.open = false;
        previewChatController?.destroy(); previewChatController = null;
        previewPlayerController?.destroy(); previewPlayerController = null;
        // Removing the player stops playback; the chat controller closes its stream.
        previewVideo.replaceChildren(); previewChat.replaceChildren();
        if (dialog.open) (previewSource?.source.isConnected ? previewSource.source : results).focus({preventScroll: true});
        previewSource = null;
    });
    let showMatchValues = false;
    const collapsedMatchCards = new Set();
    window.dashboardRaidDebug = {
        matches(enabled = !showMatchValues) {
            showMatchValues = Boolean(enabled);
            dialog.classList.toggle("show-match-values", showMatchValues);
            return showMatchValues;
        },
    };
    const tagOptions = dialog.querySelector("#raid-browser-tag-options");
    const tagSearch = search.querySelector("[data-raid-tag-search]");
    const tagLimit = search.querySelector("[data-raid-tag-limit]");
    const tagMatchToggle = search.querySelector("[data-raid-tag-match]");
    function syncTagMatch() {
        const all = search.querySelector('[name="tag_match"]')?.value !== "any";
        if (!tagMatchToggle) return;
        tagMatchToggle.querySelector(".queue-state-current").textContent = all ? "All" : "Any";
        tagMatchToggle.querySelector(".queue-state-alternate").textContent = all ? "Any" : "All";
        tagMatchToggle.classList.toggle("live", all);
        tagMatchToggle.setAttribute("aria-pressed", String(all));
    }
    syncTagMatch();
    tagMatchToggle?.addEventListener("click", () => {
        const field = search.querySelector('[name="tag_match"]');
        field.value = field.value === "all" ? "any" : "all";
        syncTagMatch();
        if (search.querySelector('[name="tags"]')?.value.trim()) updateFilters();
    });
    const selectedTags = dialog.querySelector("[data-raid-selected-tags]");
    const categorySearch = search.querySelector("[data-raid-category-search]");
    const categoryOptions = dialog.querySelector("#raid-browser-category-options");
    const backdropPresses = new WeakMap();
    function isOutsidePopup(popup, event) {
        if (event.target !== popup) return false;
        const rect = popup.getBoundingClientRect();
        return event.clientX < rect.left || event.clientX > rect.right
            || event.clientY < rect.top || event.clientY > rect.bottom;
    }
    function recordBackdropPress(popup, event) {
        backdropPresses.set(popup, event.isPrimary !== false
            && (event.button === undefined || event.button === 0) && isOutsidePopup(popup, event));
    }
    function dismissOnBackdropClick(popup, event) {
        const pressedOutside = backdropPresses.get(popup);
        backdropPresses.delete(popup);
        if (pressedOutside && isOutsidePopup(popup, event)) popup.close();
    }
    let categoryTimer = null, categoryController = null;
    let categoryKeyboardFocus = false;
    let categoryExpanded = false;
    let defaultCategoryResults = null;
    function focusCategoryInput() {
        categoryKeyboardFocus = true;
        categorySearch?.focus({preventScroll: true});
        categoryKeyboardFocus = false;
    }
    function closeCategoryPicker() {
        clearTimeout(categoryTimer);
        categoryController?.abort();
        categoryExpanded = false;
        defaultCategoryResults = null;
        categoryOptions?.hidePopover?.();
        if (categoryOptions) {
            categoryOptions.hidden = true;
            categoryOptions.inert = false;
        }
        categorySearch?.setAttribute("aria-expanded", "false");
    }
    async function searchCategories() {
        if (!categorySearch || !categoryOptions || !dialog.open) return;
        clearTimeout(categoryTimer);
        categoryController?.abort();
        const request = new AbortController(); categoryController = request;
        const query = categorySearch.value.trim();
        if (!query) categoryExpanded = false;
        const url = new URL("/channel/api/games", window.location.origin);
        url.searchParams.set("query", query);
        const opening = categoryOptions.hidden;
        categoryOptions.hidden = false;
        categoryOptions.inert = true;
        categorySearch.setAttribute("aria-expanded", "true");
        const rect = categorySearch.getBoundingClientRect();
        categoryOptions.style.left = `${rect.left}px`;
        categoryOptions.style.width = `${rect.right - rect.left}px`;
        categoryOptions.style.top = `${rect.bottom + 4}px`;
        categoryOptions.style.maxHeight = `${Math.max(60, Math.min(280, (window.innerHeight || 768) - rect.bottom - 12))}px`;
        function showMessage(text) {
            const note = document.createElement("span");
            note.textContent = text;
            categoryOptions.replaceChildren(note);
        }
        if (opening) {
            showMessage("Loading categories...");
            categoryOptions.showPopover?.();
        }
        function render(games, more, scrollTop = 0) {
            categoryOptions.replaceChildren();
            const visibleGames = categoryExpanded ? [...games, ...more] : games;
            for (const game of visibleGames) {
                const button = document.createElement("button"); button.type = "button";
                button.setAttribute("data-hover-pointer-only", "");
                if (/^https:\/\/static-cdn\.jtvnw\.net\//.test(game.box_art_url || "")) {
                    const image = document.createElement("img"); image.alt = "";
                    if (window.categoryArtwork) window.categoryArtwork.set(image, game.box_art_url, 24);
                    else image.src = game.box_art_url;
                    button.append(image);
                }
                const name = document.createElement("span"); name.textContent = game.name; button.append(name);
                button.addEventListener("mousedown", event => event.preventDefault());
                button.addEventListener("click", () => {
                    if (categoryOptions.inert) return;
                    search.querySelector('[name="category_id"]').value = String(game.id); categorySearch.value = game.name;
                    closeCategoryPicker(); updateFilters();
                });
                categoryOptions.append(button);
            }
            if (more.length) {
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = categoryExpanded ? "Fewer results" : "More results";
                button.setAttribute("aria-expanded", String(categoryExpanded));
                button.setAttribute("data-hover-pointer-only", "");
                button.addEventListener("mousedown", event => event.preventDefault());
                button.addEventListener("click", () => {
                    if (categoryOptions.inert) return;
                    categoryExpanded = !categoryExpanded;
                    render(games, more, categoryOptions.scrollTop);
                });
                categoryOptions.append(button);
            }
            if (!visibleGames.length && !more.length) showMessage("No categories found.");
            categoryOptions.scrollTop = scrollTop;
        }
        try {
            if (!query && defaultCategoryResults) {
                render(defaultCategoryResults.games || [], defaultCategoryResults.more_games || []);
                return;
            }
            const response = await fetch(url, {signal: request.signal, cache: "no-store", headers: {Accept: "application/json"}});
            const payload = await response.json();
            if (request.signal.aborted || !dialog.open || categorySearch.value.trim() !== query) return;
            if (!response.ok) throw new Error(payload.detail || "Categories could not be loaded.");
            if (!query) defaultCategoryResults = payload;
            render(payload.games || [], payload.more_games || []);
        } catch (error) {
            if (!request.signal.aborted) showMessage(error.message);
        } finally {
            if (!request.signal.aborted) categoryOptions.inert = false;
        }
    }
    categorySearch?.addEventListener("focus", () => { if (!categoryKeyboardFocus) searchCategories(); });
    categorySearch?.addEventListener("blur", event => { if (!categoryOptions?.contains(event.relatedTarget)) closeCategoryPicker(); });
    categorySearch?.addEventListener("keydown", event => {
        if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeCategoryPicker(); }
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (categoryOptions?.inert) return;
            const options = [...categoryOptions?.children || []].filter(option => option.tagName.toLowerCase() === "button");
            const option = event.key === "ArrowUp" ? options.at(-1) : options[0];
            option?.focus(); option?.scrollIntoView?.({block: "nearest"});
        }
        if (event.key === "Enter") {
            event.preventDefault();
            if (categoryOptions && !categoryOptions.hidden && !categoryOptions.inert) categoryOptions.querySelector("button")?.click();
        }
    });
    categoryOptions?.addEventListener("keydown", event => {
        const options = [...categoryOptions.children].filter(option => option.tagName.toLowerCase() === "button");
        const index = options.indexOf(event.target);
        if (index < 0) return;
        if (event.key === "Escape") {
            event.preventDefault(); event.stopPropagation();
            focusCategoryInput(); closeCategoryPicker(); return;
        }
        if (event.key === "Enter" || event.key === " ") {
            event.preventDefault(); event.target.click();
            if (categoryOptions.hidden) focusCategoryInput();
            else categoryOptions.children[index]?.focus();
            return;
        }
        if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        if (event.key === "ArrowUp" && index === 0) { focusCategoryInput(); return; }
        const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
            : Math.max(0, Math.min(options.length - 1, index + (event.key === "ArrowDown" ? 1 : -1)));
        options[next].focus(); options[next].scrollIntoView?.({block: "nearest"});
    });
    categoryOptions?.addEventListener("focusout", event => {
        if (event.relatedTarget !== categorySearch && !categoryOptions.contains(event.relatedTarget)) closeCategoryPicker();
    });
    const availableTags = new Map([["vtuber", "VTuber"]]);
    let channelTags = new Set();
    let sortedTags = null;
    const suggestionButtons = new Map();
    const selectedTagButtons = new Map();
    let tagDropdownOpen = false;
    function rememberTag(tag) {
        const key = tag.toLowerCase();
        if (availableTags.get(key) === tag) return;
        availableTags.set(key, tag);
        sortedTags = null;
    }
    function closeTagDropdown() {
        tagDropdownOpen = false;
        tagOptions?.hidePopover?.();
        if (tagOptions) tagOptions.hidden = true;
        tagSearch?.setAttribute("aria-expanded", "false");
    }
    function addTypedTag() {
        const tag = (tagSearch?.value || "").trim();
        if (!tag || Array.from(tag).length > 25) return;
        const field = search.querySelector('[name="tags"]');
        const selected = field.value.split(",").map(value => value.trim()).filter(Boolean);
        if (!selected.some(value => value.toLowerCase() === tag.toLowerCase())) {
            if (selected.length >= 10 || [...selected, tag].join(", ").length > 250) return;
            field.value = [...selected, tag].join(", ");
            rememberTag(tag);
        }
        tagSearch.value = "";
        renderTags();
        updateFilters();
    }
    function syncTagButtons(container, buttons, entries, field, added) {
        if (!container) return;
        const wanted = new Set(entries.map(([key]) => key));
        for (const [key, button] of buttons) {
            if (wanted.has(key)) continue;
            button.remove();
            buttons.delete(key);
        }
        entries.forEach(([key, tag], index) => {
            let button = buttons.get(key);
            const caption = added ? `${tag} ×` : tag;
            if (button && button.textContent !== caption) {
                button.remove();
                button = null;
            }
            if (!button) {
                button = document.createElement("button");
                button.type = "button";
                button.textContent = caption;
                button.setAttribute("aria-label", `${added ? "Remove" : "Add"} ${tag}`);
                if (!added) {
                    button.setAttribute("data-hover-pointer-only", "");
                    button.addEventListener("mousedown", event => event.preventDefault());
                }
                button.addEventListener("click", () => {
                    const values = field.value.split(",").map(value => value.trim()).filter(Boolean);
                    if (!added && values.some(value => value.toLowerCase() === key)) return;
                    const next = added ? values.filter(value => value.toLowerCase() !== key) : [...values, tag];
                    if (next.join(", ").length > 250 || next.length > 10) return;
                    field.value = next.join(", ");
                    if (tagSearch && !added) tagSearch.value = "";
                    renderTags();
                    updateFilters();
                });
                buttons.set(key, button);
            }
            const slot = container.children[index];
            if (slot !== button) container.insertBefore(button, slot || null);
        });
    }
    function renderTags() {
        if (tagLimit) tagLimit.hidden = (tagSearch?.value || "").length < 25;
        if (!tagOptions) return;
        const field = search.querySelector('[name="tags"]');
        const selected = new Set(field.value.split(",").map(tag => tag.trim().toLowerCase()).filter(Boolean));
        for (const tag of field.value.split(",").map(value => value.trim()).filter(Boolean)) {
            if (!availableTags.has(tag.toLowerCase())) rememberTag(tag);
        }
        sortedTags ||= [...availableTags].sort(([a, aLabel], [b, bLabel]) => (a !== "vtuber") - (b !== "vtuber")
            || Number(channelTags.has(b)) - Number(channelTags.has(a)) || aLabel.localeCompare(bLabel));
        const query = (tagSearch?.value || "").trim().toLowerCase();
        const suggestions = sortedTags.filter(([key]) => !selected.has(key)
            && (key === "vtuber" || (query ? key.includes(query) : channelTags.has(key))));
        syncTagButtons(tagOptions, suggestionButtons, suggestions, field, false);
        syncTagButtons(selectedTags, selectedTagButtons, sortedTags.filter(([key]) => selected.has(key)), field, true);
        const visible = tagDropdownOpen && tagOptions.children.length > 0;
        tagOptions.hidden = !visible;
        tagSearch?.setAttribute("aria-expanded", String(visible));
        if (visible && tagSearch) {
            const rect = tagSearch.getBoundingClientRect();
            const viewportHeight = window.innerHeight || 768;
            const below = viewportHeight - rect.bottom - 12;
            const above = rect.top - 12;
            const upward = below < 120 && above > below;
            const height = Math.min(240, Math.max(40, upward ? above : below));
            tagOptions.style.width = `${Math.min(rect.right - rect.left, (window.innerWidth || 1024) - 16)}px`;
            tagOptions.style.left = `${Math.max(8, Math.min(rect.left, (window.innerWidth || 1024) - (rect.right - rect.left) - 8))}px`;
            tagOptions.style.maxHeight = `${height}px`;
            tagOptions.style.top = upward ? "auto" : `${rect.bottom + 4}px`;
            tagOptions.style.bottom = upward ? `${viewportHeight - rect.top + 4}px` : "auto";
            tagOptions.showPopover?.();
        } else tagOptions.hidePopover?.();
    }
    tagSearch?.addEventListener("focus", () => { tagDropdownOpen = true; renderTags(); });
    tagSearch?.addEventListener("blur", event => {
        if (!tagOptions?.contains(event.relatedTarget)) closeTagDropdown();
    });
    tagOptions?.addEventListener("focusout", event => {
        if (event.relatedTarget !== tagSearch && !tagOptions.contains(event.relatedTarget)) closeTagDropdown();
    });
    tagSearch?.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); addTypedTag(); }
        if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeTagDropdown(); }
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault(); tagDropdownOpen = true; renderTags();
            const options = [...tagOptions?.children || []];
            const option = event.key === "ArrowUp" ? options.at(-1) : options[0];
            option?.focus(); option?.scrollIntoView?.({block: "nearest"});
        }
    });
    tagOptions?.addEventListener("keydown", event => {
        const options = [...tagOptions.children];
        const index = options.indexOf(event.target);
        if (index < 0) return;
        if (event.key === "Escape") {
            event.preventDefault(); event.stopPropagation();
            tagSearch?.focus(); closeTagDropdown(); return;
        }
        if (event.key === "Enter" || event.key === " ") {
            event.preventDefault(); event.target.click(); tagSearch?.focus(); return;
        }
        if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        if (event.key === "ArrowUp" && index === 0) { tagSearch?.focus(); return; }
        const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
            : Math.max(0, Math.min(options.length - 1, index + (event.key === "ArrowDown" ? 1 : -1)));
        options[next].focus(); options[next].scrollIntoView?.({block: "nearest"});
    });
    tagOptions?.addEventListener("toggle", event => {
        if (event.newState === "closed") { tagDropdownOpen = false; tagOptions.hidden = true; tagSearch?.setAttribute("aria-expanded", "false"); }
    });
    // A focus-opened auto popover can be light-dismissed by the same click's
    // pointerup. Handle outside presses ourselves, before focus opens a picker.
    dialog.addEventListener("pointerdown", event => {
        recordBackdropPress(dialog, event);
        if (filtersOpen && !search.contains(event.target) && !filtersToggle?.contains(event.target)) setFiltersOpen(false);
        if (event.target !== categorySearch && !categoryOptions?.contains(event.target)) closeCategoryPicker();
        if (event.target !== tagSearch && !tagOptions?.contains(event.target)) closeTagDropdown();
    });
    dialog.addEventListener("keydown", event => {
        if (event.key !== "Escape") return;
        if (categoryOptions?.hidden !== false && tagOptions?.hidden !== false) {
            if (!filtersOpen) return;
            event.preventDefault(); event.stopPropagation();
            setFiltersOpen(false); filtersToggle?.focus({preventScroll: true}); return;
        }
        event.preventDefault();
        event.stopPropagation();
        closeCategoryPicker();
        closeTagDropdown();
    });
    const collectionButtons = dialog.querySelectorAll("[data-raid-browser-tab]");
    const manager = document.querySelector("[data-raid-lists]");
    const listTabs = manager ? [...manager.querySelectorAll("[data-raid-list-tab]")] : [];
    function selectListTab(button) {
        for (const tab of listTabs) {
            const active = tab === button;
            tab.setAttribute("aria-selected", String(active));
            tab.setAttribute("tabindex", active ? "0" : "-1");
            const panel = manager.querySelector(`[data-raid-list-panel="${tab.dataset.raidListTab}"]`);
            if (panel) panel.hidden = !active;
        }
    }
    listTabs.forEach((button, index) => {
        button.addEventListener("click", () => selectListTab(button));
        button.addEventListener("keydown", event => {
            let next;
            if (event.key === "ArrowRight") next = (index + 1) % listTabs.length;
            if (event.key === "ArrowLeft") next = (index + listTabs.length - 1) % listTabs.length;
            if (event.key === "Home") next = 0;
            if (event.key === "End") next = listTabs.length - 1;
            if (next === undefined) return;
            event.preventDefault(); selectListTab(listTabs[next]); listTabs[next].focus();
        });
    });
    const manageButton = dialog.querySelector("[data-raid-lists-open]");
    const identities = new Map();
    let activeTab = "browse";
    const collectionTabs = dialog.querySelector("[data-raid-collection-tabs]");
    const collectionSelect = dialog.querySelector("[data-raid-collection-select]");
    let collectionOptions = "";
    function syncCollectionSelect() {
        if (!collectionSelect) return;
        const visible = [...collectionButtons].filter(button => !button.hidden);
        const signature = visible.map(button => button.dataset.raidBrowserTab).join(",");
        if (signature !== collectionOptions) {
            collectionOptions = signature;
            collectionSelect.replaceChildren(...visible.map(button => {
                const option = document.createElement("option");
                option.value = button.dataset.raidBrowserTab;
                option.textContent = button.textContent;
                return option;
            }));
        }
        collectionSelect.value = activeTab;
    }
    collectionSelect?.addEventListener("change", () => {
        const selected = [...collectionButtons].find(button => button.dataset.raidBrowserTab === collectionSelect.value && !button.hidden);
        if (selected) selected.click();
        else syncCollectionSelect();
    });
    function syncTabIndicator() {
        syncCollectionSelect();
        if (!collectionTabs || !dialog.open) return;
        const selected = [...collectionButtons].find(button => button.dataset.raidBrowserTab === activeTab && !button.hidden);
        if (!selected) return;
        const rect = selected.getBoundingClientRect();
        const parent = collectionTabs.getBoundingClientRect();
        collectionTabs.style.setProperty("--raid-tab-x", `${rect.left - parent.left}px`);
        collectionTabs.style.setProperty("--raid-tab-y", `${rect.top - parent.top}px`);
        collectionTabs.style.setProperty("--raid-tab-width", `${rect.right - rect.left}px`);
        collectionTabs.style.setProperty("--raid-tab-height", `${rect.bottom - rect.top + 1}px`);
        collectionTabs.classList.add("has-tab-indicator");
    }
    if (collectionTabs) {
        const tabObserver = new ResizeObserver(syncTabIndicator);
        tabObserver.observe(collectionTabs);
        collectionButtons.forEach(button => tabObserver.observe(button));
    }
    let startingRaid = false;
    function disableRaidButtons(disabled) {
        startingRaid = disabled;
        if (previewRaid) previewRaid.disabled = disabled || Boolean(previewSource?.isSelf);
        for (const card of rendered.values()) {
            const button = card.querySelector(".raid-browser-start-raid");
            if (button) button.disabled = disabled || button.dataset.isSelf === "true";
        }
    }
    let managerController = null;
    const spacer = document.createElement("div");
    spacer.className = "raid-browser-spacer";
    const windowGrid = document.createElement("div");
    windowGrid.className = "raid-browser-window";
    spacer.append(windowGrid);
    const loadingIndicator = document.createElement("p");
    loadingIndicator.className = "raid-browser-loading";
    loadingIndicator.setAttribute("role", "status");
    loadingIndicator.hidden = true;
    results.append(spacer, loadingIndicator);
    let controller = null;
    let searchTimer = null;
    let liveTimer = null;
    let previewLiveTime = null;
    const cardLiveTimes = new WeakMap();
    function updateLiveTime(timer, now) {
        const seconds = Math.max(0, Math.floor((now - Number(timer.dataset.startedAt)) / 1000));
        const text = `${Math.floor(seconds / 3600)}:${String(Math.floor(seconds / 60) % 60).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
        if (timer.textContent === text) return;
        timer.textContent = text;
        timer.title = text;
        timer.setAttribute("aria-label", `Live for ${text}`);
    }
    function createLiveTime(className, startedAt) {
        const timer = document.createElement("span");
        timer.className = className;
        timer.dataset.startedAt = String(startedAt);
        updateLiveTime(timer, Date.now());
        return timer;
    }
    function updateLiveTimes() {
        const now = Date.now();
        for (const card of rendered.values()) {
            const timer = cardLiveTimes.get(card);
            if (timer) updateLiveTime(timer, now);
        }
        if (channelPreview?.open && previewLiveTime) updateLiveTime(previewLiveTime, now);
    }
    let cursor = "";
    let currentQuery = "";
    let currentFilters = {};
    let rankedFavorites = new Set();
    const teamFilter = search.querySelector("[data-raid-team-filter]");
    const teamSelect = search.querySelector('[name="team"]');
    let teamOptions = null;
    const teamSelections = new Map();
    const filterNames = ["sort", "category_id", "tags", "tag_match", "follow_status", "language", "event", "team"];
    function canFilterTeams() {
        return activeTab === "team" || (activeTab === "browse" && search.querySelector('[name="sort"]')?.value === "for_you"
            && Boolean(teamOptions?.length));
    }
    function syncTeamFilter() {
        if (teamFilter) teamFilter.hidden = !canFilterTeams();
        if (!teamSelect) return;
        const selected = teamSelections.get(activeTab) || "";
        const available = teamOptions?.includes(selected) ? selected : "";
        if (teamSelect.value !== available) {
            teamSelect.value = available;
            teamSelect.dispatchEvent(new Event("change"));
        }
    }
    function readFilters() {
        const values = {};
        for (const name of filterNames) {
            if (name === "tag_match" && !search.querySelector('[name="tags"]')?.value.trim()) continue;
            if (name === "team" && !canFilterTeams()) continue;
            const field = search.querySelector(`[name="${name}"]`);
            if (!field) continue;
            const value = field.type === "checkbox" ? (field.checked ? "true" : "") : field.value.trim();
            if (name === "follow_status") {
                if (["following", "not_following", "mutual"].includes(value)) values[value] = "true";
                if (value === "mutual") values.following = "true";
                continue;
            }
            if (value) values[name] = value;
        }
        if (activeTab !== "favorites") values.recommended = "true";
        if (activeTab === "team") values.same_team = "true";
        if (activeTab === "developer") values.developer_only = "true";
        return values;
    }
    const seen = new Set();
    const knownLiveChannels = new Set();
    const favoriteKey = `ratsboombot:raid-favorites:${dialog.dataset.channelId}`;
    const favoriteSync = window.createRaidFavorites?.(dialog.dataset.channelId, dialog.dataset.csrfToken);
    const blacklistKey = `ratsboombot:raid-blacklist:${dialog.dataset.channelId}`;
    let blacklist = new Set();
    try {
        const saved = JSON.parse(window.localStorage.getItem(blacklistKey) || "[]");
        if (Array.isArray(saved)) blacklist = new Set(saved.filter(id => typeof id === "string" && /^\d{1,25}$/.test(id)).slice(0, 100));
    } catch (_) {}
    const viewKey = `ratsboombot:raid-browser-view:${dialog.dataset.channelId}`;
    const sizeKey = `ratsboombot:raid-browser-size:${dialog.dataset.channelId}`;
    const sizeSlider = dialog.querySelector("[data-raid-browser-size]");
    const sizeNames = ["Small", "Medium", "Large"];
    let preferredSize = 1, size = 1;
    try {
        const saved = window.localStorage.getItem(sizeKey);
        if (["0", "1", "2"].includes(saved)) preferredSize = Number(saved);
    } catch (_) {}
    const viewButtons = dialog.querySelectorAll("[data-raid-browser-view]");
    let preferredView = "cards", view = "cards";
    try { if (window.localStorage.getItem(viewKey) === "list") preferredView = "list"; } catch (_) {}
    let favorites = new Set();
    try {
        const saved = JSON.parse(window.localStorage.getItem(favoriteKey) || "[]");
        if (Array.isArray(saved)) favorites = new Set(saved.filter(id => typeof id === "string" && /^\d{1,25}$/.test(id)).slice(0, 100));
    } catch (_) { /* Keep browsing usable if storage is blocked or malformed. */ }
    const channels = [];
    const channelsById = new Map();
    const rankedPages = new Map();
    const rankedPageLifetime = 15_000;
    let favoriteRevision = 0;
    const rendered = new Map();
    const refreshCardDetails = new WeakMap();
    let tabSwapWaiting = false;
    let tabCardOrigins = null;
    const cardMoves = new Set();
    const pendingArrivals = new Set();
    const arrivalMoves = new Map();
    const thumbnailWaits = new Map();
    const thumbnailWaitMs = 1000;
    function clearThumbnailWait(card) {
        const timer = thumbnailWaits.get(card);
        if (timer != null) clearTimeout(timer);
        thumbnailWaits.delete(card);
    }
    function thumbnailReady(card, image) {
        if (!image || image.complete) return true;
        if (thumbnailWaits.has(card)) return thumbnailWaits.get(card) === null;
        thumbnailWaits.set(card, setTimeout(() => {
            thumbnailWaits.set(card, null);
            scheduleRender();
        }, thumbnailWaitMs));
        return false;
    }
    function trackCardMove(animation) {
        cardMoves.add(animation);
        animation.finished.then(() => cardMoves.delete(animation), () => cardMoves.delete(animation));
    }
    function cancelCardMoves() {
        for (const animation of cardMoves) animation.cancel();
        cardMoves.clear();
        for (const {animation} of arrivalMoves.values()) animation.cancel();
        arrivalMoves.clear();
        tabCardOrigins = null;
    }
    function captureTabCards() {
        const positions = new Map();
        if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return positions;
        const viewport = results.getBoundingClientRect();
        for (const card of rendered.values()) {
            if (card.classList.contains("is-waiting-for-thumbnail")) continue;
            const rect = card.getBoundingClientRect();
            if (rect.bottom > viewport.top && rect.top < viewport.bottom
                && rect.right > viewport.left && rect.left < viewport.right)
                positions.set(card.dataset.channelId, rect);
        }
        return positions;
    }
    function animateSharedCards() {
        const origins = tabCardOrigins;
        tabCardOrigins = null;
        if (!origins || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
        for (const card of rendered.values()) {
            const previous = origins.get(card.dataset.channelId);
            if (!previous || !card.animate || arrivalMoves.has(card)) continue;
            const rect = card.getBoundingClientRect();
            const x = previous.left - rect.left, y = previous.top - rect.top;
            if (Math.abs(x) < 1 && Math.abs(y) < 1) continue;
            const animation = card.animate([
                {transform: `translate(${x}px, ${y}px)`, zIndex: 2},
                {transform: "translate(0px, 0px)", zIndex: 2},
            ], {duration: 260, easing: "cubic-bezier(.22,1,.36,1)"});
            trackCardMove(animation);
        }
    }
    function animateArrivingCards(cards, firstVisibleRow, lastVisibleRow) {
        if (!cards?.length && !arrivalMoves.size) return;
        const timelineTime = document.timeline?.currentTime;
        const now = timelineTime ?? Date.now();
        let startAt = now;
        for (const [card, {animation, endAt}] of arrivalMoves) {
            const index = Number(card.dataset.channelIndex);
            const row = Math.floor(index / columns);
            if (rendered.get(index) !== card || row < firstVisibleRow || row >= lastVisibleRow) {
                animation.cancel();
                arrivalMoves.delete(card);
            } else startAt = Math.max(startAt, endAt);
        }
        if (!cards?.length) return;
        const duration = Math.min(90, 840 / cards.length);
        for (const card of cards) {
            if (!card.animate) continue;
            const animation = card.animate([
                {transform: "translateX(-12px)", opacity: 0},
                {transform: "translateX(0)", opacity: 1},
            ], {duration, delay: startAt - now, easing: "cubic-bezier(.29,.5,.36,1)", fill: "backwards"});
            if (timelineTime != null) animation.startTime = timelineTime;
            card.classList.remove("is-waiting-for-thumbnail");
            startAt += duration;
            arrivalMoves.set(card, {animation, endAt: startAt});
            const forget = () => {
                if (arrivalMoves.get(card)?.animation === animation) arrivalMoves.delete(card);
            };
            animation.finished.then(forget, forget);
        }
    }
    const pendingProfiles = new Set(), requestedProfiles = new Set(), profileControllers = new Set();
    let profileGeneration = 0;
    function clearProfileRequests() {
        profileGeneration++;
        for (const request of profileControllers) request.abort();
        profileControllers.clear(); pendingProfiles.clear(); requestedProfiles.clear();
    }
    async function loadVisibleProfiles(batch) {
        if (!batch.length) return;
        batch.forEach(id => requestedProfiles.add(id));
        const request = new AbortController(), generation = profileGeneration;
        profileControllers.add(request);
        try {
            const url = new URL('/channel/api/raid-browser/profiles', window.location.origin);
            url.searchParams.set('ids', batch.join(','));
            const response = await fetch(url, {signal: request.signal, cache: 'no-store', headers: {Accept: 'application/json'}});
            if (!response.ok) return;
            const payload = await response.json();
            if (request.signal.aborted || generation !== profileGeneration || !dialog.open) return;
            const requestedIds = new Set(batch);
            const cardsById = new Map([...rendered.values()].map(card => [card.dataset.channelId, card]));
            for (const profile of payload.profiles || []) {
                if (!requestedIds.has(profile.id)) continue;
                const channel = channelsById.get(profile.id);
                if (!channel) continue;
                Object.assign(channel, {profile_image_url: profile.profile_image_url, verified: profile.verified, description: profile.description});
                const card = cardsById.get(channel.id);
                if (card) updateCardProfile(card, channel);
                if (channelPreview?.open && previewSource?.channel.id === channel.id) {
                    const identity = channelPreview.querySelector('[data-raid-preview-identity]');
                    if (!identity.querySelector('img') && /^https:\/\/static-cdn\.jtvnw\.net\//.test(channel.profile_image_url || '')) {
                        const avatar = document.createElement('img'); avatar.src = channel.profile_image_url; avatar.alt = '';
                        identity.insertBefore(avatar, identity.children[0] || null);
                    }
                    const description = channelPreview.querySelector('[data-raid-preview-description]');
                    description.textContent = channel.description || ''; description.title = channel.description || '';
                }
            }
            batch.forEach(id => pendingProfiles.delete(id));
        } catch (_) { /* Missing profile decoration must never hide live results. */ }
        finally { profileControllers.delete(request); }
    }
    function clearLoadedCards() {
        clearProfileRequests();
        seen.clear();
        channels.length = 0;
        channelsById.clear();
        pendingArrivals.clear();
        for (const card of thumbnailWaits.keys()) clearThumbnailWait(card);
        rendered.clear();
        windowGrid.replaceChildren();
        spacer.style.height = "0px";
        results.scrollTop = 0;
    }
    let loading = false;
    let loadError = false;
    let renderFrame = 0;
    let columns = 1;
    let rowStride = 1;
    let totalHeight = 0;
    let firstRenderedVisibleRow = -1;
    let lastRenderedVisibleRow = -1;
    let renderedSetSize = "";
    let measuredCards = new WeakSet();
    const cardOverflowCache = new Map();
    let overflowLayout = "";
    function applySize() {
        size = mobileLayout() ? 2 : preferredSize;
        dialog.dataset.resultSize = String(size);
        if (sizeSlider) {
            sizeSlider.value = String(size);
            sizeSlider.setAttribute("aria-valuetext", sizeNames[size]);
        }
    }
    sizeSlider?.addEventListener("input", () => {
        if (mobileLayout()) return;
        preferredSize = Math.max(0, Math.min(2, Math.round(Number(sizeSlider.value) || 0)));
        applySize();
        try { window.localStorage.setItem(sizeKey, String(size)); } catch (_) {}
        scheduleRender();
    });
    applySize();
    function saveLists({favoritesChanged, blacklistChanged}) {
        if (favoritesChanged || blacklistChanged) rankedPages.clear();
        if (favoritesChanged) favoriteRevision++;
        try {
            if (favoritesChanged && !favoriteSync) window.localStorage.setItem(favoriteKey, JSON.stringify([...favorites]));
            if (blacklistChanged) window.localStorage.setItem(blacklistKey, JSON.stringify([...blacklist]));
        } catch (_) { showStatus("Lists updated for this visit, but browser storage could not save them.", true); }
        updateFavoriteTab();
    }
    function updateFavoriteTab() {
        const hasLiveFavorite = [...favorites].some(id => knownLiveChannels.has(id) && !blacklist.has(id));
        collectionButtons.forEach(button => {
            if (button.dataset.raidBrowserTab === "favorites") button.hidden = !hasLiveFavorite;
        });
        if (!hasLiveFavorite && activeTab === "favorites" && dialog.open) {
            collectionButtons.forEach(button => { if (button.dataset.raidBrowserTab === "browse") button.click(); });
        }
        syncCollectionSelect();
    }
    function setFavorite(id, saved) {
        if (!favoriteSync) {
            if (saved) favorites.add(id);
            else favorites.delete(id);
            return null;
        }
        return favoriteSync.set(id, saved).then(ids => {
            favorites = new Set(ids);
            return true;
        }).catch(error => {
            showStatus(error.message, true);
            return false;
        });
    }
    async function refreshFavorites(reload = true) {
        if (!favoriteSync) return;
        try {
            const saved = await favoriteSync.refresh(error => {
                if (dialog.open) showStatus(error.message, true);
            });
            if (saved.length === favorites.size && saved.every(id => favorites.has(id))) return;
            favorites = new Set(saved);
            favoriteRevision++;
            rankedPages.clear();
            updateFavoriteTab();
            if (manager?.open) renderManager();
            if (reload && dialog.open) load();
            refreshPreviewFavorite();
        } catch (error) { if (dialog.open) showStatus(error.message, true); }
    }
    favoriteSync?.subscribe(() => refreshFavorites());
    window.addEventListener("focus", () => { if (dialog.open) refreshFavorites(); });
    async function blacklistChannel(id) {
        const favoritesChanged = favorites.has(id);
        const blacklistChanged = !blacklist.has(id);
        if (favoritesChanged && !window.confirm(`Stop recommending ${channelLabel(id)} and remove them from favorites?`)) return false;
        if (blacklistChanged && blacklist.size >= 100) {
            showStatus("You can block up to 100 recommended channels.", true); return false;
        }
        const saving = favoritesChanged && setFavorite(id, false);
        if (saving && !await saving) return false;
        blacklist.add(id);
        const index = channels.findIndex(channel => channel.id === id);
        if (index !== -1) channels.splice(index, 1);
        channelsById.delete(id);
        saveLists({favoritesChanged, blacklistChanged});
        if (channelPreview?.open && previewSource?.channel.id === id) channelPreview.close();
        results.scrollTop = Math.min(results.scrollTop, Math.max(0, totalHeight - rowStride - results.clientHeight));
        renderWindow();
        showStatus(`${channelLabel(id)} won’t be recommended. You can restore them in Manage lists.`);
        return true;
    }
    function channelLabel(id) {
        const channel = identities.get(id);
        if (!channel) return "Unavailable Twitch channel";
        const display = channel.display_name || channel.login;
        return channel.login && display.toLowerCase() !== channel.login.toLowerCase()
            ? `${display} (${channel.login})` : display;
    }
    function confirmUnfavorite(id) {
        return window.confirm(`Remove ${channelLabel(id)} from your favorites?`);
    }
    function renderManager() {
        if (!manager) return;
        for (const [selector, list, label] of [["[data-raid-favorite-list]", favorites, "Remove favorite"],
            ["[data-raid-blocked-list]", blacklist, "Allow recommendations"]]) {
            const container = manager.querySelector(selector);
            container.replaceChildren();
            if (!list.size) { container.textContent = "No channels saved."; continue; }
            container.textContent = "";
            for (const id of [...list].sort((a, b) => (identities.get(a)?.login || channelLabel(a)).localeCompare(identities.get(b)?.login || channelLabel(b), undefined, {sensitivity: "base"}))) {
                const row = document.createElement("div");
                row.className = "raid-lists-row user-list-row";
                const channel = identities.get(id);
                const avatar = document.createElement("span");
                avatar.className = "protected-user-avatar";
                avatar.setAttribute("aria-hidden", "true");
                avatar.innerHTML = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/></svg>';
                if (channel?.profile_image_url) {
                    const picture = document.createElement("img");
                    picture.src = channel.profile_image_url; picture.alt = "";
                    picture.width = 28; picture.height = 28; picture.loading = "lazy"; picture.decoding = "async";
                    picture.addEventListener("error", () => { picture.hidden = true; });
                    avatar.append(picture);
                }
                const name = document.createElement("div");
                name.className = "user-list-identity";
                const nameLabel = document.createElement("strong");
                const display = channel?.display_name || channel?.login;
                nameLabel.textContent = display || "Unavailable Twitch channel";
                if (channel?.login && display.toLowerCase() !== channel.login.toLowerCase()) {
                    const login = document.createElement("span"); login.textContent = ` (${channel.login})`;
                    nameLabel.append(login);
                }
                const userId = document.createElement("small"); userId.textContent = id;
                name.append(nameLabel, userId);
                const button = document.createElement("button");
                button.type = "button"; button.className = "button secondary"; button.textContent = label;
                button.setAttribute("aria-label", `${label}: ${channelLabel(id)}`);
                button.dataset.userRowRemove = "";
                button.addEventListener("click", async () => {
                    const favoriteList = selector === "[data-raid-favorite-list]";
                    if (favoriteList) {
                        const saving = setFavorite(id, false);
                        if (saving && !await saving) return;
                    } else list.delete(id);
                    saveLists({favoritesChanged: favoriteList, blacklistChanged: !favoriteList});
                    renderManager(); refreshPreviewFavorite();
                    if (dialog.open && (!favoriteList || favoriteSync)) load();
                });
                row.append(avatar, name, button); container.append(row);
            }
        }
    }
    manageButton?.addEventListener("click", async () => {
        managerController?.abort();
        const request = new AbortController(); managerController = request;
        manager.showModal(); renderManager();
        const managerStatus = manager.querySelector("[data-raid-lists-status]");
        managerStatus.textContent = "Loading saved channel names...";
        const url = new URL(`${dialog.dataset.browserUrl}/lists`, window.location.origin);
        url.searchParams.set("ids", [...new Set([...favorites, ...blacklist])].join(","));
        try {
            const response = await fetch(url, {signal: request.signal, cache: "no-store"});
            const payload = await response.json();
            if (!manager.open || request.signal.aborted) return;
            if (!response.ok) throw new Error(payload.detail || "Saved channels could not be loaded.");
            for (const channel of payload.channels || []) identities.set(channel.id, channel);
            renderManager(); managerStatus.textContent = "";
        } catch (error) {
            if (!request.signal.aborted && manager.open) managerStatus.textContent = error.message;
        }
    });
    manager?.querySelector("[data-raid-lists-close]").addEventListener("click", () => manager.close());
    manager?.addEventListener("pointerdown", event => recordBackdropPress(manager, event));
    manager?.addEventListener("pointercancel", () => backdropPresses.delete(manager));
    manager?.addEventListener("click", event => dismissOnBackdropClick(manager, event));
    manager?.addEventListener("close", () => { backdropPresses.delete(manager); managerController?.abort(); manageButton?.focus({preventScroll: true}); });
    collectionButtons.forEach(button => button.addEventListener("click", () => {
        const origins = activeTab === button.dataset.raidBrowserTab ? null : captureTabCards();
        activeTab = button.dataset.raidBrowserTab;
        collectionButtons.forEach(item => item.setAttribute("aria-pressed", String(item === button)));
        syncTabIndicator();
        syncTeamFilter();
        load(false, origins);
    }));
    function applyView() {
        view = mobileLayout() ? "cards" : preferredView;
        dialog.classList.toggle("is-list-view", view === "list");
        viewButtons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.raidBrowserView === view)));
    }
    viewButtons.forEach(button => button.addEventListener("click", () => {
        if (mobileLayout()) return;
        preferredView = button.dataset.raidBrowserView;
        applyView();
        try { window.localStorage.setItem(viewKey, view); } catch (_) {}
        scheduleRender();
    }));
    applyView();
    const channelNameOrder = new Intl.Collator(undefined, {sensitivity: "base"});
    function sortPage(page, preserveCategoryMix = false) {
        const {sort} = currentFilters;
        const uptime = sort === "uptime_asc" || sort === "uptime_desc"
            ? new Map(page.map(channel => [channel, Date.parse(channel.started_at)])) : null;
        page.sort((a, b) => {
            const favoriteOrder = Number(rankedFavorites.has(b.id)) - Number(rankedFavorites.has(a.id));
            if (favoriteOrder) return favoriteOrder;
            const devOrder = Number(Boolean(b.dev_priority)) - Number(Boolean(a.dev_priority));
            if (devOrder) return devOrder;
            if (preserveCategoryMix) return 0;
            let order;
            if (sort === "viewers_asc") order = a.viewers - b.viewers;
            else if (sort === "viewers_desc") order = b.viewers - a.viewers;
            else if (sort === "name_asc") order = channelNameOrder.compare(a.display_name || a.login, b.display_name || b.login);
            else if (sort === "name_desc") order = channelNameOrder.compare(b.display_name || b.login, a.display_name || a.login);
            else if (uptime) {
                const first = uptime.get(a), second = uptime.get(b);
                if (!Number.isFinite(first) || !Number.isFinite(second)) order = Number(!Number.isFinite(first)) - Number(!Number.isFinite(second));
                else order = sort === "uptime_desc" ? first - second : second - first;
            }
            else order = (currentQuery ? (b.search_score || 0) - (a.search_score || 0) : 0)
                || (b.relevance || 0) - (a.relevance || 0) || b.viewers - a.viewers;
            return order || a.login.localeCompare(b.login);
        });
    }

    function scheduleRender() {
        if (!renderFrame) renderFrame = requestAnimationFrame(renderWindow);
    }
    function canLoadNextPage(viewportBottom) {
        return !loading && !loadError && cursor && totalHeight - viewportBottom < rowStride * 2
            && input.value.trim() === currentQuery && JSON.stringify(readFilters()) === JSON.stringify(currentFilters);
    }
    function onResultsScroll() {
        if (!dialog.open || tabSwapWaiting || renderFrame) return;
        const top = results.scrollTop;
        const bottom = top + results.clientHeight;
        if (Math.floor((top + 12) / rowStride) !== firstRenderedVisibleRow
            || Math.ceil(bottom / rowStride) !== lastRenderedVisibleRow) scheduleRender();
        else if (canLoadNextPage(bottom)) load(true);
    }
    function renderWindow() {
        renderFrame = 0;
        if (!dialog.open || tabSwapWaiting) return;
        const width = results.clientWidth;
        if (!width) return;
        const previousColumns = columns;
        const previousStride = rowStride;
        const anchor = Math.floor(results.scrollTop / rowStride) * previousColumns;
        const anchorOffset = results.scrollTop % rowStride;
        const minimumCardWidth = [180, 300, 320][size];
        columns = mobileLayout() || view === "list" ? 1 : Math.max(1, Math.floor((width + 12) / (minimumCardWidth + 12)));
        if (view !== "list" && size === 1) columns = Math.min(4, columns);
        const cardWidth = (width - (columns - 1) * 12) / columns;
        const rowHeight = view === "list" ? [116, 156, 220][size] : Math.ceil((cardWidth - 22) * 9 / 16 + [144, 154, 164][size]);
        rowStride = rowHeight + 12;
        const rows = Math.ceil(channels.length / columns);
        totalHeight = Math.max(0, rows * rowStride - 12);
        const spacerHeight = `${totalHeight}px`;
        if (spacer.style.height !== spacerHeight) spacer.style.height = spacerHeight;
        if ((previousColumns !== columns || previousStride !== rowStride) && rendered.size) {
            results.scrollTop = Math.floor(anchor / columns) * rowStride + anchorOffset;
        }
        const top = results.scrollTop;
        const bottom = top + results.clientHeight;
        const firstVisibleRow = firstRenderedVisibleRow = Math.floor((top + 12) / rowStride);
        const lastVisibleRow = lastRenderedVisibleRow = Math.ceil(bottom / rowStride);
        const firstRow = Math.max(0, firstVisibleRow - 2);
        const lastRow = Math.min(rows, lastVisibleRow + 2);
        const start = Math.min(channels.length, firstRow * columns);
        const end = Math.min(channels.length, lastRow * columns);
        const gridTop = `${firstRow * rowStride}px`;
        if (windowGrid.style.top !== gridTop) windowGrid.style.top = gridTop;
        if (columns !== previousColumns || !windowGrid.style.gridTemplateColumns) {
            windowGrid.style.gridTemplateColumns = `repeat(${columns},minmax(0,1fr))`;
        }
        if (rowStride !== previousStride) {
            windowGrid.style.gridAutoRows = `${rowHeight}px`;
            windowGrid.style.setProperty("--raid-browser-row-height", `${rowHeight}px`);
        }
        const setSize = cursor ? "-1" : String(channels.length);
        const thumbnailWidth = Math.max(1, view === "list"
            ? Math.min(cardWidth - 190, (rowHeight - 22) * 16 / 9) : cardWidth - 22);
        const visibleProfileIds = [];
        const arrivingCards = pendingArrivals.size ? [] : null;
        const allowEntrance = pendingArrivals.size && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
        let waitingForEarlierCard = false;
        for (const [index, card] of rendered) {
            if (index >= start && index < end && card.dataset.channelId === channels[index].id) continue;
            if (card.contains(document.activeElement)) results.focus({preventScroll: true});
            clearThumbnailWait(card);
            card.remove();
            rendered.delete(index);
        }
        for (let index = start; index < end; index++) {
            const row = Math.floor(index / columns);
            const visible = row >= firstVisibleRow && row < lastVisibleRow;
            let card = rendered.get(index);
            if (!card) {
                card = channelCard(channels[index], !visible);
                card.dataset.channelIndex = String(index);
                card.dataset.channelId = channels[index].id;
                card.setAttribute("role", "listitem");
                card.setAttribute("aria-posinset", String(index + 1));
                card.setAttribute("aria-setsize", setSize);
                rendered.set(index, card);
            } else if (renderedSetSize !== setSize) card.setAttribute("aria-setsize", setSize);
            const id = card.dataset.channelId;
            const pending = pendingArrivals.has(id);
            const animate = pending && allowEntrance && card.animate && !tabCardOrigins?.has(id);
            if (pending) card.classList.toggle("is-waiting-for-thumbnail", Boolean(animate));
            // Leave existing cards in place so scrolling doesn't steal link focus.
            const slot = windowGrid.children[index - start];
            if (slot !== card) windowGrid.insertBefore(card, slot || null);
            const image = visible || row === lastVisibleRow
                ? card.querySelector(".raid-browser-thumbnail")?.querySelector("img") : null;
            if (image?.dataset.thumbnailSrc) {
                if (visible) image.fetchPriority = "high";
                else {
                    // Only the next row bypasses native lazy loading.
                    image.sizes = `${Math.ceil(thumbnailWidth)}px`;
                    image.loading = "eager";
                }
                image.srcset = image.dataset.thumbnailSrcset;
                image.src = image.dataset.thumbnailSrc;
                delete image.dataset.thumbnailSrc;
                delete image.dataset.thumbnailSrcset;
            } else if (visible && image?.loading === "eager") {
                image.fetchPriority = "high";
                image.loading = "lazy";
                image.sizes = "auto, 100vw";
            }
            if (visible) {
                if (visibleProfileIds.length < 100 && pendingProfiles.has(id) && !requestedProfiles.has(id)) visibleProfileIds.push(id);
                if (arrivingCards && pending) {
                    const waiting = Boolean(animate && (!thumbnailReady(card, image) || waitingForEarlierCard));
                    waitingForEarlierCard ||= waiting;
                    if (!waiting) {
                        clearThumbnailWait(card);
                        pendingArrivals.delete(id);
                        if (animate) arrivingCards.push(card);
                    }
                }
            }
        }
        renderedSetSize = setSize;
        const layout = `${view}:${size}:${cardWidth}:${window.innerWidth <= 600}`;
        if (layout !== overflowLayout) {
            overflowLayout = layout;
            invalidateCardOverflow();
        }
        updateCardOverflow(firstVisibleRow * columns, Math.min(end, lastVisibleRow * columns));
        animateSharedCards();
        animateArrivingCards(arrivingCards, firstVisibleRow, lastVisibleRow);
        loadVisibleProfiles(visibleProfileIds);
        if (canLoadNextPage(bottom)) load(true);
    }

    function invalidateCardOverflow() {
        measuredCards = new WeakSet();
        cardOverflowCache.clear();
    }
    function updateCardOverflow(start, end) {
        const markerWidth = view === "list" && size === 1 ? 22 : [19, 20, 22][size];
        const measurements = [];
        // Buffer rows can preload artwork without measuring their text until visible.
        for (let index = start; index < end; index++) {
            const card = rendered.get(index);
            if (measuredCards.has(card)) continue;
            measuredCards.add(card);
            const title = card.querySelector(".raid-browser-stream-title");
            const tags = card.querySelector(".raid-browser-tags");
            const content = JSON.stringify([title.textContent, ...Array.from(tags.children, tag => tag.textContent)]);
            const cached = cardOverflowCache.get(card.dataset.channelId);
            if (cached?.content === content) {
                measurements.push({card, tags, ...cached.overflow});
                continue;
            }
            const titleHeight = view === "list" ? title.clientHeight : [28, 36, 44][size];
            const tagsHeight = view === "list" ? tags.clientHeight : [18, 22, 24][size];
            const titleOverflow = title.scrollHeight > titleHeight + 1;
            const tagsWidth = tags.clientWidth;
            const tagsOverflow = tags.scrollHeight > tagsHeight + 1 || tags.scrollWidth > tagsWidth + 1;
            const overflow = {titleOverflow, tagsOverflow};
            if (tagsOverflow) {
                const {left} = tags.getBoundingClientRect();
                const first = tags.children[0]?.getBoundingClientRect();
                let end = 0;
                let visibleCount = 0;
                for (const tag of tags.children) {
                    const rect = visibleCount === 0 ? first : tag.getBoundingClientRect();
                    if (rect.top > first.top + 1 || rect.bottom > first.top + tagsHeight + 1
                        || rect.right - left + 5 + markerWidth > tagsWidth) break;
                    visibleCount++;
                    end = rect.right - left + 5;
                }
                overflow.visibleCount = visibleCount;
                overflow.end = end;
                overflow.height = Math.min(tagsHeight, first ? first.bottom - first.top || tagsHeight : tagsHeight);
            }
            cardOverflowCache.set(card.dataset.channelId, {content, overflow});
            measurements.push({card, tags, ...overflow});
        }
        for (const {card, tags, titleOverflow, tagsOverflow, visibleCount, end, height} of measurements) {
            card.classList.toggle("has-title-overflow", titleOverflow);
            card.classList.toggle("has-tags-overflow", tagsOverflow);
            if (tagsOverflow) {
                tags.style.setProperty("--raid-tags-more-height", `${height}px`);
                tags.style.setProperty("--raid-tags-more-left", `${end}px`);
            }
            for (let index = 0; index < tags.children.length; index++) {
                tags.children[index].classList.toggle("raid-browser-tag-overflowed", tagsOverflow && index >= visibleCount);
            }
        }
    }

    let statusTimer = null, statusRevision = 0, raidHintShown = false;
    function showStatus(message, error = false, fadeAfter = 0) {
        clearTimeout(statusTimer); statusTimer = null;
        const revision = ++statusRevision;
        status.classList.remove("is-fading");
        status.textContent = message;
        status.classList.toggle("error", error);
        if (message && fadeAfter && !error) {
            statusTimer = setTimeout(() => {
                if (revision !== statusRevision || !dialog.open) return;
                status.classList.add("is-fading");
                statusTimer = setTimeout(() => {
                    if (revision !== statusRevision || !dialog.open) return;
                    status.textContent = "";
                    status.classList.remove("is-fading");
                    statusTimer = null;
                }, 350);
            }, fadeAfter);
        }
        if (channelPreview?.open && !fadeAfter) {
            previewStatus.textContent = message;
            previewStatus.classList.toggle("error", error);
        }
    }
    function showLoadingStatus(message) {
        loadingIndicator.hidden = false;
        loadingIndicator.textContent = message;
    }
    function updateCardProfile(card, channel) {
        const name = card.querySelector('.raid-browser-name');
        const heading = card.querySelector('.raid-browser-channel-heading');
        if (!name || !heading) return;
        if (!name.querySelector('.raid-browser-avatar') && /^https:\/\/static-cdn\.jtvnw\.net\//.test(channel.profile_image_url || '')) {
            const avatar = document.createElement('img');
            avatar.className = 'raid-browser-avatar'; avatar.src = channel.profile_image_url; avatar.alt = '';
            avatar.width = 20; avatar.height = 20; avatar.loading = 'lazy';
            avatar.addEventListener('error', () => avatar.remove(), {once: true});
            const label = document.createElement('span'); label.textContent = name.textContent;
            name.textContent = ''; name.append(avatar, label);
        }
        if (channel.verified === true && !heading.querySelector('.raid-browser-verified')) {
            const badge = document.createElement('span'); badge.className = 'raid-browser-verified';
            badge.setAttribute('role', 'img'); badge.setAttribute('aria-label', 'Verified Twitch Partner'); badge.title = 'Verified';
            badge.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 1 3 3 4-.2.2 4 3 3-3 3-.2 4-4-.2-3 3-3-3-4 .2-.2-4-3-3 3-3 .2-4 4 .2z"/><path d="m7.5 12 3 3 6-6" fill="none" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
            const next = [...heading.children][[...heading.children].indexOf(name) + 1];
            heading.insertBefore(badge, next || null);
        }
    }
    // The camera placeholder has the same pattern at Twitch's supported preview sizes.
    const blankThumbnailPattern = [
        83, 83, 83, 83, 83, 83, 83, 83,
        83, 83, 83, 83, 83, 83, 83, 83,
        83, 83, 83, 104, 102, 83, 83, 83,
        83, 83, 83, 86, 120, 83, 83, 83,
        83, 83, 83, 93, 104, 83, 83, 83,
        83, 83, 83, 80, 86, 83, 83, 83,
        83, 83, 83, 83, 83, 83, 83, 83,
        83, 83, 83, 83, 83, 83, 83, 83,
    ];
    let thumbnailSampleContext;
    function isBlankTwitchThumbnail(image) {
        if (thumbnailSampleContext === undefined) {
            const sample = document.createElement("canvas");
            sample.width = sample.height = 8;
            thumbnailSampleContext = sample.getContext?.("2d", {willReadFrequently: true}) ?? null;
        }
        if (!thumbnailSampleContext) return false;
        try {
            thumbnailSampleContext.drawImage(image, 0, 0, 8, 8);
            const pixels = thumbnailSampleContext.getImageData(0, 0, 8, 8).data;
            return blankThumbnailPattern.every((expected, index) => {
                const offset = index * 4;
                const red = pixels[offset];
                return Math.abs(red - expected) <= 8 && Math.abs(red - pixels[offset + 1]) <= 4
                    && Math.abs(pixels[offset + 2] - red - 12) <= 6;
            });
        } catch (_) {
            return false;
        }
    }

    function channelCard(channel, deferThumbnail = false) {
        const card = document.createElement("article");
        card.className = "raid-browser-channel";
        const pin = document.createElement("button");
        pin.type = "button";
        pin.className = "raid-browser-pin";
        pin.innerHTML = favoriteIcon;
        function refreshPin() {
            const pinned = favorites.has(channel.id);
            card.classList.toggle("is-favorite", pinned);
            pin.setAttribute("aria-pressed", String(pinned));
            const label = `${pinned ? "Unpin" : "Pin"} ${channel.display_name || channel.login} ${pinned ? "from" : "as"} a favorite`;
            pin.setAttribute("aria-label", label);
            pin.title = pinned ? "Unfavorite" : "Favorite";
        }
        pin.addEventListener("click", async () => {
            const saved = !favorites.has(channel.id);
            if (!saved && !confirmUnfavorite(channel.id)) return;
            if (saved && favorites.size >= 100) { showStatus("You can pin up to 100 favorite channels.", true); return; }
            const saving = setFavorite(channel.id, saved);
            if (saving && !await saving) return;
            const blacklistChanged = saved && blacklist.delete(channel.id);
            refreshPin();
            refreshPreviewFavorite();
            saveLists({favoritesChanged: true, blacklistChanged});
        });
        const more = document.createElement("button");
        more.type = "button"; more.className = "raid-browser-more"; more.textContent = "⋮";
        more.setAttribute("aria-label", `More options for ${channel.display_name || channel.login}`);
        more.title = "Options";
        more.setAttribute("aria-haspopup", "menu"); more.setAttribute("aria-expanded", "false");
        const menu = document.createElement("div"); menu.className = "raid-browser-channel-menu";
        menu.setAttribute("popover", "auto"); menu.hidden = true;
        menu.setAttribute("role", "menu");
        const block = document.createElement("button"); block.type = "button"; block.textContent = "Don’t recommend";
        block.setAttribute("role", "menuitem");
        function closeMenu() { menu.hidePopover?.(); menu.hidden = true; more.setAttribute("aria-expanded", "false"); }
        menu.addEventListener("toggle", event => { if (event.newState === "closed") { menu.hidden = true; more.setAttribute("aria-expanded", "false"); } });
        more.addEventListener("click", () => {
            if (!menu.hidden) { closeMenu(); return; }
            menu.hidden = false; menu.showPopover?.();
            const rect = more.getBoundingClientRect();
            menu.style.left = `${Math.max(8, Math.min(rect.right - 200, (window.innerWidth || 1024) - 208))}px`;
            menu.style.top = `${Math.max(8, Math.min(rect.bottom + 4, (window.innerHeight || 768) - 60))}px`;
            more.setAttribute("aria-expanded", "true"); block.focus({preventScroll: true});
        });
        block.addEventListener("click", async () => {
            if (await blacklistChannel(channel.id)) closeMenu();
        });
        menu.append(block);
        const preview = document.createElement("button");
        preview.type = "button";
        preview.setAttribute("aria-label", `Preview ${channel.display_name || channel.login}`);
        preview.setAttribute("aria-haspopup", "dialog");
        preview.setAttribute("aria-controls", "dashboard-raid-preview");
        preview.className = "raid-browser-thumbnail";
        const viewers = document.createElement("span");
        viewers.className = "raid-browser-viewers";
        if (/^https:\/\/static-cdn\.jtvnw\.net\//.test(channel.thumbnail_url || "")) {
            const image = document.createElement("img");
            image.alt = "";
            image.crossOrigin = "anonymous";
            image.classList.add("is-loading-thumbnail");
            image.loading = "lazy";
            image.decoding = "async";
            image.fetchPriority = deferThumbnail ? "low" : "high";
            image.width = 320;
            image.height = 180;
            const refreshArrival = () => {
                if (thumbnailWaits.has(card)) scheduleRender();
            };
            // Lazy auto-sizing lets the browser use the actual card/row width
            // and screen density, including after layout or size changes.
            image.sizes = "auto, 100vw";
            const sources = new Map();
            for (const [url, width] of [[channel.thumbnail_url, 320], [channel.thumbnail_url_medium, 640], [channel.thumbnail_url_large, 1280]]) {
                if (/^https:\/\/static-cdn\.jtvnw\.net\//.test(url || "") && !sources.has(url)) sources.set(url, width);
            }
            const tried = new Set();
            function tryAnotherThumbnail() {
                image.classList.add("is-loading-thumbnail");
                const failed = image.currentSrc || image.src;
                tried.add(failed);
                const alternatives = [...sources].filter(([url]) => !tried.has(url));
                const next = alternatives.find(([, width]) => width > (sources.get(failed) || 0)) || alternatives[0];
                if (next) {
                    tried.add(next[0]);
                    image.removeAttribute("srcset");
                    image.src = next[0];
                    return;
                }
                image.remove();
                preview.classList.add("is-thumbnail-unavailable");
                refreshArrival();
            }
            image.addEventListener("error", tryAnotherThumbnail);
            image.addEventListener("load", () => {
                const url = image.currentSrc || image.src;
                const timing = window.performance?.getEntriesByName(url, "resource").at(-1);
                // A cached placeholder can load without a visible redirect.
                if (url.includes("/ttv-static/404_preview-") || (url.includes("/previews-ttv/")
                    && (timing?.redirectStart > 0 || isBlankTwitchThumbnail(image)))) {
                    tryAnotherThumbnail();
                    return;
                }
                image.classList.remove("is-loading-thumbnail");
                refreshArrival();
            });
            const srcset = [...sources].map(([url, width]) => `${url} ${width}w`).join(", ");
            if (deferThumbnail) {
                // The render window assigns sources as cards approach the viewport.
                image.dataset.thumbnailSrcset = srcset;
                image.dataset.thumbnailSrc = channel.thumbnail_url;
            } else {
                image.srcset = srcset;
                image.src = channel.thumbnail_url;
            }
            preview.append(image);
        } else preview.classList.add("is-thumbnail-unavailable");
        preview.append(viewers);
        if ((channel.tags || []).some(tag => typeof tag === "string" && tag.trim().toLowerCase() === "vtuber")) {
            const vtuber = document.createElement("span");
            vtuber.className = "raid-browser-vtuber";
            vtuber.textContent = "VT";
            vtuber.title = "VTuber";
            vtuber.setAttribute("aria-label", "VTuber");
            preview.append(vtuber);
        }
        const heading = document.createElement("div");
        heading.className = "raid-browser-channel-heading";
        if (channel.language) {
            const language = document.createElement("span");
            language.className = "raid-browser-language";
            let label = channel.language.toUpperCase();
            try { label = channel.language === "other" ? "Other" : new Intl.DisplayNames(["en"], {type: "language"}).of(channel.language); } catch (_) {}
            language.textContent = channel.language === "other" ? "??" : channel.language.slice(0, 2).toUpperCase();
            language.title = label;
            heading.append(language);
        }
        function refreshFollowing() {
            const follows = Boolean(channel.followed || channel.mutual);
            card.classList.toggle("is-following", follows);
            card.classList.toggle("is-mutual", Boolean(channel.mutual));
            heading.querySelector(".raid-browser-follow-badge")?.remove();
            if (!follows) return;
            const following = document.createElement("span");
            following.className = `raid-browser-follow-badge${channel.mutual ? " is-mutual" : ""}`;
            const heart = 'M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.6a5.5 5.5 0 0 0 0-7.8Z';
            following.innerHTML = channel.mutual
                ? `<svg viewBox="0 0 32 24" aria-hidden="true"><path d="${heart}" transform="translate(0 0) scale(.8)"/><path d="${heart}" transform="translate(12 5) scale(.8)"/></svg>`
                : `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${heart}"/></svg>`;
            following.title = channel.mutual ? "Mutual following" : "Following";
            following.setAttribute("role", "img");
            following.setAttribute("aria-label", following.title);
            heading.insertBefore(following, name);
        }
        const name = document.createElement("a");
        name.className = "raid-browser-name";
        name.href = `https://www.twitch.tv/${encodeURIComponent(channel.login)}`;
        name.target = "_blank";
        name.rel = "noopener noreferrer";
        const display = channel.display_name || channel.login;
        name.textContent = display.toLowerCase() === channel.login.toLowerCase()
            ? display : `${display} (${channel.login})`;
        name.title = display.toLowerCase() === channel.login.toLowerCase() ? display : `${display} (${channel.login})`;
        heading.append(name);
        const startedAt = Date.parse(channel.started_at);
        const streamActions = document.createElement("div");
        streamActions.className = "raid-browser-stream-actions";
        function refreshTeam() {
            streamActions.replaceChildren();
            if (!channel.teams?.length) return;
            const team = document.createElement("span");
            team.className = "raid-browser-team";
            team.textContent = channel.teams.join(" · ");
            team.title = team.textContent;
            streamActions.append(team);
        }
        if (Number.isFinite(startedAt)) {
            const timer = createLiveTime("raid-browser-live-time", startedAt);
            cardLiveTimes.set(card, timer);
            preview.append(timer);
        }
        const raid = document.createElement("button");
        raid.type = "button"; raid.className = "raid-browser-start-raid"; raid.textContent = "Raid";
        raid.dataset.isSelf = String(Boolean(channel.is_self));
        raid.disabled = startingRaid || Boolean(channel.is_self);
        raid.title = channel.is_self ? "You cannot raid your own channel" : `Start a Twitch raid to ${channel.display_name || channel.login}`;
        raid.setAttribute("aria-label", raid.title);
        raid.title = channel.is_self ? "Your channel" : "Raid";
        raid.addEventListener("click", async () => {
            if (startingRaid || channel.is_self || !window.confirm(`Start a Twitch raid to ${channel.display_name || channel.login}?`)) return;
            const animationSource = channelPreview?.open
                ? channelPreview.querySelector("[data-raid-preview-main]") || card : card;
            const sourceRect = animationSource.getBoundingClientRect();
            const sourceAvatar = channelPreview?.open
                ? channelPreview.querySelector("[data-raid-preview-identity]")?.querySelector("img")
                : card.querySelector(".raid-browser-avatar");
            const avatarRect = sourceAvatar?.getBoundingClientRect();
            const avatarFlyer = sourceAvatar?.cloneNode?.(true);
            disableRaidButtons(true);
            showStatus("Starting raid on Twitch...");
            try {
                const body = new URLSearchParams({action: "start", target_id: channel.id, csrf_token: dialog.dataset.csrfToken || ""});
                const response = await fetch(dialog.dataset.raidActionUrl || "/channel/api/raid-browser/action", {
                    method: "POST", body, headers: {Accept: "application/json"}});
                const payload = await response.json();
                if (!response.ok || !payload.raid) throw new Error(payload.detail || "Twitch could not start the raid.");
                const flyer = animationSource.cloneNode?.(true);
                if (flyer) {
                    // Keep row/grid and size-specific styling after the clone
                    // leaves the dialog and its ancestor-dependent selectors.
                    const originals = [animationSource, ...animationSource.querySelectorAll("*")];
                    const copies = [flyer, ...flyer.querySelectorAll("*")];
                    const properties = ["display", "position", "grid-template-columns", "grid-template-rows", "grid-column", "grid-row",
                        "flex", "gap", "align-items", "align-self", "padding", "font-size", "font-weight", "line-height",
                        "width", "height", "box-sizing", "aspect-ratio", "margin-left", "background", "color", "top", "right", "bottom", "left"];
                    originals.forEach((element, index) => {
                        const computed = getComputedStyle(element);
                        properties.forEach(property => copies[index].style.setProperty(property, computed.getPropertyValue(property)));
                    });
                    // Cloning a cross-origin player cannot preserve its frame.
                    // Use the channel thumbnail without starting another embed.
                    const video = flyer.querySelector(".raid-preview-video");
                    if (video) {
                        const image = document.createElement("img");
                        image.src = channel.thumbnail_url_large || channel.thumbnail_url || "";
                        image.alt = "";
                        Object.assign(image.style, {width: "100%", height: "100%", objectFit: "cover"});
                        video.replaceChildren(image);
                    }
                }
                if (dialog.open) dialog.close();
                document.dispatchEvent(new CustomEvent("dashboard-raid-started", {detail: {raid: payload.raid, sourceRect, flyer, avatarRect, avatarFlyer}}));
                if (payload.warning) document.dispatchEvent(new CustomEvent("dashboard-raid-error", {detail: {message: payload.warning}}));
            } catch (error) {
                showStatus(error.message, true);
                if (!dialog.open) document.dispatchEvent(new CustomEvent("dashboard-raid-error", {detail: {message: error.message}}));
            } finally {
                disableRaidButtons(false);
            }
        });
        preview.addEventListener("click", () => openChannelPreview(channel, preview, raid, card));
        heading.append(streamActions, pin, more);
        const title = document.createElement("p");
        title.className = "raid-browser-stream-title";
        const info = document.createElement("p");
        info.className = "raid-browser-stream-info";
        const category = document.createElement("span");
        category.className = "raid-browser-category-name";
        info.append(category);
        const events = [...new Set((channel.events || []).filter(event => typeof event === "string" && event.trim()).map(event => event.trim()))];
        if (events.length) {
            const labels = document.createElement("span");
            labels.className = "raid-browser-stream-events";
            labels.textContent = events.join(" · ");
            labels.title = labels.textContent;
            info.append(labels);
        }
        const tags = document.createElement("div");
        tags.className = "raid-browser-tags";
        tags.setAttribute("aria-label", "Stream tags");
        const filterTags = new Set((currentFilters.tags || "").split(",").map(tag => tag.trim().toLowerCase()).filter(Boolean));
        const isMatchedTag = tag => filterTags.has(String(tag).trim().toLowerCase());
        function appendStreamTag(tag, matched = false) {
            const label = document.createElement("span");
            label.textContent = tag;
            label.title = tag;
            if (matched) label.className = "raid-browser-tag-matched";
            tags.append(label);
        }
        function refreshTags() {
            tags.replaceChildren();
            for (const tag of channel.tags || []) {
                if (isMatchedTag(tag)) appendStreamTag(tag, true);
            }
            if (channel.dev_priority) {
                const developer = document.createElement("span");
                developer.className = "raid-browser-developer-tag";
                developer.textContent = "Developer";
                developer.title = "Developer";
                tags.append(developer);
            }
            if (channel.suggested) {
                const label = document.createElement("span"); label.textContent = "Suggested"; tags.append(label);
            }
            if (channel.recent_raider) {
                const label = document.createElement("span"); label.textContent = "Raided you recently"; tags.append(label);
            }
            for (const tag of channel.tags || []) {
                if (!isMatchedTag(tag)) appendStreamTag(tag);
            }
        }
        const footer = document.createElement("div");
        footer.className = "raid-browser-channel-footer";
        footer.append(tags, raid);
        card.append(preview, heading, title, info, footer, menu);
        const matchInfo = document.createElement("button");
        matchInfo.type = "button";
        matchInfo.className = "raid-browser-match-debug";
        function renderMatchInfo() {
            const expanded = !collapsedMatchCards.has(channel.id);
            const lines = [`Match score: ${channel.relevance || 0}`];
            for (const [label, points] of Object.entries(channel.match_breakdown || {})) {
            const categoryMatched = points > 0 && channel.category && (label === "Same category" || label === "Stream category history");
                const detail = categoryMatched ? `${label} (${channel.category})` : label;
                lines.push(`${detail}: +${points}`);
            }
            if (!channel.match_breakdown) lines.push("Refresh for breakdown");
            if (channel.search_score) lines.push(`Search score: ${channel.search_score} (separate)`);
            if (rankedFavorites.has(channel.id)) lines.push("Favorite: priority placement");
            if (channel.dev_priority) lines.push("Developer: priority placement");
            if (channel.mutual === null) lines.push("Mutual following: unverified");
            const breakdown = lines.join("\n");
            matchInfo.setAttribute("aria-expanded", String(expanded));
            matchInfo.setAttribute("aria-label", `${expanded ? "Hide" : "Show"} ranking details for ${display}`);
            matchInfo.setAttribute("aria-description", expanded ? breakdown : "");
            matchInfo.textContent = expanded ? breakdown : "";
        }
        matchInfo.addEventListener("click", () => {
            if (!collapsedMatchCards.delete(channel.id)) collapsedMatchCards.add(channel.id);
            renderMatchInfo();
        });
        card.append(matchInfo);
        function refreshDetails() {
            viewers.textContent = `${Math.max(0, Number(channel.viewers) || 0).toLocaleString()} viewers`;
            title.textContent = channel.title;
            category.textContent = channel.category || "No category";
            refreshPin();
            refreshFollowing();
            refreshTeam();
            refreshTags();
            renderMatchInfo();
            updateCardProfile(card, channel);
        }
        refreshCardDetails.set(card, refreshDetails);
        refreshDetails();
        return card;
    }
    function hasOversizedTag() {
        return (search.querySelector('[name="tags"]')?.value || '').split(',').some(tag => Array.from(tag.trim()).length > 25);
    }
    const useSavedFavorites = () => favoriteSync?.hasLegacy?.() === false;
    function browserRequestUrl(query, filters, after = '', savedFavorites = false) {
        const url = new URL(dialog.dataset.browserUrl, window.location.origin);
        url.searchParams.set('defer_profiles', 'true');
        if (query) url.searchParams.set('query', query);
        for (const [name, value] of Object.entries(filters)) url.searchParams.set(name, value);
        if (activeTab === 'favorites') url.searchParams.set('favorites_only', 'true');
        if (savedFavorites) url.searchParams.set('saved_favorites', 'true');
        else if (favorites.size) url.searchParams.set('favorites', [...favorites].sort().join(','));
        if (blacklist.size) url.searchParams.set('blocked', [...blacklist].join(','));
        if (after) url.searchParams.set('after', after);
        return url;
    }
    let thumbnailConnectionWarmed = false;
    function warmThumbnailConnection() {
        if (thumbnailConnectionWarmed) return;
        thumbnailConnectionWarmed = true;
        const link = document.createElement('link');
        link.rel = 'preconnect';
        link.href = 'https://static-cdn.jtvnw.net';
        link.crossOrigin = 'anonymous';
        document.head.append(link);
    }
    function adoptSavedFavorites(payload, revision) {
        if (revision !== favoriteRevision || !Array.isArray(payload.saved_favorite_ids)) return;
        const ids = payload.saved_favorite_ids;
        if (ids.length !== favorites.size || ids.some(id => !favorites.has(id))) rankedPages.clear();
        favorites = new Set(ids);
        rankedFavorites = new Set(ids);
    }

    async function loadFavoriteCards(url, request, revision) {
        const previewUrl = new URL(url);
        previewUrl.searchParams.set('favorites_only', 'true');
        previewUrl.searchParams.set('favorites_preview', 'true');
        let payload;
        try {
            const response = await fetch(previewUrl, {signal: request.signal, cache: 'no-store', headers: {Accept: 'application/json'}});
            if (!response.ok) return;
            payload = await response.json();
        } catch (_) {
            return; // The full results request can still supply the favorites.
        }
        if (!Array.isArray(payload?.channels) || controller !== request
            || request.signal.aborted || !dialog.open || !loading || channels.length) return;
        adoptSavedFavorites(payload, revision);
        for (const channel of payload.channels) {
            if (!favorites.has(channel.id) || blacklist.has(channel.id) || seen.has(channel.id)
                || !/^[A-Za-z0-9_]{1,25}$/.test(channel.login)) continue;
            seen.add(channel.id);
            knownLiveChannels.add(channel.id);
            identities.set(channel.id, channel);
            channelsById.set(channel.id, channel);
            channels.push(channel);
            pendingArrivals.add(channel.id);
        }
        if (!channels.length) return;
        sortPage(channels);
        for (const id of payload.profile_pending_ids || []) pendingProfiles.add(id);
        updateFavoriteTab();
        scheduleRender();
    }

    async function load(append = false, origins = null, showFavorites = false, savedFavorites = false) {
        if (append && (loading || !cursor)) return;
        clearTimeout(searchTimer);
        controller?.abort();
        const tagField = search.querySelector('[name="tags"]');
        const tagTooLong = hasOversizedTag();
        tagField?.setCustomValidity?.(tagTooLong ? "Each tag must be 25 characters or fewer." : "");
        if (tagTooLong) {
            loading = false;
            loadingIndicator.hidden = true;
            showStatus("Each tag must be 25 characters or fewer.", true);
            tagField?.reportValidity?.();
            return;
        }
        const request = new AbortController();
        controller = request;
        if (!append) cancelCardMoves();
        tabSwapWaiting = !append && Boolean(origins?.size);
        loading = true;
        loadError = false;
        if (!append) {
            pendingFilters = false;
            rankedFavorites = new Set(favorites);
            currentQuery = input.value.trim();
            currentFilters = readFilters();
            cursor = "";
            if (!tabSwapWaiting) clearLoadedCards();
        }
        showStatus("");
        showLoadingStatus(append ? "Loading more live channels" : "Loading live channels");
        results.setAttribute("aria-busy", "true");
        let requestedFavorites = [...favorites].join(",");
        const revision = favoriteRevision;
        const previousCursor = cursor;
        const url = browserRequestUrl(currentQuery, currentFilters, append ? previousCursor : '', savedFavorites);
        const cachedPage = origins && favoriteSync && rankedPages.get(url.href);
        const reusePage = cachedPage && Date.now() - cachedPage.savedAt < rankedPageLifetime;
        const previewFavorites = showFavorites && !reusePage && (savedFavorites || favorites.size) && activeTab === 'browse'
            && !currentQuery && currentFilters.sort === 'for_you'
            && Object.keys(currentFilters).every(key => key === 'sort' || key === 'recommended');
        if (previewFavorites) {
            void loadFavoriteCards(url, request, revision);
        }
        try {
            const response = reusePage ? null : await fetch(url, {signal: request.signal, cache: 'no-store', headers: {Accept: 'application/json'}});
            const payload = reusePage ? cachedPage.payload : await response.json();
            if (request.signal.aborted || !dialog.open) return;
            if (response && !response.ok) {
                throw new Error(payload.detail || "Live channels could not be loaded.");
            }
            if (savedFavorites) {
                adoptSavedFavorites(payload, revision);
                if (revision === favoriteRevision) requestedFavorites = [...favorites].join(",");
            }
            if (Array.isArray(payload.live_favorite_ids) && requestedFavorites === [...favorites].join(",")) {
                for (const id of favorites) knownLiveChannels.delete(id);
                for (const id of payload.live_favorite_ids) knownLiveChannels.add(id);
            }
            for (const channel of payload.channels || []) knownLiveChannels.add(channel.id);
            if (teamSelect && Array.isArray(payload.teams)
                && (teamOptions?.length !== payload.teams.length || payload.teams.some((label, index) => label !== teamOptions[index]))) {
                teamOptions = payload.teams;
                teamSelect.replaceChildren();
                for (const label of ["", ...payload.teams]) {
                    const option = document.createElement("option");
                    option.value = label; option.textContent = label || "All teams";
                    teamSelect.append(option);
                }
                syncTeamFilter();
            }
            let activeCollectionEmpty = false;
            for (const [tab, property] of [["developer", "developers_live"], ["favorites", "favorites_live"], ["team", "team_live"]]) {
                if (typeof payload[property] !== "boolean") continue;
                if (tab === "favorites" && requestedFavorites !== [...favorites].join(",")) continue;
                collectionButtons.forEach(button => {
                    if (button.dataset.raidBrowserTab === tab) button.hidden = !payload[property];
                });
                if (!payload[property] && activeTab === tab) activeCollectionEmpty = true;
            }
            if (activeCollectionEmpty) {
                activeTab = "browse";
                collectionButtons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.raidBrowserTab === "browse")));
                syncTeamFilter();
                load();
                return;
            }
            if (!append && tabSwapWaiting) {
                clearLoadedCards();
                tabSwapWaiting = false;
                tabCardOrigins = origins;
            }
            for (const id of payload.profile_pending_ids || []) pendingProfiles.add(id);
            if (Array.isArray(payload.channel_tags)) {
                const nextChannelTags = new Set();
                for (const tag of payload.channel_tags) {
                    if (typeof tag !== "string" || !tag.trim() || Array.from(tag.trim()).length > 25) continue;
                    nextChannelTags.add(tag.trim().toLowerCase());
                    rememberTag(tag.trim());
                }
                if (nextChannelTags.size !== channelTags.size || [...nextChannelTags].some(tag => !channelTags.has(tag))) sortedTags = null;
                channelTags = nextChannelTags;
            }
            const hasEarlyFavorites = !append && channels.length > 0;
            // Keep the ranked favorites in place when the directory can simply append recommendations.
            const keepEarlyFavorites = hasEarlyFavorites && revision === favoriteRevision
                && channels.every(channel => favorites.has(channel.id) && !blacklist.has(channel.id));
            const earlyFavorites = hasEarlyFavorites && !keepEarlyFavorites
                ? new Map(channels.map(channel => [channel.id, channel])) : null;
            const incomingChannels = keepEarlyFavorites
                ? (payload.channels || []).filter(channel => !favorites.has(channel.id)) : (payload.channels || []);
            if (!append && !reusePage && favoriteSync && revision === favoriteRevision) {
                const key = browserRequestUrl(currentQuery, currentFilters).href;
                if (rankedPages.size >= 8 && !rankedPages.has(key)) rankedPages.delete(rankedPages.keys().next().value);
                const rankedChannels = keepEarlyFavorites ? [...channels, ...incomingChannels] : incomingChannels;
                rankedPages.set(key, {savedAt: Date.now(), payload: {...payload, channels: rankedChannels}});
            }
            if (earlyFavorites) {
                channels.length = 0;
                channelsById.clear();
                seen.clear();
            }
            const page = [];
            for (const channel of incomingChannels) {
                identities.set(channel.id, channel);
                if (!/^[A-Za-z0-9_]{1,25}$/.test(channel.login) || seen.has(channel.id) || blacklist.has(channel.id)
                    || (activeTab === "favorites" && !favorites.has(channel.id))
                    || (activeTab === "developer" && !channel.dev_priority)) continue;
                seen.add(channel.id);
                const early = earlyFavorites?.get(channel.id);
                const result = early ? Object.assign(early, channel) : {...channel};
                identities.set(channel.id, result);
                channelsById.set(channel.id, result);
                page.push(result);
            }
            syncTabIndicator();
            // Keep earlier pages in place when a new page contains higher-ranked channels.
            sortPage(page, payload.category_mix === true);
            if (earlyFavorites) {
                for (const id of pendingArrivals) {
                    if (!channelsById.has(id)) pendingArrivals.delete(id);
                }
            }
            for (const channel of page) {
                if (!earlyFavorites?.has(channel.id)) pendingArrivals.add(channel.id);
            }
            if (earlyFavorites) {
                const indices = new Map(page.map((channel, index) => [channel.id, index]));
                const favoriteCards = [...rendered.values()];
                rendered.clear();
                for (const card of favoriteCards) {
                    const index = indices.get(card.dataset.channelId);
                    if (index === undefined) {
                        if (card.contains(document.activeElement)) results.focus({preventScroll: true});
                        clearThumbnailWait(card);
                        card.remove();
                        continue;
                    }
                    card.dataset.channelIndex = String(index);
                    card.setAttribute("aria-posinset", String(index + 1));
                    refreshCardDetails.get(card)?.();
                    measuredCards.delete(card);
                    rendered.set(index, card);
                }
            }
            channels.push(...page);
            cursor = payload.cursor && payload.cursor !== previousCursor ? payload.cursor : "";
            for (const channel of payload.channels || []) {
                for (const tag of channel.tags || []) {
                    if (typeof tag === "string" && tag.trim() && Array.from(tag.trim()).length <= 25)
                        rememberTag(tag.trim());
                }
            }
            renderTags();
            showStatus(seen.size ? ""
                : activeTab === "favorites" ? "No live favorites match your filters. Manage lists includes offline favorites too."
                : activeTab === "team" || currentFilters.team ? "No live stream team channels match your filters."
                : activeTab === "developer" ? "No live developer channels match your filters."
                : "No live channels found. Try another channel or category.");
            if (payload.suggested_status === "stale") status.textContent += " Using last saved suggested streamers.";
            if (payload.suggested_status === "unavailable") status.textContent += " Suggested streamers are temporarily unavailable.";
            if (payload.sort_scope === "fetched") status.textContent += " Using Twitch's official fallback. Sorting applies to fetched channels, not the entire directory.";
            if (payload.search_limited) status.textContent += " Checked up to 500 streams. Narrow your filters to find more relevant matches.";
            if (!append && !status.textContent && !raidHintShown) {
                raidHintShown = true;
                showStatus("Starting a raid queues Twitch’s countdown. Use Twitch chat for Raid Now.", false, 4000);
            }
        } catch (error) {
            if (error.name !== "AbortError" && !request.signal.aborted && dialog.open) {
                loadError = true;
                showStatus(seen.size
                    ? "Couldn't load more channels. Existing results are still available. Change a filter to retry."
                    : error.message, true);
            }
        } finally {
            if (controller === request) {
                tabSwapWaiting = false;
                loading = false;
                loadingIndicator.hidden = true;
                results.setAttribute("aria-busy", "false");
                scheduleRender();
            }
        }
    }
    const raidBrowserHash = "#raidbrowser";
    function raidBrowserRoute() {
        const hash = window.location.hash;
        if (hash === raidBrowserHash) return {channel: ""};
        if (!hash.startsWith(`${raidBrowserHash}?`)) return null;
        const login = new URLSearchParams(hash.slice(raidBrowserHash.length + 1)).get("channel") || "";
        return {channel: /^[A-Za-z0-9_]{1,25}$/.test(login) ? login.toLowerCase() : ""};
    }
    async function restoreChannelPreview(login) {
        if (channelPreview?.open && previewSource?.channel.login.toLowerCase() === login) return;
        if (previewLinkController && previewLinkLogin === login) return;
        previewLinkController?.abort();
        const request = new AbortController(); previewLinkController = request; previewLinkLogin = login;
        try {
            let channel = channels.find(item => item.login.toLowerCase() === login);
            if (!channel) {
                const url = new URL(dialog.dataset.browserUrl, window.location.origin);
                url.searchParams.set("query", login); url.searchParams.set("sort", "for_you");
                if (blacklist.size) url.searchParams.set("blocked", [...blacklist].join(","));
                const response = await fetch(url, {signal: request.signal, cache: "no-store"});
                const payload = await response.json();
                if (!response.ok) throw new Error(payload.detail || "Channel preview could not be loaded.");
                channel = (payload.channels || []).find(item => item.login?.toLowerCase() === login);
            }
            if (request.signal.aborted || !dialog.open || raidBrowserRoute()?.channel !== login) return;
            if (!channel || blacklist.has(channel.id)) {
                showStatus("This channel is offline or unavailable in the raid browser.", true); return;
            }
            identities.set(channel.id, channel);
            const index = channels.findIndex(item => item.id === channel.id);
            const card = rendered.get(index) || channelCard(channel);
            openChannelPreview(channel, card.querySelector(".raid-browser-thumbnail"), card.querySelector(".raid-browser-start-raid"), card);
        } catch (error) {
            if (!request.signal.aborted && dialog.open && raidBrowserRoute()?.channel === login) showStatus(error.message, true);
        } finally {
            if (previewLinkController === request) { previewLinkController = null; previewLinkLogin = ""; }
        }
    }
    function openRaidBrowser() {
        if (dialog.open) return;
        warmThumbnailConnection();
        dialog.showModal();
        raidHintShown = false;
        syncTabIndicator();
        liveTimer = setInterval(updateLiveTimes, 1000);
        document.documentElement.classList.add("raid-browser-open");
        if (!mobileLayout()) input.focus();
        renderTags();
        if (useSavedFavorites()) load(false, null, true, true);
        else if (favoriteSync) refreshFavorites(false).then(() => { if (dialog.open) load(false, null, true); });
        else load();
    }
    opener.addEventListener("click", () => {
        if (window.location.hash !== raidBrowserHash) window.history.pushState(null, "", raidBrowserHash);
        openRaidBrowser();
    });
    dialog.querySelector("[data-raid-browser-close]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", event => dismissOnBackdropClick(dialog, event));
    dialog.addEventListener("pointercancel", () => backdropPresses.delete(dialog));
    dialog.addEventListener("close", () => {
        clearProfileRequests();
        clearTimeout(statusTimer); statusTimer = null; statusRevision++;
        status.classList.remove("is-fading");
        loadingIndicator.hidden = true;
        previewLinkController?.abort(); previewLinkController = null; previewLinkLogin = "";
        if (channelPreview?.open) channelPreview.close();
        cancelCardMoves();
        tabSwapWaiting = false;
        setFiltersOpen(false);
        backdropPresses.delete(dialog);
        closeCategoryPicker();
        clearInterval(liveTimer);
        liveTimer = null;
        closeTagDropdown();
        if (manager?.open) manager.close();
        controller?.abort();
        clearTimeout(searchTimer);
        cancelAnimationFrame(renderFrame);
        renderFrame = 0;
        rendered.clear();
        cardOverflowCache.clear();
        pendingArrivals.clear();
        for (const card of thumbnailWaits.keys()) clearThumbnailWait(card);
        collapsedMatchCards.clear();
        windowGrid.replaceChildren();
        document.documentElement.classList.remove("raid-browser-open");
        if (raidBrowserRoute()) {
            window.history.replaceState(null, "", window.location.pathname + window.location.search);
        }
        opener.focus({preventScroll: true});
    });
    search.addEventListener("submit", event => {
        event.preventDefault();
        pendingFilters = false;
        setFiltersOpen(false);
        if (mobileLayout()) filtersToggle?.focus({preventScroll: true});
        load();
    });
    search.addEventListener("input", event => {
        if (categorySearch && event?.target === categorySearch) {
            if (!categorySearch.value.trim()) {
                const categoryField = search.querySelector('[name="category_id"]');
                if (categoryField.value) {
                    categoryField.value = "";
                    updateFilters();
                }
                void searchCategories();
                return;
            }
            clearTimeout(categoryTimer);
            categoryController?.abort();
            if (categoryOptions) categoryOptions.inert = true;
            categoryTimer = setTimeout(searchCategories, 500); return;
        }
        if (tagSearch && event?.target === tagSearch) { tagDropdownOpen = true; renderTags(); return; }
        if (event?.target?.type === "checkbox" || event?.target?.tagName === "SELECT") return;
        const tagField = search.querySelector('[name="tags"]');
        tagField?.setCustomValidity?.("");
        if (mobileLayout()) { pendingFilters = true; renderTags(); return; }
        controller?.abort();
        clearTimeout(searchTimer);
        cursor = "";
        renderTags();
        searchTimer = setTimeout(() => load(), 500);
    });
    search.addEventListener("change", event => {
        if (event.target === input || event.target === tagSearch || event.target === categorySearch || event.target === search.querySelector('[name="tags"]')) return;
        if (event.target === teamSelect) teamSelections.set(activeTab, teamSelect.value);
        if (event.target === search.querySelector('[name="sort"]')) syncTeamFilter();
        updateFilters();
    });
    search.addEventListener("reset", event => {
        event.preventDefault();
        clearTimeout(searchTimer);
        controller?.abort();
        closeCategoryPicker();
        closeTagDropdown();
        input.value = "";
        if (categorySearch) categorySearch.value = "";
        if (tagSearch) tagSearch.value = "";
        // Hidden inputs' value assignments also change their native reset
        // defaults, so explicitly clear the selected category and tags.
        for (const name of filterNames) {
            const field = search.querySelector(`[name="${name}"]`);
            if (!field) continue;
            field.disabled = false;
            if (field.type === "checkbox") field.checked = false;
            else field.value = name === "sort" ? "for_you" : name === "tag_match" ? "all" : "";
            field.setCustomValidity?.("");
        }
        activeTab = "browse";
        teamSelections.clear();
        syncTeamFilter();
        syncTagMatch();
        collectionButtons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.raidBrowserTab === "browse")));
        syncTabIndicator();
        renderTags();
        updateFilters();
    });
    results.addEventListener("scroll", onResultsScroll, {passive: true});
    new ResizeObserver(scheduleRender).observe(results);
    document.fonts?.addEventListener("loadingdone", () => {
        invalidateCardOverflow();
        scheduleRender();
    });
    windowGrid.addEventListener("keydown", event => {
        if (event.key !== "Tab" || event.altKey || event.ctrlKey || event.metaKey) return;
        const card = event.target.closest("[data-channel-index]");
        if (!card) return;
        const lastControl = item => {
            if (showMatchValues) return item?.querySelector(".raid-browser-match-debug");
            const raid = item?.querySelector(".raid-browser-start-raid");
            return raid && !raid.disabled ? raid : item?.querySelector(".raid-browser-more");
        };
        if (event.shiftKey ? event.target !== card.querySelector(".raid-browser-thumbnail") : event.target !== lastControl(card)) return;
        const next = Number(card.dataset.channelIndex) + (event.shiftKey ? -1 : 1);
        if (next < 0 || next >= channels.length || rendered.has(next)) return;
        event.preventDefault();
        results.scrollTop = Math.floor(next / columns) * rowStride;
        renderWindow();
        const nextControl = event.shiftKey ? lastControl(rendered.get(next)) : rendered.get(next)?.querySelector(".raid-browser-thumbnail");
        nextControl?.focus({preventScroll: true});
    });
    function syncRaidBrowserHash() {
        const route = raidBrowserRoute();
        if (!route) { if (dialog.open) dialog.close(); return; }
        openRaidBrowser();
        if (route.channel) restoreChannelPreview(route.channel);
        else {
            previewLinkController?.abort(); previewLinkController = null; previewLinkLogin = "";
            if (channelPreview?.open) channelPreview.close();
        }
    }
    window.addEventListener("hashchange", syncRaidBrowserHash);
    window.addEventListener("popstate", syncRaidBrowserHash);
    syncRaidBrowserHash();
})();
