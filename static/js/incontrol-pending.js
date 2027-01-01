(() => {
    const link = document.getElementById('incontrolPendingReminder');
    if (!link) return;

    const interval = 60000;
    const cacheKey = 'incontrol-pending:v4:' + link.dataset.countUrl;
    let cached = null;
    let loading = false;
    let refreshTimer;

    function display(count) {
        link.querySelector('[data-count]').textContent = count;
        link.setAttribute('aria-label', `Заявок к отписке: ${count}`);
        link.hidden = count === 0;
    }

    function publish(count) {
        cached = {count, at: Date.now()};
        display(count);
        try {
            localStorage.setItem(cacheKey, JSON.stringify(cached));
        } catch (_) {
            // Используем копию в памяти вкладки.
        }
    }

    document.addEventListener('pending-count', event => publish(event.detail));

    function readCache() {
        try {
            const shared = JSON.parse(localStorage.getItem(cacheKey));
            if (shared && (!cached || shared.at > cached.at)) cached = shared;
        } catch (_) {
            // Счётчик продолжает работать при отключённом хранилище.
        }
        return cached;
    }

    function schedule(delay) {
        clearTimeout(refreshTimer);
        if (!document.hidden) refreshTimer = setTimeout(refresh, delay);
    }

    async function update() {
        if (document.hidden) return;
        const entry = readCache();
        const age = entry ? Date.now() - entry.at : Infinity;
        if (age >= 0 && age < interval && Number.isInteger(entry.count) && entry.count >= 0) {
            display(entry.count);
            schedule(interval - age);
            return;
        }

        const abort = new AbortController();
        const timeout = setTimeout(() => abort.abort(), 10000);
        try {
            const response = await fetch(link.dataset.countUrl, {
                credentials: 'same-origin', cache: 'no-store', signal: abort.signal,
            });
            if (response.status === 409) {
                link.hidden = true;
                return;
            }
            if (!response.ok || response.redirected) return;
            const {count} = await response.json();
            if (!Number.isInteger(count) || count < 0) return;
            if (cached === entry) publish(count);
        } catch (_) {
            // При сбое оставляем последний известный счётчик.
        } finally {
            clearTimeout(timeout);
            schedule(interval);
        }
    }

    async function refresh() {
        if (loading || document.hidden) return;
        loading = true;
        try {
            if (navigator.locks) {
                await navigator.locks.request(cacheKey, update);
            } else {
                await update();
            }
        } finally {
            loading = false;
        }
    }

    // После ручной отметки сразу обновляем счётчик во всех вкладках.
    if (document.querySelector('[data-pending-list]')) {
        try { localStorage.removeItem(cacheKey); } catch (_) {}
    }
    refresh();
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('pageshow', event => { if (event.persisted) refresh(); });
    window.addEventListener('storage', event => { if (event.key === cacheKey) refresh(); });
})();
