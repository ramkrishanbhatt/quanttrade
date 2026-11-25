"""Bounded storage for derived evaluation logs (2026-10-27 storage review).

architecture_evaluations + admission_funnel reached ~47 GB because every poll re-logged an unchanged decision for every
symbol and every config, including after the close (last row 18:58 IST). These tests pin the contract: identical polls
are counted not copied, a changed decision is always written, post-close polls write no derived rows, budgets and low
disk stop derived payloads but leave an incident that makes the session INCOMPLETE, and essential tables are untouched."""
import json,sqlite3,tempfile,unittest
from collections import namedtuple
from pathlib import Path
import evidence_budget as eb

DU=namedtuple('DU','total used free')
GB=1024**3
def plenty(path):return DU(500*GB,100*GB,400*GB)
def at(hhmm,day='2026-10-27'):  # IST wall time -> UTC ISO, as the engine stores `observed`
    h,m=map(int,hhmm.split(':'));t=h*60+m-330
    return '%sT%02d:%02d:00+00:00'%(day,t//60,t%60)

def policy(**over):
    p=eb.load_policy()
    for k,v in over.items():
        if k=='budget_mb':
            for t in p['tables'].values():t['derived_payload_budget_mb_per_session']=v
        else:p[k]=v
    return p

DECISION=dict(symbol='ABC',side='long',assessment=dict(classification='LONG WATCHLIST',reason='WATCH_ONLY',groups={'FLOW':'PASS'},
    alert_coverage=dict(complete=True,alert_captured_at='2026-10-27T05:00:00+00:00')),technical={'ltp':100.0,'vwap':99.5},ltp=100.0,tier='LONG WATCHLIST')

def poll(db,observed,decision=DECISION,digest='h1',symbol='ABC',table='architecture_evaluations',**kw):
    kw.setdefault('policy',policy());kw.setdefault('disk_usage',plenty)
    return eb.log_derived(db,table,(observed,digest,'long',symbol,json.dumps(decision)),observed,digest,'long',symbol,decision,**kw)

def fresh(path=':memory:'):
    db=sqlite3.connect(str(path),timeout=5)
    db.execute('CREATE TABLE IF NOT EXISTS architecture_evaluations(observed TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(observed,hash,side,symbol))')
    return db
def rows(db,table='architecture_evaluations'):return db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
def runs(db):return db.execute('SELECT fingerprint,first_observed,last_observed,repeat_count,payload_logged FROM evidence_log_runs ORDER BY first_observed').fetchall()

class Policy(unittest.TestCase):
    def test_policy_is_versioned_operational_and_separate_from_rules(self):
        p=eb.load_policy()
        self.assertTrue(p['policy_version'])
        self.assertIn('OPERATIONAL',p['kind'])
        self.assertEqual(set(p['tables']),{'architecture_evaluations','admission_funnel'})
        rules=json.loads(Path(__file__).with_name('rules.json').read_text())
        self.assertNotIn('storage',json.dumps(sorted(rules)))  # budgets never live in (or change the hash of) rules.json
    def test_identity_names_policy_and_module_hash(self):
        i=eb.code_identity()
        self.assertEqual(i['policy_version'],eb.load_policy()['policy_version'])
        self.assertEqual(len(i['module_sha256']),64)
    def test_unknown_table_refused(self):
        db=fresh()
        with self.assertRaises(ValueError):poll(db,at('10:00'),table='dashboard_row_history')

class RepeatedPolls(unittest.TestCase):
    def test_identical_polls_write_one_row_and_count_repeats(self):
        db=fresh()
        out=[poll(db,at('10:%02d'%m)) for m in range(10)]
        self.assertEqual(out,['WRITTEN']+['REPEAT']*9)
        self.assertEqual(rows(db),1)
        (fp,first,last,n,logged),=runs(db)
        self.assertEqual((first,last,n,logged),(at('10:00'),at('10:09'),10,1))
    def test_quote_only_changes_are_volatile_and_deduped(self):
        db=fresh()
        poll(db,at('10:00'))
        moved=json.loads(json.dumps(DECISION));moved['ltp']=101.0;moved['technical']['ltp']=101.0
        moved['assessment']['alert_coverage']['alert_captured_at']='2026-10-27T05:01:00+00:00'
        self.assertEqual(poll(db,at('10:01'),moved),'REPEAT')
    def test_changed_decision_always_written_with_original_timestamp(self):
        db=fresh()
        poll(db,at('10:00'))
        changed=json.loads(json.dumps(DECISION));changed['assessment']['classification']='LONG CALL'
        self.assertEqual(poll(db,at('10:05'),changed),'WRITTEN')
        self.assertEqual(poll(db,at('10:06')),'WRITTEN')  # A -> B -> A is three states, not a repeat of the first
        self.assertEqual([r[0] for r in db.execute('SELECT observed FROM architecture_evaluations ORDER BY observed')],[at('10:00'),at('10:05'),at('10:06')])
        self.assertEqual([r[3] for r in runs(db)],[1,1,1])
    def test_configs_and_symbols_are_independent_streams(self):
        db=fresh()
        self.assertEqual(poll(db,at('10:00'),digest='h1'),'WRITTEN')
        self.assertEqual(poll(db,at('10:00'),digest='h2'),'WRITTEN')
        self.assertEqual(poll(db,at('10:00'),symbol='XYZ'),'WRITTEN')

class SessionGating(unittest.TestCase):
    def test_post_close_and_pre_open_write_nothing_derived(self):
        db=fresh()
        self.assertEqual(poll(db,at('18:58')),'OFF_SESSION')
        self.assertEqual(poll(db,at('08:30')),'OFF_SESSION')
        self.assertEqual(rows(db),0)
        self.assertEqual(eb.usage(db,'2026-10-27')['architecture_evaluations']['off_session'],2)
    def test_grace_after_close(self):
        db=fresh()
        self.assertEqual(poll(db,at('15:34')),'WRITTEN')
        self.assertEqual(poll(db,at('15:36'),symbol='XYZ'),'OFF_SESSION')
    def test_midnight_rollover_starts_a_new_stream(self):
        db=fresh()
        poll(db,at('15:00','2026-10-27'))
        self.assertEqual(poll(db,at('09:30','2026-10-28')),'WRITTEN')  # same decision, new session -> logged again
        self.assertEqual(eb.session_of(at('15:00','2026-10-27')),'2026-10-27')
        self.assertEqual(eb.session_of('2026-10-27T20:00:00+00:00'),'2026-10-28')  # 01:30 IST belongs to the next IST date

class Restart(unittest.TestCase):
    def test_dedupe_state_survives_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'e.sqlite3'
            db=fresh(p);poll(db,at('10:00'));db.commit();db.close()
            db=fresh(p);self.assertEqual(poll(db,at('10:01')),'REPEAT');db.commit()
            self.assertEqual(rows(db),1);self.assertEqual(runs(db)[0][3],2)

class ConcurrentWriters(unittest.TestCase):
    def test_two_connections_share_one_stream(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'e.sqlite3'
            a,b=fresh(p),fresh(p)
            a.execute('PRAGMA journal_mode=WAL')
            self.assertEqual(poll(a,at('10:00')),'WRITTEN');a.commit()
            self.assertEqual(poll(b,at('10:01')),'REPEAT');b.commit()
            self.assertEqual(poll(a,at('10:02')),'REPEAT');a.commit()
            self.assertEqual(rows(a),1);self.assertEqual(runs(a)[0][3],3)

class Budgets(unittest.TestCase):
    def test_budget_reached_drops_payload_keeps_provenance_and_flags_incomplete(self):
        db=fresh()
        p=policy(budget_mb=len(json.dumps(DECISION))*1.5/1024/1024)
        self.assertEqual(poll(db,at('10:00'),policy=p),'WRITTEN')
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'COMPLETE')
        self.assertEqual(poll(db,at('10:01'),symbol='XYZ',policy=p),'BUDGET')
        self.assertEqual(rows(db),1)
        self.assertEqual(runs(db)[-1][4],0)  # the decision change is still recorded, without its payload
        s=eb.evidence_status(db,'2026-10-27')
        self.assertEqual(s['status'],'INCOMPLETE');self.assertIn('BUDGET_REACHED',[i['kind'] for i in s['incidents']])
        self.assertEqual(poll(db,at('10:02'),symbol='QRS',policy=p),'BUDGET')
        self.assertEqual(db.execute("SELECT occurrences FROM evidence_incidents WHERE kind='BUDGET_REACHED'").fetchone()[0],2)  # one incident, counted

class Disk(unittest.TestCase):
    def test_warning_level_still_writes_but_records_incident(self):
        db=fresh()
        self.assertEqual(poll(db,at('10:00'),disk_usage=lambda p:DU(500*GB,485*GB,15*GB)),'WRITTEN')
        self.assertIn('LOW_DISK_WARNING',[i['kind'] for i in eb.evidence_status(db,'2026-10-27')['incidents']])
    def test_critical_level_suspends_derived_payloads(self):
        db=fresh()
        self.assertEqual(poll(db,at('10:00'),disk_usage=lambda p:DU(500*GB,495*GB,5*GB)),'LOW_DISK')
        self.assertEqual(rows(db),0)
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'INCOMPLETE')
    def test_disk_unreadable_is_unknown_not_ok(self):
        db=fresh()
        def broken(p):raise OSError('statvfs failed')
        self.assertEqual(poll(db,at('10:00'),disk_usage=broken),'WRITTEN')
        self.assertIn('DISK_STATE_UNKNOWN',[i['kind'] for i in eb.evidence_status(db,'2026-10-27')['incidents']])

class FullDisk(unittest.TestCase):
    class Full:
        """Wraps a connection; the derived INSERT fails with SQLITE_FULL, everything else passes through."""
        def __init__(self,db,rolled_back=False):self.db,self.rolled_back=db,rolled_back
        def execute(self,sql,*a):
            if sql.startswith('INSERT OR IGNORE INTO architecture_evaluations'):
                if self.rolled_back:self.db.rollback()
                raise sqlite3.OperationalError('database or disk is full')
            return self.db.execute(sql,*a)
        @property
        def in_transaction(self):return self.db.in_transaction
    def tearDown(self):eb.clear_pending()
    def test_sqlite_full_inside_live_transaction_is_contained(self):
        db=fresh();db.execute("CREATE TABLE essential(x)");db.execute("INSERT INTO essential VALUES(1)")
        self.assertEqual(poll(self.Full(db),at('10:00')),'STORAGE_FULL')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM essential').fetchone()[0],1)  # earlier essential write kept
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'INCOMPLETE')
    def test_sqlite_full_that_killed_the_transaction_is_raised(self):
        db=fresh();db.execute("CREATE TABLE essential(x)");db.commit();db.execute("INSERT INTO essential VALUES(1)")
        with self.assertRaises(eb.EvidenceStorageError):poll(self.Full(db,rolled_back=True),at('10:00'))
        self.assertIn('TRANSACTION_ROLLED_BACK',[i['kind'] for i in eb.pending_incidents()])

class Status(unittest.TestCase):
    def test_fresh_db_is_waiting_for_first_capture(self):
        db=fresh()
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'WAITING FOR FIRST CAPTURE')
    def test_missing_file_is_waiting(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(eb.status_for_path(Path(d)/'none.sqlite3','2026-10-27')['status'],'WAITING FOR FIRST CAPTURE')

class Retention(unittest.TestCase):
    def test_retention_off_by_default_and_dry_run_deletes_nothing(self):
        self.assertIsNone(eb.load_policy()['retention']['derived_sessions_to_keep'])
        db=fresh();poll(db,at('10:00','2026-10-20'));poll(db,at('10:00','2026-10-27'))
        plan=eb.prune_derived(db,'architecture_evaluations',keep_sessions=1,today='2026-10-27')
        self.assertEqual((plan['dry_run'],plan['rows']),(True,1))
        self.assertEqual(rows(db),2)

class EssentialUntouched(unittest.TestCase):
    def test_only_two_derived_tables_are_governed(self):
        for t in ('dashboard_row_history','architecture_calls','architecture_events','alert_discoveries','browser_snapshots','architecture_configs'):
            self.assertNotIn(t,eb.load_policy()['tables'])

class Wiring(unittest.TestCase):
    """The three per-poll insert sites go through the logger (source check; behaviour is covered in test_v20)."""
    def test_insert_sites_use_logger(self):
        here=Path(__file__).parent
        for f in ('alert_first_strategy.py','architecture_strategy.py'):
            src=(here/f).read_text()
            self.assertNotIn("INSERT OR IGNORE INTO architecture_evaluations",src,f)
            self.assertNotIn("INSERT OR IGNORE INTO admission_funnel",src,f)
            self.assertIn('log_derived(',src,f)

if __name__=='__main__':unittest.main()

class StatusScope(unittest.TestCase):
    def test_pre_budget_evidence_is_unverified_not_complete(self):
        db=fresh();db.execute('CREATE TABLE browser_snapshots(id INTEGER)');db.execute('INSERT INTO browser_snapshots VALUES(1)')
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'UNVERIFIED')
    def test_next_morning_before_capture_is_waiting(self):
        db=fresh();poll(db,at('10:00','2026-10-27'))
        self.assertEqual(eb.evidence_status(db,'2026-10-28')['status'],'WAITING FOR FIRST CAPTURE')

class DailySummary(unittest.TestCase):
    def make(self):
        d=tempfile.mkdtemp();path=Path(d)/'t.sqlite3';db=sqlite3.connect(path)
        db.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT)')
        db.execute('CREATE TABLE admission_funnel(observed TEXT,hash TEXT,side TEXT,symbol TEXT,classification TEXT,groups_json TEXT,blockers_json TEXT,detail_json TEXT,PRIMARY KEY(observed,hash,side,symbol))')
        for o in (at('10:00'),at('15:00'),'2026-10-26T20:00:00+00:00','2026-10-27T20:00:00+00:00'):  # last two: 01:30 IST on 27th / 28th
            db.execute('INSERT INTO admission_funnel VALUES(?,?,?,?,?,?,?,?)',(o,'h','long','S','x','{}',json.dumps(['NOT_CONFIRMED']),'{}'))
        return d,path,db
    def test_blockers_limited_to_ist_session_and_status_reported(self):
        import generate_daily_summary as g
        d,path,db=self.make();ensure=eb.ensure_schema(db)
        db.execute("INSERT INTO evidence_incidents VALUES('2026-10-27','admission_funnel','BUDGET_REACHED','a','b',1,'x','v')")
        db.commit();db.close()
        s=g.main(['--db',str(path),'--session','2026-10-27','--out',str(Path(d)/'s.json')])
        self.assertEqual(s['active_blockers'],[['NOT_CONFIRMED',3]])
        self.assertEqual(s['evidence']['status'],'INCOMPLETE');self.assertIn('BUDGET_REACHED',s['evidence']['incidents'])
        self.assertIn('decision states',s['evidence']['blocker_basis'])
    def test_summary_uses_index_range_not_full_scan(self):
        import generate_daily_summary as g
        d,path,db=self.make();db.commit()
        plans=[]
        db.set_trace_callback(plans.append)
        g.build(db,'2026-10-27')
        q=[x for x in plans if 'admission_funnel' in x and 'SELECT' in x and 'sqlite_master' not in x]
        self.assertTrue(q and all('WHERE observed>=' in x for x in q),q)

class DashboardWaiting(unittest.TestCase):
    """A fresh install (no evidence DB yet) shows WAITING FOR FIRST CAPTURE instead of a 500 or an empty 'success'."""
    def get(self,root,path):
        import threading,urllib.request,live_dashboard as ld
        old=ld.ROOT;ld.ROOT=Path(root)
        srv=ld.ThreadingHTTPServer(('127.0.0.1',0),ld.DashboardHandler)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        try:
            with urllib.request.urlopen('http://127.0.0.1:%d%s'%(srv.server_address[1],path),timeout=5) as r:return json.loads(r.read())
        finally:srv.shutdown();srv.server_close();ld.ROOT=old
    def test_status_endpoint_waiting(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.get(d,'/api/evidence_status')['status'],'WAITING FOR FIRST CAPTURE')
            self.assertFalse((Path(d)/'quanttrade_evidence.sqlite3').exists())  # reading never creates the live DB
    def test_history_without_db_is_empty_and_waiting(self):
        with tempfile.TemporaryDirectory() as d:
            r=self.get(d,'/api/history')
            self.assertEqual((r['history'],r['evidence_status']),([],'WAITING FOR FIRST CAPTURE'))

class EngineIntegration(unittest.TestCase):
    """Behaviour through the real alert_first_strategy.run: identical later polls add no derived rows; post-close
    polls add none; essential tables (alert_discoveries) keep updating."""
    def setUp(self):
        from test_v20 import FunnelRun
        self.f=FunnelRun()
    def poll(self,db,observed,symbol='EXCO'):
        from alert_first_strategy import run
        from datetime import datetime
        from test_v20 import cfg
        r={'symbol':symbol,'ltp':100,'vwap':99.5,'15m vwap':99.4,'daily volume':200000}  # illiquid: blocked, never a call
        return run(db,{'BREAKOUT DETECTOR':{symbol:r}},observed,'16th Oct, 10:30am',cfg(),datetime.fromisoformat(observed))
    def test_repeat_polls_do_not_multiply_derived_rows(self):
        db=self.f.db('EXCO')
        for o in ('2026-10-16T05:00:00+00:00','2026-10-16T05:00:40+00:00','2026-10-16T05:01:20+00:00'):self.poll(db,o)
        self.assertEqual(rows(db,'admission_funnel'),1)
        # persistence_state really changes NEW -> RETAINED after the first poll: two decision states, two rows
        self.assertEqual(rows(db),2)
        self.assertEqual([r[0] for r in db.execute("SELECT repeat_count FROM evidence_log_runs WHERE tbl='architecture_evaluations' ORDER BY first_observed")],[1,2])
        self.assertEqual(db.execute("SELECT repeat_count FROM evidence_log_runs WHERE tbl='admission_funnel'").fetchone()[0],3)
        self.assertEqual(rows(db,'alert_discoveries'),1)
    def test_post_close_poll_writes_no_derived_rows(self):
        db=self.f.db('EXCO')
        self.poll(db,'2026-10-16T13:28:00+00:00')  # 18:58 IST, as on 27 Oct
        self.assertEqual(rows(db,'admission_funnel') if db.execute("SELECT 1 FROM sqlite_master WHERE name='admission_funnel'").fetchone() else 0,0)
