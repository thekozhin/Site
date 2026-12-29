"""Local, per-user form drafts. No Saby credentials or CSRF tokens in the form data."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from cryptography.fernet import InvalidToken
from flask import current_app
from incontrol import credential_cipher


def draft_key(user_id, repair, contract):
    return json.dumps([str(user_id), repair.park, repair.bort, repair.work_order, contract])


def draft(key, state=None, *, clear=False):
    path = Path(current_app.instance_path) / 'sbis_forms.sqlite3'
    if not path.exists() and state is None:
        return None
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS forms (key TEXT PRIMARY KEY, payload BLOB NOT NULL)')
        if clear:
            db.execute('DELETE FROM forms WHERE key=?', (key,))
        elif state is not None:
            if not isinstance(state, dict) or not isinstance(state.get('rows'), list) or len(state['rows']) > 300:
                raise ValueError('Некорректный черновик')
            payload = json.dumps(state, ensure_ascii=False).encode()
            if len(payload) > 2_500_000:
                raise ValueError('Слишком большой черновик')
            db.execute('INSERT OR REPLACE INTO forms VALUES (?,?)', (key, credential_cipher().encrypt(payload)))
        else:
            row = db.execute('SELECT payload FROM forms WHERE key=?', (key,)).fetchone()
            if row:
                try:
                    return json.loads(credential_cipher().decrypt(row[0]))
                except InvalidToken:
                    return None
