const chatterTabs = () => document.querySelectorAll("[data-chatter-tab]");
function selectChatterTab(selected) {
    chatterTabs().forEach((button) => {
        const active = button.dataset.chatterTab === selected;
        button.classList.toggle("active", active);
        button.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll("[data-chatter-panel]").forEach((panel) => {
        panel.hidden = panel.dataset.chatterPanel !== selected;
    });
}
document.addEventListener("click", event => {
    const tab = event.target.closest("[data-chatter-tab]");
    if (tab) selectChatterTab(tab.dataset.chatterTab);
});
function resolveChatterTab(value) {
    return ["shop", "gamble", "craft", "sell"].includes(value) && Array.from(chatterTabs()).some(tab => tab.dataset.chatterTab === "activity") ? "activity" : value;
}
const selectedTab = resolveChatterTab(new URLSearchParams(window.location.search).get("tab") || window.location.hash.slice(1));
if (selectedTab && Array.from(chatterTabs()).some((tab) => tab.dataset.chatterTab === selectedTab)) {
    selectChatterTab(selectedTab);
}

window.addEventListener("hashchange", () => {
    const selected = resolveChatterTab(window.location.hash.slice(1));
    if (Array.from(chatterTabs()).some((tab) => tab.dataset.chatterTab === selected)) {
        selectChatterTab(selected);
    }
});

// Keep the visible and keyboard order together on narrow Activity screens.
const narrow = window.matchMedia("(max-width: 600px)");
function positionShopShortcuts() {
    const shortcuts = document.querySelector(".activity-panel .shop-shortcuts");
    const gamble = document.querySelector(".activity-panel .activity-gamble");
    const shop = document.querySelector(".activity-shop");
    if (!shortcuts || !gamble || !shop) return;
    const target = narrow.matches ? gamble : shop.querySelector(":scope > section");
    if (target && target.previousElementSibling !== shortcuts) target.before(shortcuts);
}
positionShopShortcuts();
narrow.addEventListener("change", positionShopShortcuts);
document.addEventListener("viewer-content", positionShopShortcuts);
