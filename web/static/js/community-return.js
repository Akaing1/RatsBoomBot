// Never restore a snapshot of a withdrawn listing after leaving this page.
window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
});
document.addEventListener('visibilitychange', () => {
    if (document.hidden) document.querySelector(".directory").style.visibility = "hidden";
    else location.reload();
});
