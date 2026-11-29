(() => {
    const dialog = document.querySelector("[data-raid-browser]");
    const form = dialog?.querySelector("[data-raid-browser-search]");
    const queueSelect = document.querySelector("[data-queue-next-select]");
    if ((!form && !queueSelect) || !HTMLElement.prototype.showPopover) return;
    const selects = [...(form?.querySelectorAll("select") || [])];
    if (queueSelect) selects.push(queueSelect);
    const raidControls = [];
    let opened = null;

    function close(restoreFocus = false) {
        if (!opened) return;
        const control = opened;
        opened = null;
        control.popup.hidePopover();
        control.popup.hidden = true;
        control.trigger.setAttribute("aria-expanded", "false");
        if (restoreFocus) control.trigger.focus({preventScroll: true});
    }

    for (const select of selects) {
        const queueCount = select === queueSelect;
        const trigger = document.createElement("button");
        trigger.type = "button";
        trigger.className = queueCount ? "raid-browser-select-trigger queue-next-trigger" : "raid-browser-select-trigger";
        trigger.setAttribute("role", "combobox");
        trigger.setAttribute("aria-haspopup", "listbox");
        trigger.setAttribute("aria-expanded", "false");
        const popup = document.createElement("div");
        popup.className = "raid-browser-tag-dropdown raid-browser-category-options raid-browser-select-options";
        popup.id = queueCount ? "queue-next-options" : `raid-browser-select-${select.name}`;
        popup.setAttribute("popover", "manual");
        popup.setAttribute("role", "listbox");
        popup.hidden = true;
        const label = select.getAttribute("aria-label") || select.closest("label")?.firstChild?.textContent.trim() || select.name;
        popup.setAttribute("aria-label", label);
        trigger.setAttribute("aria-controls", popup.id);
        if (queueCount) {
            select.before(trigger);
        } else {
            const wrapper = document.createElement("span");
            wrapper.className = "raid-browser-select";
            select.before(wrapper);
            wrapper.append(trigger, select);
        }
        select.dataset.customSelect = "true";
        select.tabIndex = -1;
        select.setAttribute("aria-hidden", "true");
        const host = queueCount ? document.body : dialog;
        host.append(popup);
        const control = {trigger, popup, host};
        if (!queueCount) raidControls.push(control);

        function sync() {
            const text = select.selectedOptions[0]?.textContent || "";
            trigger.textContent = queueCount ? "" : text;
            trigger.title = queueCount ? label : text;
            trigger.setAttribute("aria-label", `${label}: ${text}`);
            trigger.disabled = select.disabled;
            if (opened === control) close();
        }
        function open() {
            if (select.disabled || (!queueCount && !dialog.open)) return;
            close();
            popup.replaceChildren();
            for (const option of select.options) {
                if (option.hidden) continue;
                const button = document.createElement("button");
                button.type = "button";
                button.setAttribute("role", "option");
                button.setAttribute("aria-selected", String(option.selected));
                button.textContent = option.textContent;
                button.disabled = option.disabled || option.parentElement.disabled === true;
                button.addEventListener("click", () => {
                    select.value = option.value;
                    close(true);
                    sync();
                    select.dispatchEvent(new Event("change", {bubbles: true}));
                });
                popup.append(button);
            }
            const rect = trigger.getBoundingClientRect();
            const below = window.innerHeight - rect.bottom - 12;
            const above = rect.top - 12;
            popup.style.width = queueCount ? "max-content" : `${rect.width}px`;
            popup.style.maxHeight = "none";
            popup.hidden = false;
            popup.showPopover();
            const preferredSpace = queueCount ? popup.getBoundingClientRect().height : 120;
            const upward = below < preferredSpace && above > below;
            const available = upward ? above : below;
            const useViewport = queueCount && preferredSpace > available;
            const height = useViewport ? window.innerHeight - 16 : queueCount ? available : Math.max(60, Math.min(280, available));
            const top = useViewport ? Math.max(8, Math.min(rect.bottom + 4, window.innerHeight - preferredSpace - 8)) : rect.bottom + 4;
            Object.assign(popup.style, {
                left: queueCount ? "auto" : `${rect.left}px`,
                right: queueCount ? `${window.innerWidth - rect.right}px` : "auto",
                maxHeight: `${height}px`,
                top: upward && !useViewport ? "auto" : `${top}px`,
                bottom: upward && !useViewport ? `${window.innerHeight - rect.top + 4}px` : "auto"});
            opened = control;
            trigger.setAttribute("aria-expanded", "true");
            (popup.querySelector('[aria-selected="true"]:not(:disabled)') || popup.querySelector("button:not(:disabled)"))?.focus();
        }
        trigger.addEventListener("click", () => opened === control ? close(true) : open());
        trigger.addEventListener("keydown", event => {
            if (["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); open(); }
        });
        popup.addEventListener("keydown", event => {
            if (event.key === "Escape") {
                event.preventDefault(); event.stopImmediatePropagation(); close(true); return;
            }
            if (event.key === "Tab") { close(true); return; }
            if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
            event.preventDefault();
            const options = [...popup.querySelectorAll("button:not(:disabled)")];
            const current = options.indexOf(document.activeElement);
            const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
                : Math.max(0, Math.min(options.length - 1, current + (event.key === "ArrowDown" ? 1 : -1)));
            options[next]?.focus(); options[next]?.scrollIntoView({block: "nearest"});
        });
        select.addEventListener("change", sync);
        new MutationObserver(sync).observe(select, {subtree: true, childList: true, attributes: true,
            attributeFilter: ["disabled", "label", "value", "selected"]});
        control.sync = sync;
        sync();
    }
    document.addEventListener("pointerdown", event => {
        if (opened && !opened.popup.contains(event.target) && !opened.trigger.contains(event.target)) close();
    });
    document.addEventListener("focusout", event => {
        if (opened && !opened.popup.contains(event.relatedTarget) && event.relatedTarget !== opened.trigger) close();
    });
    dialog?.addEventListener("close", () => { if (opened?.host === dialog) close(); });
    document.addEventListener("scroll", event => { if (opened && event.target !== opened.popup) close(); }, true);
    window.addEventListener("resize", () => close());
    form?.addEventListener("reset", () => requestAnimationFrame(() => raidControls.forEach(control => control.sync())));
})();
