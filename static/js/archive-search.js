(() => {
    const input = document.querySelector('.site-search input[name="search"]');
    const results = document.getElementById('archiveResults');
    if (!input || !results) return;

    let timer;
    let pending;

    async function search(url) {
        const controller = new AbortController();
        pending = controller;
        try {
            const response = await fetch(url, { signal: controller.signal });
            if (!response.ok || response.redirected) throw new Error('Archive unavailable');
            const page = new DOMParser().parseFromString(await response.text(), 'text/html');
            const next = page.getElementById('archiveResults');
            if (controller.signal.aborted) return;
            if (!next) throw new Error('Missing archive');
            results.replaceChildren(...next.childNodes);
            history.replaceState(history.state, '', url);
        } catch (error) {
            if (!controller.signal.aborted) location.assign(url);
        } finally {
            if (pending === controller) {
                pending = null;
                results.removeAttribute('inert');
                results.removeAttribute('aria-busy');
            }
        }
    }

    function schedule(delay) {
        clearTimeout(timer);
        pending?.abort();
        pending = null;
        const url = new URL(input.form.action);
        const current = new URLSearchParams(location.search);
        for (const key of ['date_from', 'date_to']) {
            if (current.has(key)) url.searchParams.set(key, current.get(key));
        }
        const term = input.value.trim();
        if (term) url.searchParams.set('search', term);
        results.setAttribute('inert', '');
        results.setAttribute('aria-busy', 'true');
        timer = setTimeout(() => search(url), delay);
    }

    input.addEventListener('input', event => {
        if (!event.isComposing) schedule(input.value ? 350 : 0);
    });
    input.form.addEventListener('submit', event => {
        event.preventDefault();
        schedule(0);
    });
})();
