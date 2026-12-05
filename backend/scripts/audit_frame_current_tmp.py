"""Read-only inspection of the latest frame replacement and remote catalog."""
import json
from concurrent.futures import ThreadPoolExecutor
from app.database import SyncSessionLocal
from app.config import settings
from app.models import FrameReparseRun, FrameComparisonRun
from app.services.frame_reparse import catalog

def audit(pair):
    source, item = pair
    source = dict(source, token=getattr(settings, source['credential_side'] + '_data_access_token'))
    library_id = item.get('new_library_id') or item['library_id']
    rows = catalog(source, {'pid': library_id, 'resourceCode': 'dwgTemplate', 'types': ['folder', 'file']})
    keys = ('id', 'pid', 'name', 'code', 'type', 'createTime', 'updateTime', 'dwgTemplateParsed', 'dwgTemplateFileAddress', 'dwgTemplateThumbnail')
    old = {identifier: {str(force): [{k: row.get(k) for k in ('id', 'name', 'pid', 'delete', 'deleted', 'isDeleted', 'updateTime')} for row in catalog(source, {'id': identifier, 'force': force})] for force in (False, True)} for identifier in item.get('deleted_ids', [])}
    return {'label': source['label'], 'library_id': library_id, 'templates': [{k: row.get(k) for k in keys} for row in rows], 'deleted_ids_current': old}

with SyncSessionLocal() as db:
    run = db.query(FrameReparseRun).order_by(FrameReparseRun.id.desc()).first()
    print(json.dumps({'latest_run': run.id, 'status': run.status, 'created': str(run.created_at), 'file': run.file_snapshot['name']}, ensure_ascii=False))
    with ThreadPoolExecutor(max_workers=2) as pool:
        for result in pool.map(audit, zip(run.source_configs, run.items)):
            print(json.dumps(result, ensure_ascii=False))
    report = db.query(FrameComparisonRun).order_by(FrameComparisonRun.id.desc()).first()
    print(json.dumps({'report': report.id, 'status': report.status, 'error': report.error, 'has_differences': report.report.get('has_differences') if report.report else None}, ensure_ascii=False, default=str))
