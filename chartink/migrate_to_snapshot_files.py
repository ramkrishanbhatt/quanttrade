"""One-off migration: move raw snapshot payloads out of SQLite into gzip files, archive the old ledger,
and create a fresh evidence DB. Nothing is deleted; the old DB is renamed, never removed.

Run with the collector and dashboard STOPPED (the source is opened read-only, but a live writer can
make the final tail inconsistent). Phases (all idempotent / resumable):

  python migrate_to_snapshot_files.py extract   # payloads -> snapshots/<IST date>/<source>/*.json.gz + index in archive DB
  python migrate_to_snapshot_files.py archive   # copy ledger/derived tables into the archive DB
  python migrate_to_snapshot_files.py verify    # counts, sha256, sample byte-for-byte re-reads
  python migrate_to_snapshot_files.py fresh     # create quanttrade_evidence.new.sqlite3 (new schema, empty ledger)
  python migrate_to_snapshot_files.py swap      # rename old -> quanttrade_evidence.pre_v20.sqlite3, new -> live name

Excluded from the archive copy because they are bulky derived data that can be rebuilt from the snapshot
files (they stay in the renamed original DB): dashboard_row_history, lab_evaluations, lab_batches.
"""
import argparse,gzip,hashlib,json,os,random,sqlite3,sys,time
from pathlib import Path
import snapshot_store as ss

ROOT=Path(__file__).resolve().parent
LIVE=ROOT/'quanttrade_evidence.sqlite3'
ARCHIVE=Path(os.environ.get('QT_ARCHIVE_PATH') or ROOT/'archive'/'quanttrade_archive_2026-10-15.sqlite3')  # build on a local disk if the project mount cannot delete journals
FRESH=ROOT/'quanttrade_evidence.new.sqlite3'
OLD_RENAMED=ROOT/'quanttrade_evidence.pre_v20.sqlite3'
SKIP={'browser_snapshots','dashboard_row_history','lab_evaluations','lab_batches'}
BATCH=40

def src_db(path):
    """immutable=1: no locks, no -shm/-wal access, so a Mac-side process is never disturbed. Safe only while
    nothing writes the file; ``guard`` aborts if the file (or its WAL) changes during the run."""
    return sqlite3.connect('file:%s?mode=ro&immutable=1'%Path(path).resolve(),uri=True,timeout=60)

def stamp(path):
    p=Path(path);w=Path(str(p)+'-wal')
    return (p.stat().st_mtime_ns,p.stat().st_size,w.stat().st_size if w.exists() else 0)

def arch_db():
    ARCHIVE.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(ARCHIVE,timeout=60);db.execute('PRAGMA journal_mode=TRUNCATE')  # the Mac mount refuses file deletion, which breaks the default rollback journal
    db.executescript(ss.SCHEMA.replace('browser_snapshots','browser_snapshots'))
    db.execute('CREATE TABLE IF NOT EXISTS migrated(old_id INTEGER PRIMARY KEY,new_id INTEGER,payload_sha256 TEXT)')
    return db

def payload_digest(body,tables,links):
    return hashlib.sha256(json.dumps([body or '',json.loads(tables or '[]'),json.loads(links or '[]')],sort_keys=True,separators=(',',':')).encode()).hexdigest()

def extract(src=LIVE,limit=None,seconds=None):
    s=src_db(src);a=arch_db();done=0
    last=a.execute('SELECT COALESCE(MAX(old_id),0) FROM migrated').fetchone()[0]
    top=s.execute('SELECT MAX(id) FROM browser_snapshots').fetchone()[0] or 0
    t0=time.time();before=stamp(src)
    while last<top and (limit is None or done<limit) and (seconds is None or time.time()-t0<seconds):
        if stamp(src)!=before:raise SystemExit('source DB changed during extraction: a writer is active. Stop the collector and re-run (resumable).')
        ids=[r[0] for r in s.execute('SELECT id FROM browser_snapshots WHERE id>? ORDER BY id LIMIT ?',(last,BATCH))]
        if not ids:break
        for i in ids:
            r=s.execute('SELECT captured_at_utc,source,page_url,page_title,completed_bucket_text,body_text,tables_json,links_json,screenshot_path,capture_metadata_json FROM browser_snapshots WHERE id=?',(i,)).fetchone()
            (cap,source,url,title,bucket,body,tables,links,shot,meta)=r
            meta_files=ss.write_payload(cap,source,body or '',json.loads(tables or '[]'),json.loads(links or '[]'),ROOT/'snapshots')
            cur=a.execute('INSERT INTO browser_snapshots(captured_at_utc,source,page_url,page_title,completed_bucket_text,snapshot_path,snapshot_sha256,snapshot_bytes,screenshot_path,capture_metadata_json) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (cap,source,url,title,bucket,meta_files['snapshot_path'],meta_files['snapshot_sha256'],meta_files['snapshot_bytes'],shot,meta or '{}'))
            a.execute('INSERT INTO migrated VALUES(?,?,?)',(i,cur.lastrowid,payload_digest(body,tables,links)))
            last=i;done+=1
        a.commit()
        if done%400<BATCH:print('extracted',done,'last id',last,'of',top,'%.0fs'%(time.time()-t0),flush=True)
    a.commit();print('extract done: %d new rows; migrated up to id %d (source max id %d)'%(done,last,top))

def archive(src=LIVE):
    s=src_db(src);a=arch_db();a.close()
    a=sqlite3.connect(ARCHIVE,timeout=60);a.execute('PRAGMA journal_mode=TRUNCATE');a.execute("ATTACH DATABASE ? AS old",(str(Path(src).resolve()),))  # only SELECTed from
    for (name,) in s.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        if name in SKIP:continue
        if a.execute("SELECT 1 FROM main.sqlite_master WHERE name=?",(name,)).fetchone():
            print('exists, skipped',name);continue
        a.execute('CREATE TABLE main."%s" AS SELECT * FROM old."%s"'%(name,name));a.commit()
        print('archived',name,a.execute('SELECT COUNT(*) FROM main."%s"'%name).fetchone()[0])
    a.execute('CREATE TABLE IF NOT EXISTS archive_note(k TEXT,v TEXT)')
    a.execute("INSERT INTO archive_note VALUES('skipped_derived_tables',?)",(','.join(sorted(SKIP-{'browser_snapshots'})),))
    a.execute("INSERT INTO archive_note VALUES('note','Snapshot payloads are in snapshots/ (see browser_snapshots.snapshot_path). Old ledger = v19.x calls; do not mix with v20 results.')")
    a.commit()

def verify(src=LIVE,sample=300):
    s=src_db(src);a=arch_db();ok=True
    n_src=s.execute('SELECT COUNT(*) FROM browser_snapshots').fetchone()[0];n_arch=a.execute('SELECT COUNT(*) FROM migrated').fetchone()[0]
    print('source rows',n_src,'migrated rows',n_arch);ok&=n_src==n_arch
    ids=[r[0] for r in a.execute('SELECT old_id FROM migrated')];random.Random(1).shuffle(ids);bad=0
    for i in ids[:sample]:
        body,tables,links=s.execute('SELECT body_text,tables_json,links_json FROM browser_snapshots WHERE id=?',(i,)).fetchone()
        new_id,digest=a.execute('SELECT new_id,payload_sha256 FROM migrated WHERE old_id=?',(i,)).fetchone()
        path,sha,size=a.execute('SELECT snapshot_path,snapshot_sha256,snapshot_bytes FROM browser_snapshots WHERE id=?',(new_id,)).fetchone()
        full=ROOT/path;data=full.read_bytes()
        if hashlib.sha256(data).hexdigest()!=sha or len(data)!=size:bad+=1;continue
        p=json.loads(gzip.decompress(data))
        if payload_digest(p['body_text'],json.dumps(p['tables']),json.dumps(p['links']))!=digest or digest!=payload_digest(body,tables,links):bad+=1
    print('sample checked',min(sample,len(ids)),'mismatches',bad);ok&=bad==0
    # whole-corpus file presence (cheap)
    missing=sum(1 for (p,) in a.execute('SELECT snapshot_path FROM browser_snapshots') if not (ROOT/p).exists())
    print('missing files',missing);ok&=missing==0
    print('VERIFIED' if ok else 'NOT VERIFIED');return ok

def fresh():
    if FRESH.exists():raise SystemExit('already exists: %s'%FRESH)
    db=sqlite3.connect(FRESH);db.execute('PRAGMA journal_mode=TRUNCATE');ss.ensure_schema(db);db.commit();db.close()  # WAL is switched on later by the Mac-side collector;print('created',FRESH)

def swap():
    wal,shm,jr=(Path(str(LIVE)+x) for x in ('-wal','-shm','-journal'))
    if jr.exists() and jr.stat().st_size>0:raise SystemExit('hot rollback journal present; a writer died mid-transaction. Open the DB once from the Mac to recover it, then retry.')
    if wal.exists() and wal.stat().st_size>0:raise SystemExit('non-empty -wal: unflushed writes. Stop all collectors/dashboards, let them close cleanly (checkpoint), then retry.')
    if time.time()-LIVE.stat().st_mtime<120:raise SystemExit('live DB modified in the last 2 minutes; stop the collector first')
    if not FRESH.exists():raise SystemExit('run the fresh phase first')
    if OLD_RENAMED.exists():raise SystemExit('already swapped')
    # Sidecar files belong to the *name*, so they travel with the old DB; the fresh DB starts with none.
    os.rename(LIVE,OLD_RENAMED)
    for side,suffix in ((wal,'-wal'),(shm,'-shm'),(jr,'-journal')):
        if side.exists():os.rename(side,Path(str(OLD_RENAMED)+suffix))
    os.rename(FRESH,LIVE);print('live DB is now fresh; old DB kept as',OLD_RENAMED.name)

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('phase',choices=['extract','archive','verify','fresh','swap']);ap.add_argument('--limit',type=int);ap.add_argument('--seconds',type=int);a=ap.parse_args()
    {'extract':lambda:extract(limit=a.limit,seconds=a.seconds),'archive':archive,'verify':lambda:sys.exit(0 if verify() else 1),'fresh':fresh,'swap':swap}[a.phase]()
