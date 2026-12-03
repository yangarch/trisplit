import csv
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import sqlparse

_root=Path(__file__).resolve().parent
sys.path.insert(0,str(_root))
from contract import compare_metrics, write_csv, METRIC_FIELDS

def _statements(text):
    # Native scripting blocks are sent as one statement through Python Connector.
    wrapped=re.sub(r'(?ms)^DECLARE\n.*?^END;',lambda m:'EXECUTE IMMEDIATE $$\n'+m[0]+'\n$$;',text)
    return sqlparse.split(wrapped)

def run_snowflake(connection, *, evidence_dir):
    generated=_root/'generated'
    evidence=Path(evidence_dir).resolve()
    if evidence.is_relative_to(_root.parent):
        raise ValueError('Keep account-specific execution evidence outside the public repository')
    evidence.mkdir(parents=True,exist_ok=True)
    report=dict(platform='snowflake',dataset='synthetic',recorded_at=datetime.now(timezone.utc).isoformat(),
                transport='official_python_connector_oauth',scenarios=[],query_history=[])
    cur=connection.cursor()

    def execute(statement):
        cur.execute(statement)
        report['query_history'].append({'query_id':cur.sfqid,'statement_type':statement.lstrip().split()[0]})
        if cur.description:
            columns=[column[0].lower() for column in cur.description]
            return [dict(zip(columns,row)) for row in cur.fetchall()]
        return []

    def run_file(filename):
        actual=None
        for statement in _statements((generated/'snowflake'/filename).read_text()):
            rows=execute(statement)
            if rows and set(rows[0])==set(METRIC_FIELDS):
                actual=rows
        return actual

    execute("ALTER SESSION SET QUERY_TAG='trisplit_cloud_lab_20261202'")
    run_file('00_setup.sql')
    print('SNOWFLAKE_SETUP_COMPLETE',flush=True)
    manifest=json.loads((generated/'manifest.json').read_text())
    if manifest.get('dataset') != 'synthetic':
        raise ValueError('This runner uploads synthetic fixtures only')
    allowed={'06_conflict.csv'}
    for batch in manifest['batches']:
        allowed.update({batch['scenario']+'.csv','expected_'+batch['scenario']+'.csv'})
    for path in sorted((generated/'inputs'/name for name in allowed)):
        execute(f"PUT 'file://{path}' @INPUT_STAGE AUTO_COMPRESS=FALSE OVERWRITE=TRUE")
    print('SYNTHETIC_FILES_STAGED',flush=True)
    for scenario in ['01_initial','02_replay','03_late','04_correction','05_stale_replay']:
        started=time.monotonic()
        actual=run_file(scenario+'.sql')
        with (generated/'inputs'/f'expected_{scenario}.csv').open(newline='') as f:
            expected=list(csv.DictReader(f))
        cells=compare_metrics(expected,actual or [])
        write_csv(evidence/f'snowflake_actual_{scenario}.csv',actual,METRIC_FIELDS)
        record=dict(scenario=scenario,metric_cells=cells,matched=True,
                    input_sha256=hashlib.sha256((generated/'inputs'/f'{scenario}.csv').read_bytes()).hexdigest(),
                    elapsed_seconds=round(time.monotonic()-started,3))
        report['scenarios'].append(record)
        (evidence/'snowflake.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(record),flush=True)
    try:
        run_file('06_conflict.sql')
    except Exception as error:
        if 'conflicting_version' not in str(error).lower() and 'conflicting source version' not in str(error).lower():
            raise
        report['conflicting_version_rejected']=True
        report['conflict_error_code']=getattr(error,'errno',None)
    else:
        raise AssertionError('Conflicting version was unexpectedly accepted')
    actual=execute('SELECT check_name,entity,metric,value FROM validation_metrics ORDER BY check_name,entity,metric')
    report['post_conflict_metric_cells']=compare_metrics(expected,actual)
    report['warehouse']=execute("SHOW WAREHOUSES LIKE 'TRISPLIT_LAB_WH'")
    # Keep only size/autosuspend/state, not all account administration fields.
    report['warehouse']=[{k:v for k,v in row.items() if k in ('name','state','size','auto_suspend')}
                         for row in report['warehouse']]
    execute('ALTER WAREHOUSE TRISPLIT_LAB_WH SUSPEND')
    state=execute("SHOW WAREHOUSES LIKE 'TRISPLIT_LAB_WH'")
    report['warehouse_after_suspend']=[{k:v for k,v in row.items() if k in ('name','state','size','auto_suspend')} for row in state]
    report['completed']=True
    (evidence/'snowflake.json').write_text(json.dumps(report,indent=2,default=str)+'\n')
    print(json.dumps(dict(platform='snowflake',completed=True,scenarios=len(report['scenarios']),
                         conflict_rejected=True,evidence=str(evidence/'snowflake.json'))),flush=True)


if __name__ == '__main__':
    import argparse
    import snowflake.connector
    parser=argparse.ArgumentParser(description='Run synthetic trisplit Snowflake scenarios through the official connector')
    parser.add_argument('--account',required=True)
    parser.add_argument('--role',default='SYSADMIN')
    parser.add_argument('--evidence-dir',type=Path,required=True)
    args=parser.parse_args()
    with snowflake.connector.connect(account=args.account,authenticator='OAUTH_AUTHORIZATION_CODE',
            role=args.role,client_store_temporary_credential=False,
            enable_server_session_keep_alive_auto_detection=False) as connection:
        run_snowflake(connection,evidence_dir=args.evidence_dir)
