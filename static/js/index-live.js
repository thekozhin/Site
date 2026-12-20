/* Обновление только списка и счётчиков; формы и навигация остаются на месте. */
class IndexLiveUpdates {
    constructor(root) {
        this.root = root;
        this.list = document.getElementById('taskList');
        this.empty = document.getElementById('repairEmpty');
        this.rows = [...this.list.children];
        this.search = document.getElementById('repairSearch');
        this.status = document.getElementById('indexRefreshStatus');
        this.interval = Number(root.dataset.refreshInterval) || 300000;
        this.mutations = 0;
        this.revision = 0;
        this.lastInputAt = 0;
        this.keyboardNavigation = false;
        this.inFlight = false;
        this.stopped = false;
        this.lastHtml = {};
        this.search?.addEventListener('input', () => {
            this.filter();
            const term = this.search.value.trim();
            this.root.querySelectorAll('.repair-sort').forEach(link => {
                const url = new URL(link.href);
                if (term) url.searchParams.set('search', term);
                else url.searchParams.delete('search');
                link.href = url.href;
            });
        });
        document.addEventListener('input', () => { this.lastInputAt = Date.now(); });
        document.addEventListener('keydown', event => {
            if (event.key === 'Tab') this.keyboardNavigation = true;
        });
        document.addEventListener('pointerdown', () => { this.keyboardNavigation = false; });
        document.addEventListener('visibilitychange', () => {
            clearTimeout(this.timer);
            if (!document.hidden && !this.inFlight) {
                this.schedule(Math.max(0, this.nextRefreshAt - Date.now()));
            }
        });
        window.addEventListener('pagehide', () => {
            this.stopped = true;
            clearTimeout(this.timer);
            this.abortController?.abort();
        });
        window.addEventListener('pageshow', event => {
            if (event.persisted) {
                this.stopped = false;
                this.schedule(0);
            }
        });
        this.filter();
        this.schedule(this.interval);
    }

    schedule(delay) {
        clearTimeout(this.timer);
        this.nextRefreshAt = Date.now() + delay;
        if (this.stopped || document.hidden) return;
        // Следующий запрос планируется только после завершения предыдущего.
        this.timer = setTimeout(() => this.refresh(), delay);
    }

    beginMutation() {
        this.mutations += 1;
        this.revision += 1;
        let settled = false;
        return () => {
            if (settled) return;
            settled = true;
            this.mutations -= 1;
            this.revision += 1;
            if (!this.inFlight) this.schedule(1000);
        };
    }

    isBusy() {
        if (this.mutations || Date.now() - this.lastInputAt < 3000) return true;
        if (document.body.classList.contains('modal-open') ||
            document.querySelector('.modal.show, .dropdown-menu.show')) return true;
        const active = document.activeElement;
        if (!active || active === document.body || active === this.search) return false;
        // Не убирать сфокусированную кнопку/ссылку при работе с клавиатуры.
        return (this.keyboardNavigation && this.list.contains(active)) ||
            active.matches('input, textarea, select, [contenteditable="true"]');
    }

    filter() {
        const term = (this.search?.value || '').trim().toLowerCase();
        let visible = 0;
        this.rows.forEach(item => {
            const matches = item.textContent.toLowerCase().includes(term);
            item.hidden = !matches;
            if (matches) visible += 1;
        });
        this.empty.hidden = visible > 0;
    }

    updateCsrf(token) {
        if (typeof token !== 'string' || !token) return;
        document.querySelector('meta[name="csrf-token"]')?.setAttribute('content', token);
        document.querySelectorAll('input[name="csrf_token"]').forEach(input => { input.value = token; });
    }

    apply(data) {
        const x = window.scrollX;
        const y = window.scrollY;
        let anchor;
        if (this.list.getBoundingClientRect().top < 0) {
            anchor = Array.from(this.list.querySelectorAll('.repair-row')).find(item =>
                item.getClientRects().length && item.getBoundingClientRect().bottom > 0);
        }
        const anchorId = anchor?.dataset.taskId;
        const anchorTop = anchor?.getBoundingClientRect().top;
        const parts = [
            ['tasks_html', this.list],
            ['counters_html', document.getElementById('indexCounters')],
        ];
        parts.forEach(([key, target]) => {
            if (data[key] !== this.lastHtml[key]) {
                // Снимаем экземпляры Bootstrap со старых кнопок перед удалением.
                target.querySelectorAll('[data-bs-toggle="dropdown"]').forEach(button => {
                    bootstrap.Dropdown.getInstance(button)?.dispose();
                });
                target.innerHTML = data[key];
                if (target === this.list) {
                    this.rows = [...this.list.children];
                }
                this.lastHtml[key] = data[key];
            }
        });
        if (data.sync_times) {
            document.querySelectorAll('#indexSyncTimes [data-sync-service]').forEach(time => {
                time.textContent = data.sync_times[time.dataset.syncService] || '—';
            });
        }
        this.filter();
        const updatedAnchor = anchorId && this.list.querySelector(`[data-task-id="${CSS.escape(anchorId)}"]`);
        const offset = updatedAnchor?.getClientRects().length
            ? updatedAnchor.getBoundingClientRect().top - anchorTop : 0;
        window.scrollTo({left: x, top: y + offset, behavior: 'instant'});
    }

    async refresh() {
        if (this.inFlight || this.stopped || document.hidden) return;
        if (this.isBusy()) {
            this.status.textContent = 'Список обновится после завершения ввода.';
            this.schedule(2000);
            return;
        }
        this.inFlight = true;
        const revision = this.revision;
        let delay = this.interval;
        this.abortController = new AbortController();
        const timeout = setTimeout(() => this.abortController.abort(), 15000);
        try {
            const url = new URL(this.root.dataset.refreshUrl, window.location.origin);
            url.searchParams.set('sort_by', this.root.dataset.sortBy);
            url.searchParams.set('order', this.root.dataset.order);
            const response = await fetch(url, {
                headers: {'X-Index-Refresh': '1', 'Accept': 'application/json'},
                credentials: 'same-origin', cache: 'no-store', signal: this.abortController.signal,
            });
            if (response.redirected || response.status === 401 || response.status === 403) {
                this.stopped = true;
                this.status.textContent = 'Обновление приостановлено. Проверьте вход в аккаунт и обновите страницу.';
                return;
            }
            if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
                throw new Error('Ответ обновления недоступен');
            }
            const data = await response.json();
            if (['tasks_html', 'counters_html'].some(key => typeof data[key] !== 'string')) {
                throw new Error('Неполный ответ обновления');
            }
            if (data.park !== this.root.dataset.park || data.sort_by !== this.root.dataset.sortBy ||
                data.order !== this.root.dataset.order) {
                this.stopped = true;
                this.status.textContent = 'Парк или сортировка изменены в другой вкладке. Обновите страницу.';
                return;
            }
            this.updateCsrf(data.csrf_token);
            // Пользователь мог начать ввод или изменить заявку, пока шёл запрос.
            // Такой снимок отбрасываем, после завершения действия запросим новый.
            if (document.hidden || this.isBusy() || revision !== this.revision) {
                delay = 2000;
                return;
            }
            this.apply(data);
            const time = new Date().toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
            this.status.textContent = `Список обновлён в ${time}`;
        } catch (error) {
            if (!this.stopped) {
                this.status.textContent = 'Не удалось обновить список. Повторим автоматически; текущие данные сохранены.';
            }
            delay = 30000;
        } finally {
            clearTimeout(timeout);
            this.inFlight = false;
            this.schedule(delay);
        }
    }
}

document.addEventListener('DOMContentLoaded', () => {
    const root = document.getElementById('indexLiveView');
    if (root) window.indexLiveUpdates = new IndexLiveUpdates(root);

    const modal = document.getElementById('repairWorkTopModal');
    if (!modal) return;
    const body = modal.querySelector('.modal-body');
    body.addEventListener('click', event => {
        const editor = event.target.closest('.repair-work-top-edit');
        const classification = body.querySelector('.repair-work-top-classification');
        if (editor) {
            event.preventDefault();
            classification.querySelector('[data-fault-label]').textContent = editor.dataset.label;
            classification.querySelector('select').value = editor.dataset.group;
            classification.querySelector('[role="alert"]').textContent = '';
            classification.showModal();
            return;
        }
        if (event.target.closest('[data-cancel]') && classification) {
            classification.close();
            return;
        }
        const board = event.target.closest('.repair-work-top-board');
        if (!board) return;
        const card = body.querySelector('.repair-work-top-card');
        card.querySelector('#repairWorkTopBoardTitle').textContent = `Борт ${board.dataset.board}`;
        card.querySelector('.repair-work-top-card-context').textContent =
            `${board.dataset.group} · ${board.dataset.fault}`;
        const descriptions = JSON.parse(board.dataset.descriptions).map(description => {
            const paragraph = document.createElement('p');
            paragraph.textContent = description;
            return paragraph;
        });
        card.querySelector('.repair-work-top-card-descriptions').replaceChildren(...descriptions);
        card.querySelector('.repair-work-top-history').href = board.dataset.historyUrl;
        card.showModal();
    });
    body.addEventListener('submit', async event => {
        const form = event.target.closest('.repair-work-top-classification form');
        if (!form) return;
        event.preventDefault();
        const dialog = form.closest('dialog');
        const save = form.querySelector('[type="submit"]');
        const error = form.querySelector('[role="alert"]');
        save.disabled = true;
        error.textContent = '';
        try {
            const response = await fetch(form.dataset.url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content,
                },
                body: JSON.stringify({
                    label: dialog.querySelector('[data-fault-label]').textContent,
                    group: form.querySelector('select').value,
                }),
            });
            if (!response.ok || response.redirected) throw new Error();
        } catch {
            error.textContent = 'Не удалось сохранить группу. Попробуйте ещё раз.';
            save.disabled = false;
            return;
        }
        dialog.close();
        if (!body.contains(dialog)) return;
        try {
            const response = await fetch(modal.dataset.url);
            if (!response.ok || response.redirected) throw new Error();
            const html = await response.text();
            if (body.contains(dialog)) body.innerHTML = html;
        } catch {
            if (body.contains(dialog)) body.textContent = 'Группа сохранена. Откройте окно ещё раз для обновления.';
        }
    });
    body.addEventListener('keydown', event => {
        if (event.key === 'Escape' && event.target.closest('.repair-work-top-card[open]')) {
            event.stopPropagation();
        }
    });
    let request;
    modal.addEventListener('show.bs.modal', async () => {
        request?.abort();
        const controller = new AbortController();
        request = controller;
        body.textContent = 'Загрузка…';
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(modal.dataset.url, {signal: controller.signal});
            if (request !== controller) return;
            if (response.status === 409) {
                body.textContent = 'Выбранный парк изменился. Обновите страницу.';
                return;
            }
            if (!response.ok || response.redirected) throw new Error();
            const html = await response.text();
            if (request === controller) body.innerHTML = html;
        } catch {
            if (request === controller) body.textContent = 'Не удалось загрузить топ работ. Откройте окно ещё раз.';
        } finally {
            clearTimeout(timeout);
        }
    });
    modal.addEventListener('hide.bs.modal', () => {
        body.querySelector('.repair-work-top-card[open]')?.close();
        request?.abort();
        request = null;
    });
});
