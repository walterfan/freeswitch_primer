// The theme resets the open branches when it highlights the current page.
window.addEventListener('load', () => {
    for (const item of document.querySelectorAll('.wy-menu-vertical li.official-default-open')) {
        item.classList.add('current');
        item.setAttribute('aria-expanded', 'true');
    }
}, { once: true });
