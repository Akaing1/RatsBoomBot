(() => {
    const chatTime = new Intl.DateTimeFormat([], {hour: "numeric", minute: "2-digit"});
    const preciseChatTime = new Intl.DateTimeFormat([], {hour: "numeric", minute: "2-digit", second: "2-digit"});
    const messageAccents = new Set(["first-time", "broadcaster", "staff", "moderator", "vip", "artist", "subscriber"]);
    function makeElement(tag, className, text) {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (text !== undefined) element.textContent = text;
        return element;
    }

    function appendLinkedText(parent, text, appendPlain = value => parent.appendChild(document.createTextNode(value))) {
        const links = /\b(?:https?:\/\/|www\.)[^\s<>"']+|\b(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}(?::\d{1,5})?(?:[/?#][^\s<>"']*)?/gi;
        let start = 0;
        for (const match of text.matchAll(links)) {
            // Do not turn email addresses or unsupported schemes into partial links.
            if (match.index && /[\w@:/.-]/.test(text[match.index - 1])) continue;
            let label = match[0].replace(/[.,!?;:]+$/, '');
            for (const [open, close] of [['(', ')'], ['[', ']'], ['{', '}']]) {
                while (label.endsWith(close) && label.split(close).length > label.split(open).length) label = label.slice(0, -1);
            }
            let url;
            try { url = new URL(/^https?:\/\//i.test(label) ? label : `https://${label}`); }
            catch { continue; }
            if (!['http:', 'https:'].includes(url.protocol)) continue;
            appendPlain(text.slice(start, match.index));
            const link = makeElement('a', 'live-chat-link', label);
            link.href = url.href;
            link.target = '_blank'; link.rel = 'noopener noreferrer';
            parent.appendChild(link);
            start = match.index + label.length;
        }
        appendPlain(text.slice(start));
    }

    function createJumpButton(newestFirst = false) {
        const button = makeElement("button", "live-chat-jump");
        const path = newestFirst ? "M12 19V5m-6 6 6-6 6 6" : "M12 5v14m-6-6 6 6 6-6";
        button.type = "button";
        button.title = "Jump to present";
        button.setAttribute("aria-label", "Jump to present");
        button.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>`;
        button.hidden = true;
        return button;
    }

    function emoteSrcset(url) {
        const larger = url.includes("static-cdn.jtvnw.net/")
            ? url.replace(/\/2\.0$/, "/3.0")
            : url.replace(/\/2x\.webp$/, "/3x.webp");
        return larger === url ? "" : `${url} 2x, ${larger} 3x`;
    }

    function distanceFromBottom(element) {
        return element.scrollHeight - element.scrollTop - element.clientHeight;
    }

    function atNewest(feed) {
        return feed.newestFirst ? feed.element.scrollTop <= 24 : distanceFromBottom(feed.element) <= 24;
    }

    function updateJumpButton(feed) {
        const atPresent = atNewest(feed);
        feed.jumpButton.hidden = atPresent;

        if (atPresent) feed.hasUnseenMessages = false;
        feed.jumpButton.classList.toggle("has-unseen", feed.hasUnseenMessages && !atPresent);
    }

    function scrollToBottom(feed) {
        const finishScroll = () => {
            if (!feed.followNewest) return;
            feed.element.scrollTop = feed.element.scrollHeight;
            updateJumpButton(feed);
        };

        finishScroll();
        if (feed.scrollFrame) return;
        // Wrapped text and decoded emotes can change the row height after it is inserted.
        // Re-check after layout and paint so the complete final message remains visible.
        feed.scrollFrame = window.requestAnimationFrame(() => {
            finishScroll();
            feed.scrollFrame = window.requestAnimationFrame(() => {
                feed.scrollFrame = null;
                finishScroll();
            });
        });
    }

    function scrollToNewest(feed) {
        if (feed.newestFirst) {
            if (feed.followNewest) feed.element.scrollTop = 0;
            updateJumpButton(feed);
        } else {
            scrollToBottom(feed);
        }
    }

    function visibleMessageName(message) {
        const username = message?.username || "";
        const displayName = message?.display_name || username || "Unknown";
        if (message?.platform === "twitch" && username) {
            return displayName.toLocaleLowerCase() !== username.toLocaleLowerCase()
                ? `${displayName} (${username})`
                : username;
        }
        return displayName;
    }

    function markMessageDeleted(feed, messageId) {
        if (feed.pinnedContainer) {
            // EventSub can beat a pin response already in flight to the browser.
            feed.deletedPinIds.add(messageId);
            if (feed.deletedPinIds.size > 1000) feed.deletedPinIds.delete(feed.deletedPinIds.values().next().value);
            if (feed.pinnedMessageId === messageId) renderPinned(feed, null);
        }
        feed.element.querySelectorAll(`[data-message-id="${CSS.escape(messageId)}"]`).forEach(row => {
            row.classList.add("is-deleted");
            row.setAttribute("aria-label", "Deleted message");
            row.querySelector(".live-chat-message-actions")?.remove();
        });
        feed.merger?.refresh(messageId);
    }

    function renderPinned(feed, message, durationMinutes = undefined, endsAt = undefined) {
        if (!feed.pinnedContainer || message?.deleted || feed.deletedPinIds.has(message?.id)) return;
        const shouldFollowNewest = feed.followNewest && distanceFromBottom(feed.element) <= 24;
        const previousMessageId = feed.pinnedMessageId;
        window.clearTimeout(feed.pinExpiryTimer);
        feed.pinnedContainer.replaceChildren();
        feed.pinnedContainer.hidden = !message;
        feed.pinnedMessageId = message?.id || "";
        if (!message) {
            feed.pinEndsAt = null;
            if (shouldFollowNewest) scrollToBottom(feed);
            return;
        }
        if (previousMessageId !== message.id) {
            feed.pinDurationMinutes = "";
            feed.pinEndsAt = null;
        }
        if (durationMinutes !== undefined) {
            feed.pinDurationMinutes = durationMinutes === null ? "" : String(durationMinutes);
        }
        if (endsAt !== undefined) feed.pinEndsAt = endsAt;

        const copy = makeElement("div", "live-chat-pinned-copy");
        const label = makeElement("span", "live-chat-pinned-label", "Pinned message");
        const name = makeElement("strong", "live-chat-pinned-name", visibleMessageName(message));
        const text = makeElement("p", "live-chat-pinned-text", message.message || "");
        copy.append(label, name, text);
        const actions = makeElement("div", "live-chat-pinned-actions");
        const duration = makeElement("select", "live-chat-pin-duration");
        duration.title = "How long this message stays pinned";
        duration.setAttribute("aria-label", "Pinned message duration");
        const durations = [["", "∞"], ...Array.from({length: 10}, (_, index) => [String(index + 1), `${index + 1} min`]), ...[15, 20, 25, 30].map(value => [String(value), `${value} min`])];
        durations.forEach(([value, labelText]) => {
            const option = makeElement("option", "", labelText);
            option.value = value;
            duration.appendChild(option);
        });
        duration.value = feed.pinDurationMinutes ?? "";
        duration.addEventListener("change", () => {
            feed.pinDurationMinutes = duration.value;
            moderateMessage(feed, "pin-duration", message.id, duration, {duration_minutes: duration.value});
        });

        const unpin = makeElement("button", "live-chat-pinned-action live-chat-unpin", "⭐");
        unpin.type = "button";
        unpin.title = "Unpin message";
        unpin.setAttribute("aria-label", "Unpin message");
        unpin.addEventListener("click", () => moderateMessage(feed, "pin", message.id, unpin));
        actions.append(duration, unpin);
        feed.pinnedContainer.append(copy);
        if (feed.moderationUrl) feed.pinnedContainer.append(actions);

        const expiry = Date.parse(feed.pinEndsAt || "");
        const durationMs = Number(feed.pinDurationMinutes) * 60_000;
        if (Number.isFinite(expiry) && durationMs > 0) {
            const remainingMs = Math.max(0, expiry - Date.now());
            if (remainingMs === 0) {
                renderPinned(feed, null);
                refreshPinned(feed);
                return;
            }
            const progress = Math.min(1, remainingMs / durationMs);
            const progressBar = makeElement("span", "live-chat-pin-progress");
            progressBar.setAttribute("aria-hidden", "true");
            progressBar.style.setProperty("--pin-progress", String(progress));
            progressBar.style.setProperty("--pin-remaining", `${remainingMs}ms`);
            feed.pinnedContainer.appendChild(progressBar);
            feed.pinExpiryTimer = window.setTimeout(() => {
                renderPinned(feed, null);
                refreshPinned(feed);
            }, remainingMs + 50);
        }
        if (shouldFollowNewest) scrollToBottom(feed);
    }

    async function moderateMessage(feed, action, messageId, button, extra = {}) {
        if (!feed.moderationUrl || !messageId) return;
        button.disabled = true;
        const data = new FormData();
        data.set("csrf_token", feed.csrfToken);
        data.set("action", action);
        data.set("message_id", messageId);
        Object.entries(extra).forEach(([key, value]) => data.set(key, value));
        try {
            const response = await fetch(feed.moderationUrl, {method: "POST", body: data});
            const result = await response.json();
            if (!response.ok) throw new Error(result.detail || "The message could not be moderated.");
            if (result.action === "deleted") {
                markMessageDeleted(feed, messageId);
            } else {
                renderPinned(feed, result.pinned || null, result.duration_minutes, result.ends_at);
            }
        } catch (error) {
            window.alert(error.message);
        } finally {
            button.disabled = false;
        }
    }

    async function refreshPinned(feed) {
        if (!feed.pinnedUrl || document.hidden || feed.refreshingPinned) return;
        feed.refreshingPinned = true;
        try {
            const response = await fetch(feed.pinnedUrl, {headers: {Accept: "application/json"}, cache: "no-store"});
            if (!response.ok) return;
            const result = await response.json();
            const message = result.message || null;
            const durationMinutes = Object.hasOwn(result, "duration_minutes")
                ? (result.duration_minutes === null ? "" : String(result.duration_minutes))
                : feed.pinDurationMinutes;
            const endsAt = Object.hasOwn(result, "ends_at") ? (result.ends_at || null) : feed.pinEndsAt;
            if (message && feed.pinnedMessageId === message.id
                && feed.pinDurationMinutes === durationMinutes && feed.pinEndsAt === endsAt) return;
            renderPinned(feed, message, durationMinutes, endsAt);
        } catch (_error) {
            // Keep the last synchronized pin visible during a temporary Twitch failure.
        } finally {
            feed.refreshingPinned = false;
        }
    }

    function buildMessageRow(feed, message, tag = "article") {
        const row = makeElement(tag, `live-chat-message platform-${message.platform} kind-${message.kind}`);
        if (message.local_only) row.setAttribute("role", "alert");
        const category = window.dashboardChatFilters?.category(message) || {user: "non_subs", type: "messages"};
        row.dataset.chatUser = category.user;
        row.dataset.chatType = category.type;
        if (category.redeemMessage) row.dataset.chatRedeemMessage = 'true';
        row.dataset.chatOrigin = message.is_shared ? 'shared' : 'local';
        row.dataset.chatChannel = category.channel || 'local';
        if (message.local_preview) row.dataset.localPreview = 'true';
        row.hidden = !message.local_preview && feed.filters ? !feed.filters.allows(category) : false;
        if (message.deleted) row.classList.add("is-deleted");
        if (message.mentioned) row.classList.add("is-mentioned");
        if (message.is_bot || (message.notice_type && !message.redeemNoticeId)) row.classList.add("is-bot");
        if (messageAccents.has(message.accent)) row.classList.add(`accent-${message.accent}`);
        if (message.gigantified_emote) { row.classList.add('has-gigantified-emote'); row.dataset.chatGigantified = 'true'; }
        row.dataset.messageId = message.id;
        row.dataset.chatUserId = message.user_id || "";

        const content = makeElement("div", "live-chat-message-content");
        const heading = makeElement("div", "live-chat-message-heading");
        const platform = makeElement("span", `live-chat-platform ${message.platform}`, message.platform === "youtube" ? "YT" : "TW");
        const name = makeElement("strong", "live-chat-name", visibleMessageName(message));
        // Older dashboard history used TwitchIO's 0x-prefixed string format.
        const nameColor = typeof message.color === "string" ? message.color.replace(/^0x/i, "#") : "";
        if (/^#[0-9a-f]{6}$/i.test(nameColor)) {
            name.style.color = nameColor;
            name.dataset.chatNameColor = nameColor;
        }
        heading.appendChild(platform);

        (Array.isArray(message.badges) ? message.badges : []).forEach(badge => {
            const label = typeof badge === "string" ? badge : (badge?.title || badge?.name || "Badge");
            const url = typeof badge === "object" && typeof badge?.url === "string" ? badge.url : "";

            if (url && /^https:\/\/static-cdn\.jtvnw\.net\//.test(url)) {
                const image = makeElement("img", "live-chat-badge-image");
                image.src = url;
                image.alt = label;
                image.title = label;
                image.loading = "eager";
                image.decoding = "async";

                const sources = [[badge.url_2x, "2x"], [badge.url_4x, "4x"]]
                    .filter(([source]) => typeof source === "string" && /^https:\/\/static-cdn\.jtvnw\.net\//.test(source));
                if (sources.length) image.srcset = `${url} 1x, ${sources.map(([source, density]) => `${source} ${density}`).join(", ")}`;
                heading.appendChild(image);
            } else {
                const fallback = makeElement("span", "live-chat-badge", label);
                fallback.title = label;
                heading.appendChild(fallback);
            }
        });
        heading.appendChild(name);
        if (Number.isSafeInteger(message.bits) && message.bits > 0) {
            row.classList.add('has-bits');
        }

        let timestamp = null;
        const date = new Date(message.timestamp);
        if (!Number.isNaN(date.getTime())) {
            timestamp = makeElement("time", "live-chat-time", chatTime.format(date));
            timestamp.title = preciseChatTime.format(date);
        }

        const body = makeElement("p", "live-chat-text");
        const segments = Array.isArray(message.segments) ? message.segments : [];
        let hasBody = false;
        let actionLinked = false;
        function appendBits(amount) {
            const bits = makeElement('span', 'live-chat-bits');
            const label = `${amount.toLocaleString()} ${amount === 1 ? 'Bit' : 'Bits'}`;
            bits.title = label; bits.setAttribute('aria-label', label);
            bits.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2 22 14 12 23 2 14Z" fill="currentColor"/><path d="m12 2 0 12H2Zm0 12 10 0-10 9Z" fill="#9147ff"/></svg>';
            if (amount !== 1) bits.appendChild(makeElement('span', '', amount.toLocaleString()));
            body.appendChild(bits); hasBody = true;
        }
        function appendText(text) {
            const action = message.local_only && message.action;
            if (!actionLinked && typeof action?.label === 'string' && action.label && typeof action.url === 'string'
                && /^\/(?![\\/])[^\\\s]*$/.test(action.url) && text.includes(action.label)) {
                actionLinked = true;
                const index = text.indexOf(action.label);
                appendText(text.slice(0, index));
                const link = makeElement('a', 'live-chat-link', action.label);
                link.href = action.url; body.appendChild(link);
                appendText(text.slice(index + action.label.length)); hasBody = true;
                return;
            }
            appendLinkedText(body, text, plain => {
                let start = 0;
                if (message.bits > 0) {
                    for (const match of plain.matchAll(/\bcheer(\d+)\b/gi)) {
                        const amount = Number(match[1]);
                        if (!Number.isSafeInteger(amount) || amount <= 0) continue;
                        body.appendChild(document.createTextNode(plain.slice(start, match.index)));
                        appendBits(amount); start = match.index + match[0].length;
                    }
                }
                body.appendChild(document.createTextNode(plain.slice(start)));
            });
            if (text.trim()) hasBody = true;
        }
        const gigantifiedIndex = message.gigantified_emote ? segments.findLastIndex(segment =>
            segment?.type === 'emote' && /^https:\/\/static-cdn\.jtvnw\.net\//.test(segment.url || '')) : -1;

        if (segments.length) {
            segments.forEach((segment, index) => {
                const text = typeof segment?.text === "string" ? segment.text : "";
                if (segment?.type === 'cheermote' && message.bits > 0) {
                    const amount = Number(text.match(/(\d+)$/)?.[1]);
                    if (Number.isSafeInteger(amount) && amount > 0) { appendBits(amount); return; }
                }
                const url = typeof segment?.url === "string" ? segment.url : "";
                const trustedEmoteUrl = /^https:\/\/(?:static-cdn\.jtvnw\.net|cdn\.7tv\.app)\//.test(url);

                if (segment?.type === "gif" && /^https:\/\/[^/\s]+\//i.test(url)) {
                    const gif = makeElement("img", "live-chat-gif");
                    gif.src = url;
                    gif.alt = text || "GIF";
                    gif.title = 'GIF';
                    gif.loading = 'lazy'; gif.decoding = 'async'; gif.referrerPolicy = 'no-referrer';
                    gif.addEventListener('error', () => gif.replaceWith(makeElement('span', 'live-chat-gif-fallback', 'GIF unavailable')), {once: true});
                    body.appendChild(gif);
                    hasBody = true;
                } else if (segment?.type === "emote" && trustedEmoteUrl) {
                    const emote = makeElement("img", "live-chat-emote");
                    const gigantified = index === gigantifiedIndex;
                    emote.src = gigantified ? url.replace(/\/2\.0$/, '/3.0') : url;
                    if (!gigantified) emote.srcset = emoteSrcset(url);
                    if (gigantified) {
                        emote.dataset.gigantifiedEmote = 'true';
                        if (feed.filters?.gigantified?.() ?? true) emote.classList.add('is-gigantified');
                    }
                    emote.alt = text;
                    emote.title = segment.provider ? `${text} (${segment.provider})` : text;
                    emote.loading = "eager";
                    emote.decoding = "async";
                    body.appendChild(emote);
                    hasBody = true;
                } else {
                    appendText(text);
                }
            });
        } else {
            appendText(message.message || '');
        }

        if (message.is_shared) {
            const source = makeElement("span", "live-chat-source", `From ${message.source_channel_name || message.source_channel_login || message.source_channel_id || 'another channel'}`);
            source.title = "Shared Chat source channel";
            heading.appendChild(source);
        }
        content.appendChild(heading);
        if (message.notice) {
            if (message.notice_type) row.dataset.noticeType = message.notice_type;
            const notice = makeElement("div", "live-chat-notice");
            let noticeLabel = message.notice_label;
            if (message.notice_type === 'watch_streak') {
                row.classList.add('has-watch-streak');
                const icon = makeElement('span', 'live-chat-notice-icon'); icon.setAttribute('aria-hidden', 'true');
                icon.innerHTML = '<svg viewBox="0 0 24 24"><path d="M12 2c1 5-3 6-3 10-2-1-3-3-3-3-2 3-3 5-3 7a9 9 0 0 0 18 0c0-5-5-10-9-14Z"/><path d="M12 13c-3 3-3 5-1 7 3 1 5-2 1-7Z"/></svg>';
                notice.appendChild(icon);
                noticeLabel = Number.isSafeInteger(message.watch_streak) && message.watch_streak > 0
                    ? `${message.watch_streak.toLocaleString()} watch streak` : 'Watch streak';
            }
            if (noticeLabel) notice.appendChild(makeElement("strong", "live-chat-notice-label", noticeLabel));
            if (message.notice_type === 'watch_streak') {
                notice.appendChild(makeElement('span', 'live-chat-notice-separator', '·'));
            }
            if (message.notice_type === 'watch_streak' && hasBody) notice.appendChild(body);
            else if (message.notice_type !== 'announcement' || !hasBody) {
                const text = makeElement('span', 'live-chat-notice-text');
                appendLinkedText(text, message.notice); notice.appendChild(text);
            }
            content.appendChild(notice);
        }
        if (hasBody && message.notice_type !== 'watch_streak') content.appendChild(body);
        if (timestamp) content.appendChild(timestamp);
        row.appendChild(content);
        if (!message.deleted && !message.test_mode && !message.local_only && (!message.notice || message.redeemNoticeId) && message.platform === "twitch" && feed.moderationUrl) {
            const actions = makeElement("div", "live-chat-message-actions");
            const reply = makeElement("button", "live-chat-message-action reply", "↩");
            reply.type = "button";
            reply.title = "Reply to message";
            reply.setAttribute("aria-label", `Reply to ${visibleMessageName(message)}`);
            reply.addEventListener("click", () => {
                document.dispatchEvent(new CustomEvent("dashboard-chat-reply", {detail: {
                    messageId: message.id,
                    name: visibleMessageName(message),
                    username: message.username || "",
                    displayName: message.display_name || "",
                    message: message.message || ""
                }}));
            });
            const pin = makeElement("button", "live-chat-message-action pin", "⭐");
            pin.type = "button";
            pin.title = "Pin message";
            pin.setAttribute("aria-label", "Pin message");
            pin.addEventListener("click", () => moderateMessage(feed, "pin", message.id, pin));
            const remove = makeElement("button", "live-chat-message-action delete", "🗑");
            remove.type = "button";
            remove.title = "Delete message";
            remove.setAttribute("aria-label", "Delete message");
            remove.addEventListener("click", () => moderateMessage(feed, "delete", message.id, remove));
            actions.append(reply, pin, remove);
            row.appendChild(actions);
        }
        return row;
    }

    window.renderDashboardCommandRow = message => buildMessageRow({}, message, "li");

    function matchRedemption(feed, message) {
        if (!feed.pendingRedemptions || message.platform !== "twitch" || message.is_shared || message.deleted
            || !message.reward_id || !message.user_id) return null;
        const input = message.message?.trim();
        if (!input) return null;
        const notice = message.notice_type === "redemption";
        const time = Date.parse(message.timestamp);
        if (!Number.isFinite(time)) return null;
        let match = null;
        let closest = Infinity;
        for (const [row, candidate] of feed.pendingRedemptions) {
            if (row.classList.contains("is-deleted") || (candidate.notice_type === "redemption") === notice
                || candidate.reward_id !== message.reward_id || candidate.user_id !== message.user_id
                || candidate.message.trim() !== input) continue;
            const distance = Math.abs(time - Date.parse(candidate.timestamp));
            if (distance <= 10000 && distance < closest) {
                closest = distance;
                match = [row, candidate];
            }
        }
        if (!match) return {pending: true};
        const [row, candidate] = match;
        feed.pendingRedemptions.delete(row);
        const chat = notice ? candidate : message;
        const reward = notice ? message : candidate;
        return {row, message: {...chat, redeemNoticeId: reward.id, notice: reward.notice,
            notice_type: reward.notice_type, notice_label: reward.notice_label}};
    }

    function forgetMessage(feed, row) {
        feed.merger?.forget(row);
        feed.pendingRedemptions?.delete(row);
        feed.seen.delete(row.dataset.messageId);
        if (row.dataset.redeemNoticeId) feed.seen.delete(row.dataset.redeemNoticeId);
    }

    function rowAllowed(feed, row) {
        return row.dataset.localPreview === 'true' || !feed.filters || feed.filters.allows({
            user: row.dataset.chatUser, type: row.dataset.chatType, origin: row.dataset.chatOrigin || 'local',
            channel: row.dataset.chatChannel || 'local', gigantified: row.dataset.chatGigantified === 'true',
            redeemMessage: row.dataset.chatRedeemMessage === 'true'
        });
    }

    function renderMessage(feed, message) {
        if (!message || !message.id) return;
        if (message.deleted) markMessageDeleted(feed, message.id);
        if (feed.seen.has(message.id)) return;
        const shouldFollowNewest = atNewest(feed);
        const previousFirst = feed.newestFirst && !shouldFollowNewest
            ? feed.element.querySelector(".live-chat-message") : null;
        const previousFirstTop = previousFirst?.getBoundingClientRect().top;
        feed.seen.add(message.id);
        feed.element.querySelector(".compact-empty-state")?.remove();

        const redemption = matchRedemption(feed, message);
        const row = buildMessageRow(feed, redemption?.message || message);
        if (redemption?.row) {
            row.dataset.redeemNoticeId = redemption.message.redeemNoticeId;
            feed.merger?.forget(redemption.row);
            redemption.row.replaceWith(row);
        } else if (feed.newestFirst) feed.element.prepend(row);
        else feed.element.appendChild(row);
        if (redemption?.pending) feed.pendingRedemptions.set(row, message);
        feed.merger?.track(row);
        window.dashboardNameColors?.apply(row.querySelector(".live-chat-name"));

        feed.followRowObserver?.disconnect();

        if (!redemption?.row) {
            const messages = [...feed.element.querySelectorAll(".live-chat-message:not(.is-activity-removing)")];
            while (messages.length > feed.maxMessages) {
                const oldest = feed.newestFirst ? messages.pop() : messages.shift();
                if (!oldest) break;
                forgetMessage(feed, oldest);
                if (feed.newestFirst && window.dashboardActivityMotion) window.dashboardActivityMotion.remove(feed.element, oldest);
                else oldest.remove();
            }
        }

        if (shouldFollowNewest) {
            feed.followNewest = true;
            scrollToNewest(feed);
            if ("ResizeObserver" in window) {
                if (!feed.followRowObserver) {
                    feed.followRowObserver = new ResizeObserver(() => {
                        if (feed.followNewest) scrollToNewest(feed);
                    });
                }
                feed.followRowObserver.observe(row);
            }
            row.querySelectorAll("img").forEach(image => {
                if (!image.complete) image.addEventListener("load", () => {
                    if (feed.followNewest) scrollToNewest(feed);
                }, {once: true});
            });
        } else {
            feed.followNewest = false;
            if (feed.newestFirst && previousFirst?.isConnected) {
                const offset = previousFirst.getBoundingClientRect().top - previousFirstTop;
                if (offset) feed.element.scrollTop += offset;
            }
            if (!row.hidden && (!redemption?.row || redemption.row.hidden)) feed.hasUnseenMessages = true;
            updateJumpButton(feed);
        }
    }

    function attachTestNotices(feed) {
        if (!window.dashboardChatDebug) return () => {};
        const handler = event => {
            if (event.detail?.test_mode && event.detail.platform === "twitch") renderMessage(feed, event.detail);
        };
        document.addEventListener("dashboard-chat-test-notice", handler);
        return () => document.removeEventListener("dashboard-chat-test-notice", handler);
    }

    // A small independent feed for preview chats: no global filters, moderation,
    // platform selection, polling, or dashboard message history.
    window.createTwitchPreviewFeed = element => {
        let closed = false;
        const jumpButton = createJumpButton();
        element.parentNode.appendChild(jumpButton);
        const feed = {element, jumpButton, seen: new Set(), maxMessages: 150,
            newestFirst: false, followNewest: true, hasUnseenMessages: false};
        const removeTestNotices = attachTestNotices(feed);
        const jump = () => { feed.followNewest = true; scrollToNewest(feed); };
        const scroll = () => { feed.followNewest = atNewest(feed); updateJumpButton(feed); };
        jumpButton.addEventListener("click", jump);
        element.addEventListener("scroll", scroll, {passive: true});
        return {
            receive(payload) {
                if (closed) return;
                if (payload.type === "message") renderMessage(feed, payload.message);
                else {
                    element.querySelectorAll(".live-chat-message").forEach(row => {
                        if (payload.type === "clear" || (payload.type === "message_delete" && row.dataset.messageId === payload.id)
                            || (payload.type === "clear_user_messages" && row.dataset.chatUserId === payload.user_id)) {
                            feed.seen.delete(row.dataset.messageId); row.remove();
                        }
                    });
                    updateJumpButton(feed);
                }
            },
            destroy() {
                if (closed) return;
                closed = true;
                removeTestNotices();
                feed.followNewest = false;
                feed.followRowObserver?.disconnect();
                window.cancelAnimationFrame(feed.scrollFrame);
                element.removeEventListener("scroll", scroll);
                jumpButton.removeEventListener("click", jump);
                feed.seen.clear(); jumpButton.remove();
            }
        };
    };

    document.querySelectorAll("[data-live-chat-feed]").forEach(element => {
        const combinedChat = element.classList.contains("dashboard-chat-feed");
        const shell = makeElement("div", "live-chat-feed-shell");
        element.parentNode.insertBefore(shell, element);
        shell.appendChild(element);

        const connectionStatus = element.dataset.connectionStatusTarget
            ? document.querySelector(element.dataset.connectionStatusTarget)
            : null;
        let connectionFadeTimer = null;
        const feed = {
            element,
            newestFirst: element.dataset.newestFirst === "true",
            seen: new Set(),
            pendingRedemptions: combinedChat ? new Map() : null,
            maxMessages: Number(element.dataset.maxMessages || 100),
            hasUnseenMessages: false,
            followNewest: true,
            followRowObserver: null,
            moderationUrl: element.dataset.moderationUrl || "",
            pinnedUrl: element.dataset.pinnedUrl || "",
            csrfToken: element.dataset.csrfToken || "",
            pinnedMessageId: "",
            deletedPinIds: new Set(),
            pinEndsAt: null,
            pinExpiryTimer: null,
            pinnedContainer: element.dataset.pinnedUrl ? makeElement("aside", "live-chat-pinned") : null,
            connectionStatus,
            jumpButton: createJumpButton(element.dataset.newestFirst === "true")
        };
        function showConnectionStatus(connected) {
            if (!connectionStatus) return;
            window.clearTimeout(connectionFadeTimer);
            window.clearTimeout(connectionStatus._connectionFadeTimer);
            connectionStatus.dataset.connectionState = connected ? "connected" : "disconnected";
            connectionStatus.className = `chat-send-status ${connected ? "success" : "error"}`;
            connectionStatus.textContent = connected ? "Connected" : "Not connected";
            if (connected) {
                connectionFadeTimer = window.setTimeout(() => connectionStatus.classList.add("is-fading"), 3000);
                connectionStatus._connectionFadeTimer = connectionFadeTimer;
            }
        }
        const refreshFilters = () => {
            const followNewest = feed.followNewest;
            const rows = element.querySelectorAll(".live-chat-message");
            let anchor, anchorTop;
            if (!followNewest) {
                const viewportTop = element.getBoundingClientRect().top;
                for (const row of rows) {
                    if (row.hidden) continue;
                    const bounds = row.getBoundingClientRect();
                    if (bounds.bottom <= viewportTop) continue;
                    anchor = row;
                    anchorTop = bounds.top;
                    break;
                }
            }
            const gigantified = feed.filters?.gigantified?.() ?? true;
            const resizeEmotes = gigantified !== feed.gigantifiedEnabled;
            feed.gigantifiedEnabled = gigantified;
            rows.forEach(row => {
                const hidden = !rowAllowed(feed, row);
                if (row.hidden !== hidden) row.hidden = hidden;
                if (resizeEmotes && row.dataset.chatGigantified === 'true') {
                    for (const emote of row.querySelectorAll('[data-gigantified-emote]')) {
                        emote.classList.toggle('is-gigantified', gigantified);
                    }
                }
            });
            feed.merger?.refresh();
            if (followNewest) scrollToNewest(feed);
            else if (anchor && !anchor.hidden) {
                const offset = anchor.getBoundingClientRect().top - anchorTop;
                if (offset) element.scrollTop += offset;
            }
            updateJumpButton(feed);
        };
        feed.filters = element.dataset.mirrorChatPreferences !== undefined
            ? window.dashboardChatFilters?.attachMirror(refreshFilters)
            : window.dashboardChatFilters?.attach(element, refreshFilters);
        feed.merger = combinedChat ? window.createChatMessageMerger?.({
            allows: row => rowAllowed(feed, row),
            onChange: () => { if (feed.followNewest) scrollToNewest(feed); }
        }) : null;
        if (feed.merger) {
            const onConfirmedSend = event => feed.merger.register(event.detail);
            document.addEventListener("dashboard-chat-send-confirmed", onConfirmedSend);
            window.addEventListener("beforeunload", () => {
                document.removeEventListener("dashboard-chat-send-confirmed", onConfirmedSend); feed.merger.destroy();
            }, {once: true});
        }
        feed.jumpButton.addEventListener("click", () => {
            feed.hasUnseenMessages = false;
            feed.followNewest = true;
            scrollToNewest(feed);
        });
        ["wheel", "touchmove"].forEach(eventName => {
            element.addEventListener(eventName, () => { feed.followNewest = false; }, {passive: true});
        });
        element.addEventListener("pointerdown", event => {
            if (event.target === element) feed.followNewest = false;
        }, {passive: true});
        element.addEventListener("scroll", () => {
            if (atNewest(feed)) feed.followNewest = true;
            updateJumpButton(feed);
        }, {passive: true});
        if (feed.pinnedContainer) {
            feed.pinnedContainer.hidden = true;
            shell.insertBefore(feed.pinnedContainer, element);
            refreshPinned(feed);
            window.setInterval(() => refreshPinned(feed), 2000);
        }
        shell.appendChild(feed.jumpButton);
        if ("ResizeObserver" in window) {
            new ResizeObserver(() => {
                if (feed.followNewest) scrollToNewest(feed);
            }).observe(element);
        }

        const youtubeStatus = makeElement("p", "chat-send-status");
        youtubeStatus.setAttribute("role", "status");
        youtubeStatus.setAttribute("aria-live", "polite");
        youtubeStatus.hidden = true;
        shell.parentNode.insertBefore(youtubeStatus, shell);
        let youtubeState = null;
        let youtubeNoticeTimer;
        function showYoutubeStatus(state) {
            const alreadyConnected = youtubeState?.receiving && !youtubeState.reauth_required && youtubeState.linked;
            youtubeState = state;
            const connected = state.linked && state.receiving && !state.reauth_required;
            if (connected && alreadyConnected) return;
            clearTimeout(youtubeNoticeTimer);
            youtubeStatus.hidden = !state.linked && !state.reauth_required;
            youtubeStatus.className = "chat-send-status youtube-chat-status " + (connected ? "success" : "error");
            youtubeStatus.textContent = state.reauth_required
                ? "YouTube disconnected — the channel owner needs to reauthorize YouTube in the dashboard."
                : state.receiving ? "YouTube connected"
                : "YouTube disconnected — " + (state.detail || "Waiting for a livestream.");
            if (connected) {
                youtubeNoticeTimer = setTimeout(() => { youtubeStatus.hidden = true; }, 2500);
            }
        }
        const source = new EventSource(element.dataset.streamUrl);
        const clearStorageKey = combinedChat && element.dataset.channelId
            ? `ratsboombot:chat-cleared-at:${element.dataset.channelId}` : null;
        let localClearAt = null;
        if (clearStorageKey) {
            try {
                const saved = Number(window.localStorage.getItem(clearStorageKey));
                if (Number.isFinite(saved) && saved > 0) localClearAt = saved;
            } catch (_) { /* Storage is optional. */ }
        }
        let receivingHistory = true;
        source.addEventListener("open", () => { receivingHistory = true; });
        source.addEventListener("history-complete", () => { receivingHistory = false; });

        function clearRows(platform) {
            element.querySelectorAll(platform === "both" ? ".live-chat-message" : ".live-chat-message.platform-twitch").forEach(row => {
                forgetMessage(feed, row);
                row.remove();
            });
            feed.followRowObserver?.disconnect();
            feed.followRowObserver = null;
            updateJumpButton(feed);
        }
        source.addEventListener("youtube-status", event => {
            try {
                const state = JSON.parse(event.data);
                showYoutubeStatus(state);
                document.dispatchEvent(new CustomEvent("youtube-chat-status", {detail: state}));
            } catch (_) {}
        });
        source.addEventListener('access-revoked', () => {
            source.close();
            element.replaceChildren(makeElement('p', 'live-chat-status', element.dataset.mirrorChatPreferences !== undefined ? 'This OBS dock URL has expired. Copy the current URL from Settings.' : 'Channel access ended. Return to My account.'));
        });
        if (combinedChat) {
            const clearLocalChat = () => {
                localClearAt = Date.now();
                if (clearStorageKey) {
                    try { window.localStorage.setItem(clearStorageKey, String(localClearAt)); } catch (_) { /* Storage is optional. */ }
                }
                feed.hasUnseenMessages = false;
                feed.followNewest = true;
                clearRows("both");
                scrollToNewest(feed);
            };
            document.addEventListener("dashboard-chat-clear-local", clearLocalChat);
            window.addEventListener("beforeunload", () => document.removeEventListener("dashboard-chat-clear-local", clearLocalChat), {once: true});
            const removeTestNotices = attachTestNotices(feed);
            window.addEventListener("beforeunload", removeTestNotices, {once: true});
            let localErrorSequence = 0;
            const onSendError = event => renderMessage(feed, {
                id: `local-error:${++localErrorSequence}`, platform: event.detail.platform, kind: "send-error",
                local_only: true, is_bot: true, display_name: `${event.detail.platform === "youtube" ? "YouTube" : "Twitch"} send error · Only you`, message: event.detail.message,
                timestamp: new Date().toISOString()
            });
            document.addEventListener("dashboard-chat-send-error", onSendError);
            window.addEventListener("beforeunload", () => document.removeEventListener("dashboard-chat-send-error", onSendError), {once: true});
            const showNotice = (detail, audience) => renderMessage(feed, {
                id: `local-notice:${++localErrorSequence}`, platform: 'twitch', kind: 'notice',
                local_only: true, is_bot: true, display_name: `RatsBoomBot · ${audience}`, message: detail.message, action: detail.action,
                timestamp: new Date().toISOString()
            });
            const onNotice = event => showNotice(event.detail, 'Only you');
            document.addEventListener('dashboard-chat-notice', onNotice);
            window.addEventListener('beforeunload', () => document.removeEventListener('dashboard-chat-notice', onNotice), {once: true});
            source.addEventListener('dashboard-chat-notice', event => showNotice(JSON.parse(event.data), 'Dashboard only'));
        }
        source.addEventListener("chat-participants", event => {
            try {
                feed.filters?.participants?.(JSON.parse(event.data));
                window.dispatchEvent(new CustomEvent('dashboard-stream-participants-changed'));
            } catch (_) {}
        });
        source.addEventListener("chat-preferences", event => {
            if (element.dataset.mirrorChatPreferences !== undefined) {
                feed.filters?.update(JSON.parse(event.data));
            }
        });
        source.onopen = () => showConnectionStatus(true);
        source.onerror = () => showConnectionStatus(false);
        source.addEventListener("error", () => {
            if (youtubeState?.linked && !youtubeState.reauth_required)
                showYoutubeStatus({...youtubeState, receiving: false, detail: "Connection to the bot lost; reconnecting automatically."});
        });
        source.addEventListener("chat-clear", event => {
            const {platform} = JSON.parse(event.data);
            if (!["twitch", "both"].includes(platform)) return;
            clearRows(platform);
        });
        source.onmessage = event => {
            try {
                const message = JSON.parse(event.data);
                if (receivingHistory && localClearAt !== null && Date.parse(message?.timestamp) <= localClearAt) return;
                renderMessage(feed, message);
            } catch (error) {
                console.error("Unable to render live-chat message", error);
            }
        };
        if (window.dashboardChatDebug && combinedChat) {
            const onTestMessage = event => renderMessage(feed, event.detail);
            document.addEventListener("dashboard-chat-test-message", onTestMessage);
            window.addEventListener("beforeunload", () => document.removeEventListener("dashboard-chat-test-message", onTestMessage), {once: true});
        }
        window.addEventListener("beforeunload", () => source.close(), {once: true});
    });
})();
