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
    if (!all) return;
    const finish = page.querySelector('#eto-finish');
    const upload = page.querySelector('#eto-upload');
    const file = page.querySelector('#eto-file');
    const message = page.querySelector('#eto-message');
    const rows = [...page.querySelectorAll('tbody tr')].map(tr => ({
        tr, board: tr.dataset.board, check: tr.querySelector('[type=checkbox]'),
        km: tr.querySelector('.eto-km'), error: tr.querySelector('.eto-error')
    }));
    const active = () => rows.filter(row => row.tr.isConnected);
    const selected = () => active().filter(row => row.check.checked);
    const digits = input => input.value.replace(/\s/g, '');
    function update() {
        const total = active().length;
        const count = selected().length;
        page.querySelector('#eto-count').textContent = 'Выбрано ' + count + ' из ' + total;
        page.querySelector('#eto-total').textContent = total;
        all.checked = total > 0 && count === total;
        all.indeterminate = count > 0 && count < total;
        finish.disabled = busy || !!finish.dataset.blocked || !count;
        dirty = active().some(row => row.km.value !== row.km.defaultValue);
    }
    function lock(value) {
        busy = value;
        page.querySelectorAll('input,button').forEach(el => el.disabled = value);
        update();
    }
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
        let done = 0;
        try {
            for (const [i, row] of batch.entries()) {
                message.textContent = 'Обработка ' + (i + 1) + ' из ' + batch.length + '. Не закрывайте страницу.';
                row.error.textContent = '';
                const result = await post(row.tr.dataset.url, new URLSearchParams({
                    park: page.dataset.park, board: row.board, km: digits(row.km), original: row.km.defaultValue
                }));
                if (result.ok) {
                    done++;
                    row.tr.remove();
                    update();
                } else {
                    row.error.textContent = result.error;
                    if (result.stop) {
                        message.textContent = 'Обработка остановлена. Завершено — ' + done + '. ' + result.error;
                        return;
                    }
                }
            }
            message.textContent = 'Завершено — ' + done + '. Ошибок — ' + (batch.length - done) + '.';
        } catch {
            message.textContent = 'Обработка прервана. Завершено — ' + done + '. Обновите список для проверки результата.';
        } finally {
            lock(false);
        }
    };
})();
