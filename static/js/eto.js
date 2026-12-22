(() => {
    const page = document.querySelector('#eto-page');
    const date = page.querySelector('[name=date]');
    let busy = false;
    let dirty = false;
    window.addEventListener('beforeunload', event => {
        if (busy || dirty) {
            event.preventDefault();
            event.returnValue = true;
        }
    });
    date.onchange = () => {
        if (!date.value) {
            date.value = date.defaultValue;
            return;
        }
        if (dirty && !confirm('Сменить дату и сбросить введённые пробеги?')) {
            date.value = date.defaultValue;
            return;
        }
        dirty = false;
        date.form.requestSubmit();
    };
    const all = page.querySelector('#eto-all');
    let running = false;
    const finish = page.querySelector('#eto-finish');
    const upload = page.querySelector('#eto-upload');
    const file = page.querySelector('#eto-file');
    const message = page.querySelector('#eto-message');
    const rows = [...page.querySelectorAll('tbody tr')].map(tr => ({
        tr, id: Number(tr.dataset.id), board: tr.dataset.board, check: tr.querySelector('[type=checkbox]'),
        original: tr.querySelector('.eto-km').defaultValue, km: tr.querySelector('.eto-km'), error: tr.querySelector('.eto-error')
    }));
    const active = () => rows.filter(row => row.tr.isConnected);
    const selected = () => active().filter(row => row.check.checked);
    const digits = input => input.value.replace(/\s/g, '');
    function update() {
        if (!all) return;
        const total = active().length;
        const count = selected().length;
        page.querySelector('#eto-count').textContent = 'Выбрано ' + count + ' из ' + total;
        page.querySelector('#eto-total').textContent = total;
        all.checked = total > 0 && count === total;
        all.indeterminate = count > 0 && count < total;
        finish.disabled = running || busy || !!finish.dataset.blocked || !count;
        dirty = active().some(row => !row.km.disabled && row.km.value !== row.km.defaultValue);
    }
    function lock(value) {
        busy = value;
        page.querySelectorAll('input,button').forEach(el => el.disabled = value);
        update();
    }
    function showJob(job, initial = false) {
        running = job.active;
        const summary = page.querySelector('#eto-summary');
        const progress = page.querySelector('#eto-progress');
        const details = page.querySelector('#eto-errors');
        const errors = Object.keys(job.errors).length;
        page.querySelector('#eto-job').hidden = false;
        progress.max = job.items.length;
        progress.value = job.processed;
        progress.hidden = !running;
        summary.textContent = (running ? 'Завершение в фоне. Можно закрыть страницу. ' : 'Последний запуск. ') +
            'Обработано ' + job.processed + ' из ' + job.items.length +
            '. Завершено — ' + (job.processed - errors) + '. Ошибок — ' + errors + '. ' + (job.message || '');
        details.hidden = !errors;
        const list = details.querySelector('ul');
        list.replaceChildren();
        const byId = new Map(active().map(row => [row.id, row]));
        job.items.forEach((item, index) => {
            const row = byId.get(item.id);
            const error = job.errors[item.id];
            if (error) {
                const li = document.createElement('li');
                li.textContent = 'Борт ' + item.board + ' · ID' + item.id + ' — ' + error;
                list.append(li);
            }
            if (!row || row.board !== item.board) return;
            if (initial && !running && !error && !job.message) return;
            if (initial && !running && index < job.processed && !error) return;
            if (index < job.processed && !error) {
                row.tr.remove();
                return;
            }
            row.check.checked = false;
            row.error.textContent = error || '';
            if (row.original === item.original && item.km !== null) {
                row.km.value = item.km;
                row.km.defaultValue = item.km;
            }
        });
        if (all) {
            all.checked = false;
            all.disabled = upload.disabled = running;
            active().forEach(row => row.check.disabled = row.km.disabled = running);
            update();
        }
        if (!running) return;
        const poll = async () => {
            try {
                const response = await fetch(job.url, {cache: 'no-store'});
                if (!response.ok || response.redirected) throw new Error();
                showJob({...job, ...await response.json()});
            } catch {
                summary.textContent = 'Не удалось обновить статус. Закрытие выполняется на сервере. Повторяем проверку…';
                setTimeout(poll, 10000);
            }
        };
        setTimeout(poll, 3000);
    }
    const initial = JSON.parse(page.querySelector('#eto-initial').textContent);
    if (initial) showJob(initial, true);
    if (!all) return;
    all.onchange = () => {
        active().forEach(row => row.check.checked = all.checked);
        update();
    };
    page.querySelector('tbody').oninput = update;
    update();

    async function post(url, body) {
        const response = await fetch(url, {method: 'POST', body,
            headers: {'X-CSRFToken': document.querySelector('meta[name=csrf-token]').content}});
        if (!response.headers.get('content-type')?.includes('application/json')) {
            throw new Error('Проверьте соединение и обновите страницу.');
        }
        return response.json();
    }
    upload.onclick = () => file.click();
    file.onchange = async () => {
        if (!file.files.length) return;
        const body = new FormData();
        body.set('file', file.files[0]);
        file.value = '';
        lock(true);
        message.textContent = 'Читаем Excel…';
        try {
            const result = await post(page.dataset.import, body);
            if (result.error) {
                message.textContent = result.error;
                return;
            }
            const values = new Map(Object.entries(result.values));
            const matches = active().filter(row => values.has(row.board));
            const missing = [...values.keys()].filter(board => !matches.some(row => row.board === board));
            const conflicts = matches.filter(row => digits(row.km) && digits(row.km) !== String(values.get(row.board)));
            if (conflicts.length && !confirm('Заменить заполненные пробеги в строках (' + conflicts.length + ')?')) {
                message.textContent = 'Импорт отменён.';
                return;
            }
            matches.forEach(row => row.km.value = values.get(row.board));
            message.textContent = 'Заполнено строк — ' + matches.length +
                (missing.length ? '. Бортов вне списка — ' + missing.length + ' (' + missing.slice(0, 10).join(', ') + ')' : '');
        } catch {
            message.textContent = 'Не удалось загрузить Excel. Проверьте файл и соединение.';
        } finally {
            lock(false);
        }
    };
    finish.onclick = async () => {
        const batch = selected();
        const invalid = batch.find(row => !/^\d{0,9}$/.test(digits(row.km)));
        if (invalid) {
            invalid.km.focus();
            message.textContent = 'Проверьте пробег борта ' + invalid.board + '. Допустимо до 9 цифр.';
            return;
        }
        const empty = batch.filter(row => !digits(row.km)).length;
        if (!confirm('Завершить заявки ЕТО в InControl?\n' + page.dataset.park + ', ' + date.defaultValue +
            '\nС пробегом — ' + (batch.length - empty) + '\nБез пробега — ' + empty)) return;
        lock(true);
        message.textContent = 'Передаём заявки на сервер…';
        try {
            const items = batch.map(row => ({
                id: row.id, board: row.board, km: digits(row.km), original: row.original
            }));
            const response = await fetch(page.dataset.start, {
                method: 'POST',
                headers: {'Content-Type': 'application/json',
                          'X-CSRFToken': document.querySelector('meta[name=csrf-token]').content},
                body: JSON.stringify({park: page.dataset.park, items})
            });
            const result = await response.json();
            lock(false);
            if (!response.ok) {
                message.textContent = result.error || 'Не удалось запустить закрытие.';
                return;
            }
            message.textContent = '';
            showJob(result);
        } catch {
            lock(false);
            message.textContent = 'Не удалось подтвердить запуск. Обновите страницу для проверки статуса.';
        }
    };
})();
