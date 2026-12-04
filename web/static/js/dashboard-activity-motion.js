(() => {
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
    const initialized = new WeakSet();
    const tabs = new WeakMap();
    const follows = new WeakMap();
    const rows = container => [...container.querySelectorAll("[data-activity-key], [data-message-id]")]
        .filter(row => !row.hidden && !row.classList.contains("is-activity-removing"));
    const key = row => row.dataset.activityKey || row.dataset.messageId;
    const visible = container => !container.closest("[hidden]");

    function highlight(row, delay = 0) {
        if (reduced.matches) return;
        row.style.setProperty("--entry-highlight-delay", `${delay}ms`);
        row.classList.add("is-new-entry");
        window.setTimeout(() => row.classList.remove("is-new-entry"), delay + 950);
    }

    function cancelScroll(container) {
        window.cancelAnimationFrame(follows.get(container));
    }

    function preserveScroll(container, following, duration) {
        cancelScroll(container);
        let anchor, anchorTop;
        if (!following) {
            const top = container.getBoundingClientRect().top;
            for (const row of rows(container)) {
                const rect = row.getBoundingClientRect();
                if (rect.bottom <= top) continue;
                anchor = row;
                anchorTop = rect.top;
                break;
            }
        }
        const until = performance.now() + duration;
        const follow = now => {
            if (!container.isConnected) return;
            if (following) {
                if (container.scrollTop) container.scrollTop = 0;
            } else if (anchor?.isConnected) {
                const offset = anchor.getBoundingClientRect().top - anchorTop;
                if (offset) container.scrollTop += offset;
            }
            if (now < until) follows.set(container, window.requestAnimationFrame(follow));
        };
        // A user's scroll gesture takes precedence over animation anchoring.
        const cancel = () => cancelScroll(container);
        container.addEventListener("wheel", cancel, {once: true, passive: true});
        container.addEventListener("touchstart", cancel, {once: true, passive: true});
        follows.set(container, window.requestAnimationFrame(follow));
        window.setTimeout(() => {
            container.removeEventListener("wheel", cancel);
            container.removeEventListener("touchstart", cancel);
        }, duration + 50);
    }

    function measureRow(row) {
        const height = row.getBoundingClientRect().height;
        if (!height) return null;
        const {paddingTop, paddingBottom} = window.getComputedStyle(row);
        return {height, paddingTop, paddingBottom};
    }

    function animateRow(row, measurement, removing, delay = 0) {
        if (!measurement) {
            if (removing) row.remove();
            return;
        }
        row.classList.remove("is-activity-appearing", "is-activity-removing");
        row.style.setProperty("--activity-row-height", `${measurement.height}px`);
        row.style.setProperty("--activity-padding-top", measurement.paddingTop);
        row.style.setProperty("--activity-padding-bottom", measurement.paddingBottom);
        row.style.setProperty("--activity-motion-delay", `${delay}ms`);
        row.classList.add(removing ? "is-activity-removing" : "is-activity-appearing");
        if (!removing) highlight(row, delay);
        if (removing) {
            row.inert = true;
            row.setAttribute("aria-hidden", "true");
        }
        const finish = () => {
            row.removeEventListener("animationend", ended);
            if (removing) row.remove();
            else row.classList.remove("is-activity-appearing");
        };
        const ended = event => { if (event.target === row) finish(); };
        row.addEventListener("animationend", ended);
        // Also finish if the tab becomes hidden or reduced motion changes mid-animation.
        window.setTimeout(finish, delay + 420);
    }

    function reconcile(container, render) {
        const previous = rows(container);
        const oldKeys = new Set(previous.map(key));
        const shouldAnimate = initialized.has(container) && visible(container) && !reduced.matches;
        initialized.add(container);
        render();
        if (!shouldAnimate) return;
        const current = rows(container);
        const currentByKey = new Map(current.map(row => [key(row), row]));
        const added = current.filter(row => !oldKeys.has(key(row)));
        const removed = [];
        let next = null;
        for (let index = previous.length - 1; index >= 0; index--) {
            const row = previous[index];
            const survivor = currentByKey.get(key(row));
            if (survivor) next = survivor;
            else removed.push({row, next});
        }
        const list = container.querySelector(".activity-list") || container;
        const empty = removed.length ? container.querySelector(".compact-empty-state") : null;
        if (empty) empty.hidden = true;
        removed.reverse();
        for (const {row, next} of removed) {
            list.insertBefore(row, next?.parentElement === list ? next : null);
        }
        const exitMeasurements = removed.map(({row}) => measureRow(row));
        const entryMeasurements = added.map(measureRow);
        removed.forEach(({row}, index) => animateRow(row, exitMeasurements[index], true, Math.min(index * 45, 450)));
        added.forEach((row, index) => animateRow(row, entryMeasurements[index], false, Math.min(index * 45, 450)));
        if (empty) window.setTimeout(() => { if (empty.isConnected) empty.hidden = false; }, 870);
        return added.length || removed.length ? 870 : 0;
    }

    function remove(container, row) {
        if (!row || row.classList.contains("is-activity-removing")) return;
        const following = container.scrollTop <= 24;
        if (!visible(container) || reduced.matches) { row.remove(); return; }
        animateRow(row, measureRow(row), true);
        preserveScroll(container, following, 420);
    }

    function switchTab(panel) {
        tabs.get(panel)?.cancel();
        if (reduced.matches || !panel.animate) return;
        tabs.set(panel, panel.animate([
            {opacity: 0, transform: "perspective(600px) rotateX(-8deg) translateY(-6px)", transformOrigin: "top center"},
            {opacity: 1, transform: "none", transformOrigin: "top center"}
        ], {duration: 220, easing: "cubic-bezier(.2,.8,.2,1)"}));
    }

    window.dashboardActivityMotion = {reconcile, remove, switchTab, preserveScroll, cancelScroll, highlight};
})();
