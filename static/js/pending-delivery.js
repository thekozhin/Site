(() => {
    const queue = document.getElementById('pending-queue');
    const notice = document.getElementById('pending-notice');
    if (!queue) return;

    let timer;
    let checking = false;
    let posting = 0;
    let generation = 0;
    let fastUntil = 0;
    let stopped = false;
    let warning = '';

    function schedule(delay) {
        clearTimeout(timer);
        if (!stopped && !document.hidden && !posting && queue.querySelector('tbody')) {
            timer = setTimeout(check, delay);
        }
    }

    function update(data) {
        if (!data.html) return;
        const list = document.createElement('template');
        list.innerHTML = data.html;
        const next = list.content;
        const body = queue.querySelector('tbody');
        const freshBody = next.querySelector('tbody');
        if (body && freshBody) {
            // Не трогаем форму другой заявки, пока в неё вводят код или работы.
            const rows = new Map(Array.from(body.rows, row => [row.dataset.version, row]));
            const oldRows = new Map(Array.from(body.rows, row => [row.dataset.task, row]));
            const versions = new Set(Array.from(freshBody.rows, row => row.dataset.version));
            for (const [version, row] of rows) {
                if (!versions.has(version)) row.remove();
            }
            let cursor = body.firstElementChild;
            for (const fresh of Array.from(freshBody.rows)) {
                const row = rows.get(fresh.dataset.version) || fresh;
                if (row === fresh) {
                    const old = oldRows.get(row.dataset.task);
                    if (old?.querySelector('.collapse.show')) {
                        row.querySelector('.collapse').classList.add('show');
                        row.querySelector('[aria-expanded]').setAttribute('aria-expanded', 'true');
                    }
                    for (const form of row.querySelectorAll('[data-step]')) {
                        const previous = old?.querySelector('[data-step="' + form.dataset.step + '"]');
                        if (previous && !previous.dataset.submitted) form.replaceWith(previous);
                    }
                }
                if (cursor !== row) body.insertBefore(row, cursor);
                cursor = row.nextElementSibling;
            }
            queue.querySelector('[data-pending-list]').replaceWith(next.querySelector('[data-pending-list]'));
        } else {
            queue.replaceChildren(next);
        }
        queue.dataset.version = data.version;
        document.dispatchEvent(new CustomEvent('pending-count', {detail: data.count}));
    }

    async function check() {
        if (checking || posting || stopped || document.hidden) return;
        checking = true;
        const started = generation;
        const url = new URL(queue.dataset.statusUrl, location.href);
        url.searchParams.set('version', queue.dataset.version);
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 12000);
        let delay = 10000;
        try {
            const response = await fetch(url, {cache: 'no-store', signal: controller.signal});
            if (response.redirected || [401, 403, 409].includes(response.status)) {
                stopped = true;
                notice.textContent = 'Парк или сеанс изменился. Обновите страницу.';
                return;
            }
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (started !== generation) return;
            update(data);
            notice.textContent = warning || (data.active ? 'Проверяем отправку…' : '');
            delay = Date.now() < fastUntil ? 1500 : (data.active ? 5000 : 30000);
        } catch (_) {
            notice.textContent = 'Не удалось обновить статус. Повторим проверку автоматически.';
        } finally {
            clearTimeout(timeout);
            checking = false;
            schedule(started === generation ? delay : 150);
        }
    }

    queue.addEventListener('submit', async event => {
        const form = event.target;
        if (!form.matches('[data-send]') || event.defaultPrevented) return;
        event.preventDefault();
        if (form.dataset.busy || stopped) return;
        const button = event.submitter;
        const body = new FormData(form);
        if (button?.name) body.append(button.name, button.value);
        form.dataset.busy = '1';
        posting++;
        generation++;
        clearTimeout(timer);
        if (button) button.disabled = true;
        notice.textContent = 'Отправляем…';
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 45000);
        try {
            const response = await fetch(form.action, {
                method: 'POST', body, headers: {Accept: 'application/json'}, signal: controller.signal,
            });
            if (response.redirected || !response.ok) throw new Error();
            warning = (await response.json()).warning || '';
            if (!warning) form.dataset.submitted = '1';
        } catch (_) {
            // При потере ответа повторяем только чтение статуса.
            warning = 'Запуск отправки не подтверждён. Проверьте статус по значку часов.';
        } finally {
            clearTimeout(timeout);
            posting--;
            delete form.dataset.busy;
            if (button) button.disabled = false;
            fastUntil = Date.now() + 30000;
            notice.textContent = warning || 'Проверяем отправку…';
            schedule(150);
        }
    });

    document.addEventListener('visibilitychange', () => schedule(0));
    window.addEventListener('pageshow', event => { if (event.persisted) schedule(0); });
    if (queue.dataset.active === '1') schedule(1500);
})();
