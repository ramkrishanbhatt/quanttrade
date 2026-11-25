"""Explicit, read-only archive access for EOD / Pattern Learning / research (2026-10-27).

The archive is history: it is opened immutable, never written, never copied into the live DB, and its calls are never
returned as active. Rows are de-duplicated by stable identity (source table key: session, config hash, side, symbol);
the same identity with different content is a CONFLICT, shown, not resolved silently. Excluded tables are MISSING."""
import hashlib,json,sqlite3,tempfile,unittest
from pathlib import Path
import evidence_sources as es

CALLS='CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(session,hash,side,symbol))'
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

class Env:
    def __init__(self):
        self.tmp=tempfile.TemporaryDirectory();d=Path(self.tmp.name);self.d=d
        a=sqlite3.connect(d/'archive.sqlite3');a.execute(CALLS)
        a.execute('CREATE TABLE admission_funnel(observed TEXT,hash TEXT,side TEXT,symbol TEXT,classification TEXT,groups_json TEXT,blockers_json TEXT,detail_json TEXT)')
        a.execute("INSERT INTO architecture_calls VALUES('2026-10-24','h1','long','OLD',?)",(json.dumps(dict(symbol='OLD',return_frozen=False,entry_time='2026-10-24T04:00:00+00:00')),))
        a.execute("INSERT INTO architecture_calls VALUES('2026-10-27','h1','long','SAME',?)",(json.dumps(dict(symbol='SAME',return_frozen=True)),))
        a.execute("INSERT INTO architecture_calls VALUES('2026-10-27','h1','long','DIFF',?)",(json.dumps(dict(symbol='DIFF',gain=1.0)),))
        a.commit();a.close()
        self.manifest=d/'archive.manifest.json'
        self.manifest.write_text(json.dumps(dict(excluded_tables={'admission_funnel':dict(approx_rows_max_rowid=17245219,observed_min='2026-10-16T03:50:26+00:00',observed_max='2026-10-27T13:28:17+00:00')},
            tables={'architecture_calls':dict(source_rows=3,archive_rows=3,match=True)})))
        self.registry=d/'evidence_sources.json'
        self.registry.write_text(json.dumps(dict(version='t',sources=[
            dict(id='archive-test',role='archive',path='archive.sqlite3',sha256=sha(d/'archive.sqlite3'),manifest='archive.manifest.json'),
            dict(id='live',role='live',path='live.sqlite3')])))
    def live(self,rows=()):
        db=sqlite3.connect(self.d/'live.sqlite3');db.execute(CALLS)
        for r in rows:db.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',r)
        db.commit();db.close()
    def reg(self):return es.load_registry(self.registry)

KEY=('session','hash','side','symbol')

class Registry(unittest.TestCase):
    def setUp(self):self.e=Env()
    def tearDown(self):self.e.tmp.cleanup()
    def test_live_missing_is_waiting_and_not_created(self):
        r=es.read('architecture_calls',KEY,registry=self.e.reg())
        self.assertEqual(r['sources']['live']['status'],'WAITING FOR FIRST CAPTURE')
        self.assertFalse((self.e.d/'live.sqlite3').exists())
        self.assertEqual(len(r['rows']),3)
    def test_archive_rows_are_historical_never_active(self):
        r=es.read('architecture_calls',KEY,registry=self.e.reg())
        old=next(x for x in r['rows'] if x['symbol']=='OLD')
        self.assertTrue(old['_historical']);self.assertFalse(old['_active'])
        self.assertEqual(old['_provenance'][0]['source'],'archive-test')
        self.assertEqual(old['_provenance'][0]['sha256'],sha(self.e.d/'archive.sqlite3'))
        self.assertEqual(json.loads(old['payload'])['entry_time'],'2026-10-24T04:00:00+00:00')  # original timestamp untouched
    def test_dedupe_identical_and_flag_conflict(self):
        self.e.live([('2026-10-27','h1','long','SAME',json.dumps(dict(symbol='SAME',return_frozen=True))),
                     ('2026-10-27','h1','long','DIFF',json.dumps(dict(symbol='DIFF',gain=2.0))),
                     ('2026-10-28','h1','long','NEW',json.dumps(dict(symbol='NEW')))])
        r=es.read('architecture_calls',KEY,registry=self.e.reg())
        same=[x for x in r['rows'] if x['symbol']=='SAME']
        self.assertEqual(len(same),1);self.assertEqual([p['source'] for p in same[0]['_provenance']],['archive-test','live'])
        diff=[x for x in r['rows'] if x['symbol']=='DIFF']
        self.assertEqual(len(diff),2);self.assertTrue(all(x['_conflict'] for x in diff))
        self.assertEqual(r['conflicts'],1)
        new=next(x for x in r['rows'] if x['symbol']=='NEW');self.assertFalse(new['_historical'])
    def test_excluded_table_is_missing_with_range(self):
        r=es.read('admission_funnel',('observed','hash','side','symbol'),registry=self.e.reg())
        m=r['sources']['archive-test']
        self.assertEqual(m['status'],'MISSING (excluded from archive)')
        self.assertEqual(m['approx_rows_max_rowid'],17245219);self.assertEqual(m['observed_max'],'2026-10-27T13:28:17+00:00')
    def test_reads_never_modify_archive(self):
        before=sha(self.e.d/'archive.sqlite3')
        es.read('architecture_calls',KEY,registry=self.e.reg())
        self.assertEqual(sha(self.e.d/'archive.sqlite3'),before)
        self.assertFalse((self.e.d/'archive.sqlite3-wal').exists())
    def test_archive_connection_refuses_writes(self):
        db=es.connect(self.e.reg()['sources'][0])
        with self.assertRaises(sqlite3.OperationalError):db.execute("INSERT INTO architecture_calls VALUES('x','x','x','x','{}')")
    def test_checksum_mismatch_is_reported_not_hidden(self):
        reg=self.e.reg();reg['sources'][0]['sha256']='0'*64
        v=es.verify(reg['sources'][0],full_hash=True)
        self.assertEqual(v['sha256_status'],'MISMATCH')
    def test_archive_path_equal_to_live_is_refused(self):
        bad=json.loads(self.e.registry.read_text());bad['sources'][1]['path']='archive.sqlite3'
        self.e.registry.write_text(json.dumps(bad))
        with self.assertRaises(ValueError):es.load_registry(self.e.registry)
    def test_where_filter_applies_to_every_source(self):
        r=es.read('architecture_calls',KEY,where='session=?',params=('2026-10-24',),registry=self.e.reg())
        self.assertEqual([x['symbol'] for x in r['rows']],['OLD'])
    def test_identifiers_are_validated(self):
        with self.assertRaises(ValueError):es.read('architecture_calls; DROP TABLE x',KEY,registry=self.e.reg())

class DefaultRegistry(unittest.TestCase):
    def test_shipped_registry_points_at_real_archive_readonly(self):
        reg=es.load_registry()
        roles={s['id']:s['role'] for s in reg['sources']}
        self.assertEqual(roles.get('live'),'live')
        arch=[s for s in reg['sources'] if s['role']=='archive']
        self.assertEqual(len(arch),1);self.assertEqual(len(arch[0]['sha256']),64)

if __name__=='__main__':unittest.main()
