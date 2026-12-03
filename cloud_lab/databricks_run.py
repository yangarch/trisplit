import base64
import csv
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from databricks.sdk.service import workspace as _workspace, catalog as _catalog, jobs as _jobs

def bootstrap_databricks(w, root, evidence):
    sys.path.insert(0,str(root))
    from contract import compare_metrics, write_csv, METRIC_FIELDS
    evidence.mkdir(parents=True,exist_ok=True)
    catalogs=[c.name for c in w.catalogs.list()]
    if 'workspace' not in catalogs:
        raise RuntimeError('Inspect available catalogs before choosing a writable namespace')
    catalog='workspace'
    schema='trisplit_cloud_lab_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    w.schemas.create(name=schema,catalog_name=catalog,comment='Isolated trisplit synthetic lab')
    w.volumes.create(catalog,schema,'inputs',_catalog.VolumeType.MANAGED)
    volume=f'/Volumes/{catalog}/{schema}/inputs'
    manifest=json.loads((root/'generated/manifest.json').read_text())
    if manifest.get('dataset') != 'synthetic':
        raise ValueError('This runner uploads synthetic fixtures only')
    allowed={'06_conflict.csv'}
    for batch in manifest['batches']:
        allowed.update({batch['scenario']+'.csv','expected_'+batch['scenario']+'.csv'})
    for path in sorted((root/'generated/inputs'/name for name in allowed)):
        with path.open('rb') as handle:
            w.files.upload(volume+'/'+path.name,handle,overwrite=False)
    user=w.current_user.me().user_name
    notebook_path=f'/Users/{user}/{schema}'
    w.workspace.import_(notebook_path,content=base64.b64encode((root/'generated/databricks/trisplit_lab.py').read_bytes()).decode(),
                        format=_workspace.ImportFormat.SOURCE,language=_workspace.Language.PYTHON,overwrite=False)
    created=w.jobs.create(name='trisplit-cloud-lab-20261202',max_concurrent_runs=1,timeout_seconds=1200,
        parameters=[_jobs.JobParameterDefinition(name='scenario',default='01_initial')],
        tasks=[_jobs.Task(task_key='validate_batch',notebook_task=_jobs.NotebookTask(notebook_path=notebook_path,
            base_parameters=dict(catalog=catalog,schema=schema,scenario='{{job.parameters.scenario}}')))])
    report=dict(platform='databricks',dataset='synthetic',catalog=catalog,schema=schema,
                notebook_path=notebook_path,job_id=created.job_id,runs=[])
    (evidence/'databricks.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'databricks_job_created':created.job_id,'schema':schema}),flush=True)
import hashlib
import time

def resume_databricks(w, root, evidence):
    receipt=evidence/'databricks.json'
    report=json.loads(receipt.read_text())
    if report.get('completed') and report.get('conflicting_version_rejected'):
        print('All scenarios already verified; no new runs submitted')
        return
    volume=f"/Volumes/{report['catalog']}/{report['schema']}/inputs"
    from contract import compare_metrics,write_csv,METRIC_FIELDS

    def save():
        receipt.write_text(json.dumps(report,indent=2)+'\n')

    def await_run(run_id):
        previous=None
        def progress(run):
            nonlocal previous
            current=dict(run_id=run.run_id,state=run.state.as_dict(),run_url=run.run_page_url)
            if current!=previous:
                previous=current
                report['current_run']=current
                save()
                print(json.dumps(current),flush=True)
        return w.jobs.wait_get_run_job_terminated_or_skipped(run_id=run_id,timeout=timedelta(minutes=15),callback=progress)

    def metric_result(scenario):
        downloaded=w.files.download(volume+f'/actual_{scenario}.csv')
        actual=list(csv.DictReader(io.StringIO(downloaded.contents.read().decode('utf-8-sig'))))
        with (root/'generated/inputs'/f'expected_{scenario}.csv').open(newline='') as handle:
            expected=list(csv.DictReader(handle))
        cells=compare_metrics(expected,actual)
        write_csv(evidence/f'databricks_actual_{scenario}.csv',actual,METRIC_FIELDS)
        metadata=json.loads(w.files.download(volume+f'/evidence_{scenario}.json').contents.read())
        assert metadata['input_sha256']==hashlib.sha256((root/'generated/inputs'/f'{scenario}.csv').read_bytes()).hexdigest()
        (evidence/f'databricks_evidence_{scenario}.json').write_text(json.dumps(metadata,indent=2)+'\n')
        return cells

    def submit(scenario):
        wait=w.jobs.run_now(report['job_id'],job_parameters={'scenario':scenario})
        return wait.response.run_id

    completed={r['scenario'] for r in report['runs']}
    recent=list(w.jobs.list_runs(job_id=report['job_id'],limit=25))
    for scenario in ['01_initial','02_replay','03_late','04_correction','05_stale_replay']:
        if scenario in completed:
            continue
        matches=[r for r in recent if any(p.name=='scenario' and p.value==scenario for p in (r.job_parameters or []))]
        run_id=matches[0].run_id if matches else submit(scenario)
        run=await_run(run_id)
        cells=metric_result(scenario)
        record=dict(scenario=scenario,run_id=run.run_id,run_url=run.run_page_url,metric_cells=cells,matched=True)
        report['runs'].append(record)
        save()
        print(json.dumps(record),flush=True)
    # Retrieve matching execution hashes for the first run too.
    for scenario in completed:
        metric_result(scenario)
    conflict_id=submit('06_conflict')
    try:
        await_run(conflict_id)
    except Exception:
        failed=w.jobs.get_run(conflict_id)
        output=w.jobs.get_run_output(failed.tasks[0].run_id)
        message=(output.error or '')+' '+(output.error_trace or '')
        if 'Conflicting source version' not in message:
            raise RuntimeError('Conflict run failed for a different reason; inspect output')
        report['conflicting_version_rejected']=True
        report['conflict_run_id']=conflict_id
        report['conflict_run_url']=failed.run_page_url
        save()
    else:
        raise AssertionError('Conflicting version was unexpectedly accepted')
    # A successful stale replay after rejection confirms the target state still matches.
    post=await_run(submit('05_stale_replay'))
    report['post_conflict_metric_cells']=metric_result('05_stale_replay')
    report['post_conflict_run_id']=post.run_id
    report['post_conflict_run_url']=post.run_page_url
    report['completed']=True
    report.pop('current_run',None)
    save()
    print(json.dumps(dict(platform='databricks',completed=True,scenarios=5,conflict_rejected=True)),flush=True)

if __name__ == '__main__':
    import argparse
    from databricks.sdk import WorkspaceClient
    from databricks.sdk.oauth import OAuthClient
    parser=argparse.ArgumentParser(description='Run or resume the synthetic trisplit Databricks Job lab')
    parser.add_argument('--host',required=True)
    parser.add_argument('--evidence-dir',type=Path,required=True)
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    root=Path(__file__).resolve().parent
    evidence=args.evidence_dir.resolve()
    if evidence.is_relative_to(root.parent):
        parser.error('Keep account-specific execution evidence outside the public repository')
    evidence.mkdir(parents=True,exist_ok=True)
    receipt=evidence/'databricks.json'
    if receipt.exists() and not args.resume:
        parser.error('Receipt already exists: use --resume or choose a new evidence directory')
    if args.resume and not receipt.exists():
        parser.error('No receipt found to resume')
    consent=OAuthClient.from_host(args.host,'databricks-cli','http://localhost:8020',scopes=['all-apis']).initiate_consent()
    credentials=consent.launch_external_browser()
    w=WorkspaceClient(host=args.host,credentials_strategy=credentials)
    if not args.resume:
        bootstrap_databricks(w,root,evidence)
    resume_databricks(w,root,evidence)
