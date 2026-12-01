(() => {
    const section = document.getElementById('repairHandoff');
    if (!section) return;

    const note = document.getElementById('repairHandoffText').textContent.trim();
    const status = document.getElementById('repairHandoffFeedback');
    const mainButton = document.getElementById('repairInsertMain');
    const mainField = document.getElementById('completed_work');

    function bindButton(button, field) {
        function updateLabel() {
            if (field.value.includes(note)) {
                button.textContent = 'Комментарий уже вставлен';
            } else {
                button.textContent = field.value.trim() ? 'Добавить к тексту' : 'Вставить в работы';
            }
        }
        field.addEventListener('input', updateLabel);
        button.addEventListener('click', () => {
            if (field.disabled) return;
            if (field.value.includes(note)) {
                status.textContent = 'Комментарий уже есть в этом поле.';
                field.focus();
                return;
            }

            const existing = field.value.trimEnd();
            const updated = existing ? existing + '\n' + note : note;
            if (field.maxLength >= 0 && updated.length > field.maxLength) {
                status.textContent = 'Комментарий целиком не помещается. Сократите текст в поле.';
                field.focus();
                return;
            }
            field.value = updated;
            field.dispatchEvent(new Event('input', { bubbles: true }));
            status.textContent = 'Комментарий добавлен. Текст можно отредактировать.';
            field.focus();
            field.setSelectionRange(field.value.length, field.value.length);
        });
        updateLabel();
        return updateLabel;
    }

    const refreshMain = bindButton(mainButton, mainField);

    window.repairNoteHandoff = {
        setOutcome(mode, mainAvailable) {
            section.hidden = mode === 'reject';
            mainButton.hidden = !mainAvailable;
            if (section.hidden) status.textContent = '';
            refreshMain();
        },
        makeButton(field) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'btn btn-sm repair-insert mt-1';
            button.hidden = true;
            bindButton(button, field);
            return button;
        },
    };
})();
