"""Startup upgrades for existing databases.

There is no Alembic. ``db.create_all()`` creates missing tables, and this
module adds columns and tables that older installs lack. Every step is
additive and safe to run on every start. A step that fails is logged and
skipped so the rest still run.

PostgreSQL is the production database. The SQLite dialect path remains only
so tests that still open a temporary SQLite file can exercise upgrades.
"""
import json
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

log = logging.getLogger(__name__)

TRASH_RETENTION_DAYS = 7

# (table, column, type, value to backfill into existing rows or None)
COLUMNS = [
    ('chore', 'done', 'INTEGER DEFAULT 0', None),
    ('chore', 'due_date', 'DATE', None),
    ('chore', 'recurring_id', 'INTEGER', None),
    ('shopping_item', 'tags', "TEXT DEFAULT '[]'", None),
    ('chore', 'tags', "TEXT DEFAULT '[]'", None),
    ('media', 'status', "TEXT DEFAULT 'done'", None),
    ('media', 'progress', 'TEXT', None),
    ('reminder', 'category', 'TEXT', None),
    ('reminder', 'color', 'TEXT', None),
    ('reminder', 'updated_at', 'TIMESTAMP', None),
    ('reminder', 'time', 'TEXT', None),
    ('reminder', 'start_date', 'DATE', None),
    ('reminder', 'start_time', 'TEXT', None),
    ('reminder', 'end_date', 'DATE', None),
    ('reminder', 'end_time', 'TEXT', None),
    ('reminder', 'all_day', 'INTEGER DEFAULT 0', None),
    ('reminder', 'completed_at', 'TIMESTAMP', None),
    # No longer used: trashed reminders moved to the shared trash (move_reminder_trash). The column
    # stays because dropping one is a table rebuild in SQLite.
    ('reminder', 'deleted_at', 'TIMESTAMP', None),
    ('file', 'stored_name', 'TEXT', None),
]

TABLES = [
    "CREATE TABLE IF NOT EXISTS member_status (id INTEGER PRIMARY KEY, name TEXT, text TEXT, updated_at TIMESTAMP)",
    "CREATE TABLE IF NOT EXISTS grocery_history (id INTEGER PRIMARY KEY, item TEXT, creator TEXT, timestamp TIMESTAMP)",
    "CREATE TABLE IF NOT EXISTS recurring_expense (id INTEGER PRIMARY KEY, title TEXT, unit_price REAL, default_quantity REAL, frequency TEXT, start_date DATE, end_date DATE, last_generated_date DATE, creator TEXT, timestamp TIMESTAMP)",
    "CREATE TABLE IF NOT EXISTS expense_budget (id INTEGER PRIMARY KEY, category TEXT, member TEXT, amount REAL NOT NULL, updated_by TEXT, updated_at TIMESTAMP)",
    "CREATE TABLE IF NOT EXISTS expense_entry (id INTEGER PRIMARY KEY, date DATE, title TEXT, category TEXT, unit_price REAL, quantity REAL, amount REAL, payer TEXT, recurring_id INTEGER, timestamp TIMESTAMP)",
    "CREATE TABLE IF NOT EXISTS app_setting (key TEXT PRIMARY KEY, value TEXT)",
    """CREATE TABLE IF NOT EXISTS recurring_reminder (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        description TEXT,
        creator TEXT,
        frequency TEXT,
        monthly_mode TEXT,
        interval INTEGER,
        unit TEXT,
        time TEXT,
        category TEXT,
        color TEXT,
        start_date DATE,
        end_date DATE,
        last_generated_date DATE,
        effective_from DATE,
        timestamp TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS recurring_chore (
        id INTEGER PRIMARY KEY,
        description TEXT NOT NULL,
        creator TEXT,
        tags TEXT,
        interval INTEGER,
        unit TEXT,
        start_date DATE,
        end_date DATE,
        last_generated_date DATE,
        timestamp TIMESTAMP
    )""",
    # Undo and the shared trash (app/undo.py); normally made by db.create_all(), but `flask restore` runs these alone
    """CREATE TABLE IF NOT EXISTS undo_stash (
        id INTEGER PRIMARY KEY,
        token VARCHAR(32) NOT NULL UNIQUE,
        kind VARCHAR(32) NOT NULL,
        payload TEXT NOT NULL,
        expires_at TIMESTAMP NOT NULL
    )""",
    # The JSON API (app/api). Older versions ignore these tables.
    """CREATE TABLE IF NOT EXISTS api_token (
        id INTEGER PRIMARY KEY,
        name VARCHAR(40) NOT NULL UNIQUE,
        token_hash VARCHAR(64) NOT NULL UNIQUE,
        prefix VARCHAR(16) NOT NULL,
        permissions TEXT NOT NULL DEFAULT '{}',
        act_as_members BOOLEAN NOT NULL DEFAULT FALSE,
        allow_delete BOOLEAN NOT NULL DEFAULT FALSE,
        created_at TIMESTAMP,
        last_used_at TIMESTAMP,
        revoked_at TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS api_activity (
        id INTEGER PRIMARY KEY,
        token_id INTEGER,
        token_name VARCHAR(40),
        acting_as VARCHAR(64),
        action VARCHAR(64),
        target VARCHAR(200),
        created_at TIMESTAMP
    )""",
]

# Columns on tables that the statements above may have just created
LATE_COLUMNS = [
    ('recurring_expense', 'monthly_mode', 'TEXT', 'day_of_month'),
    ('recurring_expense', 'category', 'TEXT', None),
    ('recurring_expense', 'effective_from', 'DATE', None),
    ('recurring_expense', 'split_with', 'TEXT', None),
    ('recurring_expense', 'uid', 'VARCHAR(32)', None),
    ('recurring_expense', 'previous_uid', 'VARCHAR(32)', None),
    ('expense_entry', 'skipped', 'INTEGER DEFAULT 0', 0),
    ('expense_entry', 'split_with', 'TEXT', None),
    ('expense_entry', 'is_settlement', 'INTEGER DEFAULT 0', 0),
    ('expense_entry', 'created_by', 'TEXT', None),
    ('qr_code', 'original_input', 'TEXT', None),
    ('reminder', 'recurring_id', 'INTEGER', None),
    ('recipe', 'tags', "TEXT DEFAULT '[]'", None),
    ('recurring_reminder', 'interval', 'INTEGER', 1),
    # Filled from the legacy frequency below, then 'month' for anything left (matches app/recurrence.py)
    ('recurring_reminder', 'unit', 'TEXT', None),
    ('recurring_reminder', 'anchor_day', 'INTEGER', None),
    # API tables (app/api): a table left by an unreleased earlier layout gets the columns it lacks
    ('api_token', 'name', 'VARCHAR(40)', None),
    ('api_token', 'token_hash', 'VARCHAR(64)', None),
    ('api_token', 'prefix', "VARCHAR(16) NOT NULL DEFAULT ''", None),
    ('api_token', 'permissions', "TEXT NOT NULL DEFAULT '{}'", None),
    ('api_token', 'act_as_members', 'BOOLEAN NOT NULL DEFAULT FALSE', None),
    ('api_token', 'allow_delete', 'BOOLEAN NOT NULL DEFAULT FALSE', None),
    ('api_token', 'created_at', 'TIMESTAMP', None),
    ('api_token', 'last_used_at', 'TIMESTAMP', None),
    ('api_token', 'revoked_at', 'TIMESTAMP', None),
    ('api_activity', 'token_id', 'INTEGER', None),
    ('api_activity', 'token_name', 'VARCHAR(40)', None),
    ('api_activity', 'acting_as', 'VARCHAR(64)', None),
    ('api_activity', 'action', 'VARCHAR(64)', None),
    ('api_activity', 'target', 'VARCHAR(200)', None),
    ('api_activity', 'created_at', 'TIMESTAMP', None),
    # Tokens made before Allow deleting covered every tool keep it for reminders only
    ('api_token', 'delete_scope', 'VARCHAR(16)', 'reminders'),
    # The shared trash keeps deleted records in the undo store (app/undo.py)
    ('undo_stash', 'module', 'VARCHAR(32)', None),
    ('undo_stash', 'label', 'VARCHAR(256)', None),
    ('undo_stash', 'owner', 'TEXT', None),
    ('undo_stash', 'deleted_by', 'TEXT', None),
    ('undo_stash', 'deleted_at', 'TIMESTAMP', None),
    ('undo_stash', 'record_id', 'INTEGER', None),
]


def _dialect_name(conn) -> str:
    return conn.dialect.name


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _type_spec(type_spec: str, dialect: str) -> str:
    """Normalise column/table type fragments for the active dialect."""
    if dialect != 'postgresql':
        return type_spec
    return (
        type_spec
        .replace(' COLLATE NOCASE', '')
        .replace('DATETIME', 'TIMESTAMP')
    )


def has_column(conn, table: str, column: str) -> bool:
    dialect = _dialect_name(conn)
    if dialect == 'postgresql':
        row = conn.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :table AND column_name = :column"
        ), {'table': table, 'column': column}).fetchone()
        return row is not None
    rows = conn.execute(text(f'PRAGMA table_info({_quote_ident(table)})')).fetchall()
    return any(row[1] == column for row in rows)


def ensure_column(conn, table: str, column: str, type_spec: str, default=None) -> None:
    """Add ``column`` to ``table`` if it is missing, then backfill ``default`` into existing rows."""
    if has_column(conn, table, column):
        return
    dialect = _dialect_name(conn)
    spec = _type_spec(type_spec, dialect)
    conn.execute(text(f'ALTER TABLE {_quote_ident(table)} ADD COLUMN {_quote_ident(column)} {spec}'))
    if default is not None:
        conn.execute(
            text(f'UPDATE {_quote_ident(table)} SET {_quote_ident(column)} = :default '
                 f'WHERE {_quote_ident(column)} IS NULL'),
            {'default': default},
        )


def _stored_time(value):
    """A timestamp as stored, as the shared trash's copies hold it (ISO, "T" between date and time)."""
    if isinstance(value, str) and len(value) > 10 and value[10] == ' ':
        return value[:10] + 'T' + value[11:]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _is_timestamp(declared_type: str) -> bool:
    """True for a column declared as a date and time (DATETIME from SQLAlchemy, TIMESTAMP from these upgrades)."""
    declared = (declared_type or '').upper()
    return 'DATETIME' in declared or 'TIMESTAMP' in declared


def _parse_time(value) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    return datetime.fromisoformat(str(value).replace(' ', 'T', 1))


def _table_columns(conn, table: str) -> list[tuple[str, str]]:
    """Return [(name, declared_type), ...] for ``table``."""
    dialect = _dialect_name(conn)
    if dialect == 'postgresql':
        rows = conn.execute(text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :table "
            "ORDER BY ordinal_position"
        ), {'table': table}).fetchall()
        return [(row[0], row[1] or '') for row in rows]
    rows = conn.execute(text(f'PRAGMA table_info({_quote_ident(table)})')).fetchall()
    return [(row[1], row[2] or '') for row in rows]


def has_autoincrement(conn, table: str) -> bool:
    """SQLite-only: True when the table was rebuilt with AUTOINCREMENT. Always True on PostgreSQL."""
    if _dialect_name(conn) != 'sqlite':
        return True
    row = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:table"),
        {'table': table},
    ).fetchone()
    return bool(row and row[0] and 'AUTOINCREMENT' in row[0].upper())


def move_reminder_trash(conn, now: datetime | None = None) -> int:
    """Move reminders in the calendar's old trash (deleted_at set) into the shared trash, then off the calendar.

    Each keeps the time it was deleted and leaves the trash 7 days after it, as before. Ones already older
    than that are deleted, as the old trash would have done. Nobody recorded who deleted them.
    """
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    if not has_autoincrement(conn, 'reminder'):
        # Removing rows first would free their ids; wait until the table has AUTOINCREMENT (next start)
        log.warning('Old reminder trash left in place until the reminder table has AUTOINCREMENT')
        return 0
    columns = _table_columns(conn, 'reminder')
    names = [name for name, _type in columns]
    timestamps = {name for name, declared in columns if _is_timestamp(declared)}
    if 'deleted_at' not in names:
        return 0
    cols_sql = ', '.join(_quote_ident(name) for name in names)
    rows = conn.execute(
        text(f'SELECT {cols_sql} FROM reminder WHERE deleted_at IS NOT NULL')
    ).fetchall()
    moved = 0
    for values in rows:
        row = dict(zip(names, values))
        try:
            deleted_at = _parse_time(row['deleted_at'])
        except ValueError:
            deleted_at = now
        expires_at = deleted_at + timedelta(days=TRASH_RETENTION_DAYS)
        if expires_at > now:
            data = {name: _stored_time(value) if name in timestamps else value for name, value in row.items()}
            data['deleted_at'] = None
            for flag in ('all_day',):
                if flag in data and data[flag] is not None:
                    data[flag] = bool(data[flag])
            day = str(row.get('start_date') or row.get('date') or '')[:10]
            title = str(row.get('title') or '')
            label = f'{title} ({day})' if day else title
            conn.execute(text(
                "INSERT INTO undo_stash (token, kind, payload, expires_at, module, label, owner, deleted_by, deleted_at, record_id) "
                "VALUES (:token, 'reminder', :payload, :expires_at, 'reminders', :label, :owner, '', :deleted_at, :record_id)"
            ), {
                'token': secrets.token_hex(16),
                'payload': json.dumps({'row': data}, default=str),
                'expires_at': expires_at.strftime('%Y-%m-%d %H:%M:%S.%f'),
                'label': label[:256],
                'owner': str(row.get('creator') or ''),
                'deleted_at': deleted_at.strftime('%Y-%m-%d %H:%M:%S.%f'),
                'record_id': row['id'],
            })
            moved += 1
        conn.execute(text('DELETE FROM reminder WHERE id = :id'), {'id': row['id']})
    return moved


def fill_trash_record_ids(conn) -> int:
    """Note which record each trash entry holds, for entries made before record_id existed."""
    rows = conn.execute(text(
        "SELECT id, payload FROM undo_stash WHERE module IS NOT NULL AND record_id IS NULL"
    )).fetchall()
    filled = 0
    for stash_id, payload in rows:
        try:
            data = json.loads(payload or '{}')
        except ValueError:
            continue
        record = data.get('row') or data.get('rule') or {}
        if isinstance(record, dict) and isinstance(record.get('id'), int):
            conn.execute(
                text('UPDATE undo_stash SET record_id = :record_id WHERE id = :id'),
                {'record_id': record['id'], 'id': stash_id},
            )
            filled += 1
    return filled


# Tables with a trash, and the trash kinds whose entries hold their ids (see app/models.py TRASHABLE)
AUTOINCREMENT_TABLES = {
    'shopping_item': ('shopping_item',),
    'note': ('note',),
    'recipe': ('recipe',),
    'expiry_item': ('expiry_item',),
    'chore': ('chore',),
    'recurring_chore': ('chore_rule',),
    'reminder': ('reminder',),
    'recurring_reminder': ('reminder_rule',),
    'expense_entry': ('expense_entry',),
    'recurring_expense': ('expense_rule',),
    # The trash itself: an entry's id, as listed by flask trash list, never names a later entry
    'undo_stash': (),
}
# Rows a trash entry holds besides its main record: (kind, payload key) -> table
_TRASHED_CHILDREN = {('chore_rule', 'chores'): 'chore', ('expense_rule', 'entries'): 'expense_entry'}


def _ids_held_in_trash(conn) -> dict:
    """{table: highest id held by a trash entry}, so a rebuilt table never hands those ids out again."""
    held: dict = {}
    if not has_column(conn, 'undo_stash', 'module'):
        return held
    kind_tables = {kind: table for table, kinds in AUTOINCREMENT_TABLES.items() for kind in kinds}
    rows = conn.execute(text(
        "SELECT kind, payload FROM undo_stash WHERE module IS NOT NULL"
    )).fetchall()
    for kind, payload in rows:
        try:
            data = json.loads(payload or '{}')
        except ValueError:
            continue
        found = []
        main = data.get('row') or data.get('rule')
        if kind in kind_tables and isinstance(main, dict):
            found.append((kind_tables[kind], main.get('id')))
        for (child_kind, key), table in _TRASHED_CHILDREN.items():
            if kind == child_kind:
                found.extend((table, child.get('id')) for child in data.get(key) or [] if isinstance(child, dict))
        for table, record_id in found:
            if isinstance(record_id, int):
                held[table] = max(held.get(table, 0), record_id)
    return held


def use_autoincrement(conn, table: str, held_id: int = 0) -> bool:
    """Rebuild a SQLite ``table`` with AUTOINCREMENT. No-op on PostgreSQL (sequences already skip used ids)."""
    if _dialect_name(conn) != 'sqlite':
        return False
    # Keep the historical SQLite rebuild path for tests that still open a temp file.
    import sqlite3 as _sqlite3

    raw = conn.connection.dbapi_connection
    cur = raw.cursor()
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    if cur.fetchone() is None or has_autoincrement(conn, table):
        return False
    cur.execute(f'PRAGMA table_info({_quote_ident(table)})')
    columns = cur.fetchall()
    keys = [c for c in columns if c[5]]
    if len(keys) != 1 or keys[0][1] != 'id' or 'INT' not in (keys[0][2] or '').upper():
        log.warning('Not rebuilding %s with AUTOINCREMENT: its primary key is not a single integer id', table)
        return False
    definitions = []
    for _cid, name, type_, notnull, default, pk in columns:
        if pk:
            definitions.append(f'{_quote_ident(name)} INTEGER PRIMARY KEY AUTOINCREMENT')
            continue
        column = f'{_quote_ident(name)} {type_ or ""}'.rstrip()
        if notnull:
            column += ' NOT NULL'
        if default is not None:
            column += f' DEFAULT {default}'
        definitions.append(column)
    cur.execute(f'PRAGMA index_list({_quote_ident(table)})')
    for _seq, index_name, unique, origin, _partial in cur.fetchall():
        if unique and origin == 'u':
            cur.execute(f'PRAGMA index_info({_quote_ident(index_name)})')
            names = ', '.join(_quote_ident(r[2]) for r in sorted(cur.fetchall()))
            definitions.append(f'UNIQUE ({names})')
    cur.execute(f'PRAGMA foreign_key_list({_quote_ident(table)})')
    foreign: dict = {}
    for fk_id, _seq, ref_table, from_col, to_col, on_update, on_delete, _match in cur.fetchall():
        entry = foreign.setdefault(fk_id, {'table': ref_table, 'from': [], 'to': [], 'update': on_update, 'delete': on_delete})
        entry['from'].append(from_col)
        entry['to'].append(to_col)
    for fk in foreign.values():
        clause = (f"FOREIGN KEY ({', '.join(_quote_ident(c) for c in fk['from'])}) REFERENCES {_quote_ident(fk['table'])}"
                  + (f" ({', '.join(_quote_ident(c) for c in fk['to'] if c)})" if any(fk['to']) else ''))
        if fk['update'] and fk['update'] != 'NO ACTION':
            clause += f" ON UPDATE {fk['update']}"
        if fk['delete'] and fk['delete'] != 'NO ACTION':
            clause += f" ON DELETE {fk['delete']}"
        definitions.append(clause)
    cur.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,))
    indexes = [r[0] for r in cur.fetchall()]
    names = ', '.join(_quote_ident(c[1]) for c in columns)
    new = _quote_ident(table + '__autoincrement')
    conn.commit()
    cur.execute('PRAGMA foreign_keys')
    foreign_keys_on = bool(cur.fetchone()[0])
    if foreign_keys_on:
        cur.execute('PRAGMA foreign_keys=OFF')
    try:
        cur.execute('BEGIN IMMEDIATE')
        cur.execute(f"CREATE TABLE {new} ({', '.join(definitions)})")
        cur.execute(f"INSERT INTO {new} ({names}) SELECT {names} FROM {_quote_ident(table)}")
        cur.execute(f"DROP TABLE {_quote_ident(table)}")
        cur.execute(f"ALTER TABLE {new} RENAME TO {_quote_ident(table)}")
        for sql in indexes:
            cur.execute(sql)
        cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {_quote_ident(table)}")
        start = max(cur.fetchone()[0], held_id or 0)
        cur.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, start))
        cur.execute(f"PRAGMA foreign_key_check({_quote_ident(table)})")
        if cur.fetchall():
            raise _sqlite3.IntegrityError(f'foreign key check failed after rebuilding {table}')
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        if foreign_keys_on:
            cur.execute('PRAGMA foreign_keys=ON')
    return True


def purge_expired_stashes(conn, now: datetime | None = None) -> int:
    """Delete undo stashes and trash entries whose time is up."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    result = conn.execute(
        text('DELETE FROM undo_stash WHERE expires_at < :now'),
        {'now': now.strftime('%Y-%m-%d %H:%M:%S.%f')},
    )
    return result.rowcount or 0


def fail_interrupted_downloads(conn) -> int:
    """Downloads run in a thread of the app, so one still pending at startup was cut off by a restart."""
    result = conn.execute(text("UPDATE media SET status='error', progress=NULL WHERE status='pending'"))
    return result.rowcount or 0


def remove_leftover_pdf_originals(conn, pdf_dir: str) -> list:
    """Delete the uncompressed PDFs that older versions kept next to each compressed one.

    A file goes only when a row names it as its upload, that row's compressed file is on
    disk, and no row serves that name as its compressed file. Nothing matches on a later
    start, so this is safe to run every time.
    """
    rows = conn.execute(text('SELECT filename, compressed_path FROM pdf')).fetchall()
    served = {compressed for _filename, compressed in rows if compressed}
    removed = []
    for filename, compressed in rows:
        name = os.path.basename(filename or '')
        if not name or name != filename or name in served or name in removed:
            continue
        if not compressed or not os.path.isfile(os.path.join(pdf_dir, compressed)):
            continue
        path = os.path.join(pdf_dir, name)
        if os.path.isfile(path):
            os.remove(path)
            removed.append(name)
    if removed:
        log.warning('Removed %d uncompressed PDF original(s) left by an older version: %s', len(removed), ', '.join(removed))
    return removed


def fill_missing_recurring_expense_uids(conn) -> int:
    """Give recurring expenses a uid when older rows lack one."""
    rows = conn.execute(text(
        "SELECT id FROM recurring_expense WHERE uid IS NULL OR uid = ''"
    )).fetchall()
    for (row_id,) in rows:
        conn.execute(
            text('UPDATE recurring_expense SET uid = :uid WHERE id = :id'),
            {'uid': secrets.token_hex(16), 'id': row_id},
        )
    return len(rows)


def _step(conn, description: str, fn, *args) -> bool:
    try:
        fn(*args)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        log.exception('Database upgrade step failed: %s', description)
        return False


def run(engine, pdf_dir: str | None = None) -> bool:
    """Bring the database behind ``engine`` up to date. Returns True if every step succeeded.

    ``engine`` is a SQLAlchemy Engine (the one Flask-SQLAlchemy already opened). A filesystem
    path string is still accepted for older tests that open a temporary SQLite file.
    """
    owns_engine = False
    if isinstance(engine, str):
        from sqlalchemy import create_engine
        engine = create_engine('sqlite:///' + engine)
        owns_engine = True
    try:
        conn = engine.connect()
    except Exception:
        log.exception('Could not open the database to upgrade it')
        if owns_engine:
            engine.dispose()
        return False
    ok = True
    try:
        for table, column, type_spec, default in COLUMNS:
            ok &= _step(conn, f'add {table}.{column}', ensure_column, conn, table, column, type_spec, default)
        ok &= _step(conn, 'mark interrupted downloads as failed', fail_interrupted_downloads, conn)
        ok &= _step(conn, 'backfill reminder start_date', conn.execute,
                    text("UPDATE reminder SET start_date = date WHERE start_date IS NULL AND date IS NOT NULL"))
        ok &= _step(conn, 'backfill reminder start_time', conn.execute,
                    text("UPDATE reminder SET start_time = time WHERE start_time IS NULL AND time IS NOT NULL"))
        dialect = _dialect_name(conn)
        for sql in TABLES:
            name = sql.split('EXISTS', 1)[1].split('(', 1)[0].strip()
            ok &= _step(conn, f'create table {name}', conn.execute, text(_type_spec(sql, dialect)))
        for table, column, type_spec, default in LATE_COLUMNS:
            ok &= _step(conn, f'add {table}.{column}', ensure_column, conn, table, column, type_spec, default)
        for frequency, unit in (('daily', 'day'), ('weekly', 'week'), ('monthly', 'month')):
            ok &= _step(
                conn,
                f'backfill recurring_reminder unit for {frequency}',
                conn.execute,
                text(
                    "UPDATE recurring_reminder SET unit = :unit "
                    "WHERE (unit IS NULL OR unit = '') AND frequency = :frequency"
                ),
                {'unit': unit, 'frequency': frequency},
            )
        # Anything else is scheduled monthly by the app's legacy fallback, so store that
        ok &= _step(conn, 'default recurring_reminder unit', conn.execute,
                    text("UPDATE recurring_reminder SET unit = 'month' WHERE unit IS NULL OR unit = ''"))
        ok &= _step(conn, 'give recurring expenses a uid', fill_missing_recurring_expense_uids, conn)
        ok &= _step(conn, 'note which record each trash entry holds', fill_trash_record_ids, conn)
        held = {}
        try:
            held = _ids_held_in_trash(conn)
        except Exception:
            log.exception('Could not read which ids the trash holds')
        # SQLite only: rebuild trashable tables with AUTOINCREMENT so deleted ids are never reused
        if dialect == 'sqlite':
            for table in AUTOINCREMENT_TABLES:
                try:
                    use_autoincrement(conn, table, held.get(table, 0))
                    conn.commit()
                except Exception:
                    ok = False
                    conn.rollback()
                    log.exception('Database upgrade step failed: AUTOINCREMENT for %s', table)
        ok &= _step(conn, 'move trashed reminders to the shared trash', move_reminder_trash, conn)
        ok &= _step(conn, 'purge expired trash', purge_expired_stashes, conn)
        if pdf_dir and os.path.isdir(pdf_dir):
            ok &= _step(conn, 'remove leftover PDF originals', remove_leftover_pdf_originals, conn, pdf_dir)
    finally:
        conn.close()
        if owns_engine:
            engine.dispose()
    if not ok:
        log.warning('Some database upgrade steps failed; see the errors above. The app will keep running.')
    return ok
