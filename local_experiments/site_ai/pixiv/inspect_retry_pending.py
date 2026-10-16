import os,json
from pathlib import Path
from datetime import datetime
from sqlalchemy import create_engine,text
from sqlalchemy.orm import Session
from aichiver.crawl.frontier.operator import frontier_page,frontier_sweep
engine=create_engine(os.environ['AICHIVER_DATABASE_URL'])
report={}
with Session(engine) as db:
 db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
 report['frontier']=frontier_page(db,after_url_id=None,limit=250)
 report['sweep']=frontier_sweep(db)
 report['apexes']=[dict(r) for r in db.execute(text('SELECT apex_hostname,status,site_ai_package_id,site_ai_package_waiting,success_count,failure_count FROM apex_domains')).mappings()]
 report['entities']=[dict(r) for r in db.execute(text('SELECT kind,source_id,canonical_url,current_version,status,http_status,error,last_checked_at FROM site_pixiv.entity ORDER BY kind,source_id')).mappings()]
 report['searches']=[dict(r) for r in db.execute(text('SELECT family,word,observed_total,accessible_last_page,last_checked_at FROM site_pixiv.search ORDER BY family')).mappings()]
 db.rollback()
engine.dispose()
p=Path('local_experiments/site_ai/pixiv/rounds/sol6_1-xhigh-r03/retry-pending-readback.json')
p.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=lambda x:x.isoformat() if isinstance(x,datetime) else str(x))+'\n')
print(json.dumps({'report':str(p),'frontier_items':len(report['frontier']['items']),'url_states':[x for x in report['frontier']['items'] if x['last_processing_attempted_at'] is not None or x['last_processing_error_kind'] is not None], 'searches':report['searches'],'apexes':report['apexes'],'entities_by_kind':{k:sum(x['kind']==k for x in report['entities']) for k in sorted({x['kind'] for x in report['entities']})}},ensure_ascii=False,default=str))
