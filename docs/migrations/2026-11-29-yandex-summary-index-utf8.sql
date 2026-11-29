-- Для таблиц, созданных старой CLI-командой с кодировкой базы latin1.
ALTER TABLE yandex_summary_cursor CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
ALTER TABLE yandex_summary_original CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
ALTER TABLE yandex_summary_reply CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Перечитать входящие папки, где были испорчены реквизиты. Ответы сохраняются.
UPDATE yandex_summary_cursor AS cursor_row
JOIN (
    SELECT DISTINCT scope
    FROM yandex_summary_original
    WHERE description LIKE '%??%' OR ticket_number LIKE '%?%'
) AS damaged ON damaged.scope = cursor_row.`key`
SET cursor_row.last_uid = 0, cursor_row.covered_until = NULL;
