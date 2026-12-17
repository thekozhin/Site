-- Добавить новый парк в список доступных парков администратора.
-- Для остальных пользователей доступ назначается индивидуально в users.allowed_parks.
UPDATE users
SET allowed_parks = JSON_ARRAY_APPEND(COALESCE(allowed_parks, JSON_ARRAY()), '$', 'Нагатино')
WHERE username = 'admin'
  AND NOT JSON_CONTAINS(COALESCE(allowed_parks, JSON_ARRAY()), JSON_QUOTE('Нагатино'));
