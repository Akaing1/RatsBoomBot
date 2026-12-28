(() => {
    const panel = document.querySelector(".activity-gamble");
    const opener = panel.querySelector("[data-bet-all]");
    const dialog = panel.querySelector(".gamble-confirm");
    const controls = panel.querySelectorAll("button");
    let pending = false;

    function reset() {
        pending = false;
        controls.forEach(button => { button.disabled = false; });
        opener.disabled = !dialog.showModal || !/^[1-9][0-9]*$/.test(dialog.querySelector("[name=confirmed_amount]").value);
    }

    opener.addEventListener("click", () => dialog.showModal());
    dialog.querySelector("[data-cancel-bet]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => {
        if (pending) event.preventDefault();
    });
    panel.addEventListener("submit", event => {
        if (pending || (dialog.contains(event.target) && !dialog.open)) {
            event.preventDefault();
            return;
        }
        pending = true;
        controls.forEach(button => { button.disabled = true; });
    });
    window.addEventListener("pageshow", event => {
        if (event.persisted) {
            dialog.close();
            reset();
        }
    });
    reset();
})();
