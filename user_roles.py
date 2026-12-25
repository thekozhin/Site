"""Первичное заполнение должностей в существующей таблице users."""
from sqlalchemy import inspect, text

WORKSHOP_MASTER = 'Мастер цеха'
ROLES = {
    WORKSHOP_MASTER: """
        golovirinay lazarenkoai kvasyukvs abdulatipovam bystrovvv feskovsf
        korobkovdi privalovmv bychkovel glushakovdi nazarovmv fayurshinar
        proninmaxi rodinrv matrosovad bolshakovva
    """,
    'Старший мастер': 'morozovva korolevbs goremikinps novozhilovvv saveleviv fedotoviv',
    'Старший мастер кузов': 'sokovaa',
    'Начальник СТО': 'losdv brednevd? chertykovcevanv serovsn shmelevav',
    'Приемщик': """
        shevcovde boboshkopg shustovra krehalevma gorynonay batcenkovva
        pogorelyyan gureevfa drebzovsv shelokovda nedyakme kapustinas
        shishlovav lihanovka KalaevOY konopatovar bezzemelnayaay romanivav
        bezlyudnyyaa budzdorovenkodv goncharukva grushetskiyva malkovav
        marukhineg morgachevav novikovaa peninai proninmihi ryleevna
        lyuboretskd braginve yurkovoa kryuchkovpv zininpa fedotkinam
        sharshovds serenkovse pikhovkinma kirillovav
    """,
}


def migrate_roles(engine):
    """Сериализуем запуск процессов Passenger при первом развёртывании."""
    with engine.begin() as conn:
        mysql = conn.dialect.name == 'mysql'
        if mysql and conn.scalar(text("SELECT GET_LOCK('users_role_init', 30)")) != 1:
            raise RuntimeError('Не удалось получить блокировку миграции users')
        try:
            if any(c['name'] == 'role' for c in inspect(conn).get_columns('users')):
                return
            conn.execute(text('ALTER TABLE users ADD COLUMN role VARCHAR(50)'))
            conn.execute(text('UPDATE users SET role=:role WHERE username=:username'), [
                dict(role=role, username=name)
                for role, names in ROLES.items() for name in names.split()
            ])
        finally:
            if mysql:
                conn.execute(text("SELECT RELEASE_LOCK('users_role_init')"))
