(() => {
    const status = document.getElementById('indexSyncTimes');
    if (!status) return;

    const fields = status.querySelectorAll('[data-sync-service]');
    let refreshing = false;

    async function refresh() {
        if (document.hidden || refreshing) return;
        refreshing = true;
        try {
            const response = await fetch(status.dataset.syncUrl, {cache: 'no-store'});
            if (response.redirected || !response.ok) return;
            const times = await response.json();
            fields.forEach(field => {
                field.textContent = times[field.dataset.syncService] || '—';
            });
        } catch {
            // Следующая попытка обновит данные, если связь восстановится.
        } finally {
            refreshing = false;
        }
    }

    setInterval(refresh, 300000);
    document.addEventListener('visibilitychange', refresh);
})();
