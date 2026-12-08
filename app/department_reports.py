"""Read-only report inputs for an employee with department reporting rights."""
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .section_access import department_key


SECTIONS = ('workload', 'funnel', 'metrics', 'carriers')


def enabled(viewer):
    return bool(viewer.get('role') != 'manager' and viewer.get('view_dept_kpi')
                and department_key(viewer.get('department')))


def roster(viewer, staff):
    department = department_key(viewer.get('department'))
    include_department = enabled(viewer)
    return [e for e in staff if e['login'] == viewer['login'] or
            (include_department and department_key(e.get('department')) == department)]


def _view(con, table, condition):
    con.execute(f'CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE {condition}')


@contextmanager
def reader(source, people, section, cutoff=None):
    """A private SQLite snapshot. TEMP tables never affect another request or sync."""
    path = source.execute('PRAGMA database_list').fetchone()[2]
    uri = Path(path).as_uri() + '?mode=ro' if path else ':memory:'
    with closing(sqlite3.connect(uri, uri=True)) as con:
        if not path:
            con.deserialize(source.serialize())
        con.row_factory = sqlite3.Row
        con.execute('BEGIN')
        con.execute('CREATE TEMP TABLE dept_people(login TEXT PRIMARY KEY)')
        con.executemany('INSERT INTO dept_people VALUES (?)', [(e['login'],) for e in people])
        if section == 'carriers':
            _view(con, 'forwarder_orders', 'emp IN dept_people')
        elif section == 'metrics' and cutoff is None:
            for table in ('forwarder_orders', 'supply_funnel', 'supplier_orders',
                          'sales', 'receivables', 'crm_deals'):
                _view(con, table, 'emp IN dept_people')
            con.execute('CREATE TEMP VIEW sales_objects AS SELECT rowid,* FROM main.sales_objects WHERE emp IN dept_people')
            _view(con, 'transport_requests', """emp IN dept_people OR sales_manager IN
                  (SELECT onec_manager FROM main.employees WHERE login IN dept_people AND onec_manager <> '')""")
            _view(con, 'sales_actions', 'obj_id IN (SELECT id FROM sales_objects)')
        elif section == 'metrics':
            _operations(con, cutoff)
        con.execute('PRAGMA query_only=ON')
        yield con


def _operations(con, cutoff):
    con.execute('CREATE TEMP TABLE dept_entities(source TEXT, entity_id TEXT, PRIMARY KEY(source,entity_id))')
    owner = """(json_extract(coalesce(summary,payload),'$.owner') IN dept_people
                OR json_extract(coalesce(summary,payload),'$.sales_owner') IN dept_people)"""
    con.execute(f"""INSERT INTO dept_entities SELECT source,entity_id FROM main.operations_snapshots
                WHERE id IN (SELECT id FROM (SELECT id, row_number() OVER (
                         PARTITION BY source,entity_id ORDER BY observed_at DESC,id DESC) AS n
                         FROM main.operations_snapshots WHERE observed_at<=?) WHERE n=1)
                AND NOT deleted AND {owner}""", (cutoff,))
    _view(con, 'operations_snapshots', f'(source,entity_id) IN dept_entities AND ({owner} OR deleted)')
    _view(con, 'operations_events', '(source,entity_id) IN dept_entities')
