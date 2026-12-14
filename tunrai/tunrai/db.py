"""Scoped sessions and append-only migration receipts."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import threading
import warnings
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
OVERRIDE = threading.local()
OLD_PREFIX = 'DURAI_'
NEW_PREFIX = 'TUNRAI_'
WARNED = set()
MISSING = object()

def old_name(name):
    # Sample: Name TUNRAI_API_PORT returns DURAI_API_PORT. Name PATH returns PATH.
    return OLD_PREFIX + name[len(NEW_PREFIX):] if name.startswith(NEW_PREFIX) else name

def env_get(environ, name, default=None):
    # Sample: Set DURAI_API_PORT=8180 only. Read TUNRAI_API_PORT. Check 8180 and one warning.
    environ = os.environ if environ is None else environ
    if name in environ:
        return environ[name]
    legacy = old_name(name)
    if legacy != name and legacy in environ:
        if legacy not in WARNED:
            WARNED.add(legacy)
            warnings.warn(legacy + ' is deprecated. Use ' + name + '.', DeprecationWarning, stacklevel=2)
        return environ[legacy]
    return default

def env_has(environ, name):
    # Sample: Set DURAI_EGRESS_BOUNDARY only. Ask TUNRAI_EGRESS_BOUNDARY. Check True.
    return env_get(environ, name, MISSING) is not MISSING

def env_item(environ, name):
    # Sample: Set neither name. Read TUNRAI_SUPABASE_URL. Check KeyError.
    value = env_get(environ, name, MISSING)
    if value is MISSING:
        raise KeyError(name)
    return value

def private_root(root):
    # Sample: Root R holds no private folder. R.parent/durai/private exists. Return R.parent/durai/private. Both exist or none: return R/private.
    current = Path(root) / 'private'
    legacy = Path(root).parent / 'durai' / 'private'
    return legacy if not current.exists() and legacy.exists() else current

def migration_text(path):
    # Sample: Read core_0001.sql with durai_core in it. Return the text with tunrai_core. Read a file with rename_tunrai in its name. Return the text unchanged.
    text = Path(path).read_text(encoding='utf-8')
    if 'rename_tunrai' in Path(path).name:
        return text
    return text.replace('DURAI', 'TUNRAI').replace('Durai', 'Tunrai').replace('durai', 'tunrai')

def server():
    # Sample: Read no override and no environment. Return 127.0.0.1, port 54410, and private/local.json.
    value = getattr(OVERRIDE, 'server', None)
    if value:
        return value
    return {'host': env_get(None, 'TUNRAI_DB_HOST', '127.0.0.1'), 'port': int(env_get(None, 'TUNRAI_DB_PORT', '54410')),
            'settings': env_get(None, 'TUNRAI_SETTINGS', str(private_root(ROOT) / 'local.json'))}

@contextmanager
def use_server(host, port, settings_path):
    # Sample: Point this thread at 127.0.0.1 port 55001 with settings S-1. Restore the default after the block.
    previous = getattr(OVERRIDE, 'server', None)
    OVERRIDE.server = {'host': host, 'port': int(port), 'settings': str(settings_path)}
    try:
        yield OVERRIDE.server
    finally:
        OVERRIDE.server = previous

def settings():
    # Sample: Set TUNRAI_SETTINGS to /run/tunrai/settings.json. Return its passwords.
    # Sample: Settings list durai_runtime only. Return the password under tunrai_runtime.
    values = json.loads(Path(server()['settings']).read_text(encoding='utf-8'))
    passwords = values.get('passwords')
    if isinstance(passwords, dict):
        values['passwords'] = {('tunrai' + role[5:] if role.startswith('durai_') else role): password for role, password in passwords.items()}
    return values

def legacy_role(admin, role):
    # Sample: Role tunrai_runtime is absent and durai_runtime exists. Return durai_runtime. Role tunrai_runtime exists. Return tunrai_runtime.
    for name in (role, 'durai' + role[6:] if role.startswith('tunrai_') else role):
        if admin.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (name,)).fetchone():
            return name
    return None

def ledger_table(admin):
    # Sample: A database holds durai_core.migration only. Return durai_core.migration. A new database returns tunrai_core.migration.
    for table in ('tunrai_core.migration', 'durai_core.migration'):
        row = admin.execute('SELECT to_regclass(%s) AS found', (table,)).fetchone()
        if (row['found'] if isinstance(row, dict) else row[0]):
            return table
    return 'tunrai_core.migration'

def connect(role='tunrai_runtime', database='tunrai_local', **kwargs):
    # Sample: Connect as postgres to tunrai_test on port 54410. Log in as supabase_admin.
    # The Supabase image reserves extension ownership for supabase_admin.
    login = 'supabase_admin' if role == 'postgres' else role
    target = server()
    return psycopg.connect(host=target['host'], port=target['port'], user=login,
                           password=settings()['passwords'][role], dbname=database,
                           row_factory=dict_row, connect_timeout=5, **kwargs)

@contextmanager
def transaction(role='tunrai_runtime', database='tunrai_local'):
    with connect(role, database) as connection:
        connection.execute("SET statement_timeout='10s'; SET lock_timeout='5s'")
        yield connection

def prepare(database='tunrai_local', skip=()):
    # Sample: Prepare tunrai_test with skip core_0010.sql. Apply core_0001.sql to core_0009.sql and core_0011.sql. Leave core_0010.sql unapplied.
    if database not in ('tunrai_local', 'tunrai_test') and not re.fullmatch(r'tunrai_restore_[a-f0-9]{12}', database):
        raise ValueError('Database is outside local Tunrai ownership')
    with connect('postgres', 'postgres', autocommit=True) as admin:
        for role, password in settings()['passwords'].items():
            if role == 'postgres':
                continue
            if not legacy_role(admin, role):
                admin.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}')
                              .format(sql.Identifier(role), sql.Literal(password)))
        if not admin.execute('SELECT 1 FROM pg_database WHERE datname=%s', (database,)).fetchone():
            admin.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0 ENCODING \'UTF8\'').format(sql.Identifier(database)))
        admin.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(database)))
        for role in settings()['passwords']:
            if role != 'postgres':
                admin.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}')
                              .format(sql.Identifier(database), sql.Identifier(legacy_role(admin, role))))
    migrations = []
    with connect('postgres', database) as admin:
        ledger = ledger_table(admin)
        admin.execute('CREATE SCHEMA IF NOT EXISTS ' + ledger.split('.')[0])
        admin.execute('CREATE TABLE IF NOT EXISTS ' + ledger + '(name text PRIMARY KEY, digest text NOT NULL, applied_at timestamptz NOT NULL DEFAULT clock_timestamp())')
        admin.execute("SELECT pg_advisory_xact_lock(hashtext('tunrai-migration'))")
        for path in sorted((ROOT / 'migrations/retired').glob('*.sql')):
            before = admin.execute('SELECT digest FROM ' + ledger + ' WHERE name=%s', (path.name,)).fetchone()
            if before and before['digest'] != hashlib.sha256(path.read_bytes()).hexdigest():
                raise ValueError('Applied retired migration changed: ' + path.name)
        for path in sorted(item for item in (ROOT / 'migrations/core').glob('*.sql') if item.name not in skip and not item.name.endswith('.down.sql')):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            ledger = ledger_table(admin)
            before = admin.execute('SELECT digest FROM ' + ledger + ' WHERE name=%s', (path.name,)).fetchone()
            if before and before['digest'] != digest:
                raise ValueError('Applied migration changed: ' + path.name)
            if not before:
                admin.execute(migration_text(path), prepare=False)
                admin.execute('INSERT INTO ' + ledger_table(admin) + '(name,digest) VALUES(%s,%s)', (path.name, digest))
            migrations.append({'name': path.name, 'sha256': digest})
    return migrations
