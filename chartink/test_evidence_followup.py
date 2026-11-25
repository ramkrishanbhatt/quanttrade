"""2026-10-28 follow-up review of the storage layer (findings verified against the code before fixing):
1. low-disk checks ran only when a new decision state was written, so repeated and off-session polls were blind;
2. a pre-open (skipped) poll created a usage row and the session reported COMPLETE;
3. the 550 MB figure capped derived payloads only; evidence_log_runs grew without bound and DB/WAL sizes were not shown;
4. archive reads were unbounded and not used by EOD / Pattern Learning;
5. replay tools would silently read deduplicated (state-change-only) evaluations as if they were every poll."""
import json,os,sqlite3,tempfile,unittest
from collections import namedtuple
from pathlib import Path
import evidence_budget as eb
import evidence_sources as es
from test_evidence_budget import DECISION,at,fresh,poll,policy,rows,plenty

DU=namedtuple('DU','total used free');GB=1024**3
warn=lambda p:DU(500*GB,485*GB,15*GB)
critical=lambda p:DU(500*GB,495*GB,5*GB)
def kinds(db,session='2026-10-27'):return [i['kind'] for i in eb.evidence_status(db,session)['incidents']]

class DiskOnEveryPoll(unittest.TestCase):
    def test_repeat_poll_sees_low_disk(self):
        db=fresh()
        self.assertEqual(poll(db,at('10:00')),'WRITTEN')
        self.assertEqual(poll(db,at('10:01'),disk_usage=warn),'REPEAT')
        self.assertIn('LOW_DISK_WARNING',kinds(db))
    def test_repeat_poll_sees_critical_disk(self):
        db=fresh();poll(db,at('10:00'));poll(db,at('10:01'),disk_usage=critical)
        self.assertIn('LOW_DISK_CRITICAL',kinds(db))
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'INCOMPLETE')
    def test_off_session_poll_sees_low_disk(self):
        db=fresh()
        self.assertEqual(poll(db,at('18:58'),disk_usage=critical),'OFF_SESSION')
        self.assertIn('LOW_DISK_CRITICAL',kinds(db))
    def test_unreadable_disk_on_repeat_is_unknown(self):
        db=fresh();poll(db,at('10:00'))
        def broken(p):raise OSError('x')
        poll(db,at('10:01'),disk_usage=broken)
        self.assertIn('DISK_STATE_UNKNOWN',kinds(db))

class SkippedPollsNeverComplete(unittest.TestCase):
    def test_pre_open_only_is_waiting(self):
        db=fresh();poll(db,at('08:30'));poll(db,at('09:00'))
        s=eb.evidence_status(db,'2026-10-27')
        self.assertEqual(s['status'],'WAITING FOR FIRST CAPTURE')
        self.assertEqual(s['usage']['architecture_evaluations']['off_session'],2)
    def test_post_close_only_is_no_in_session_evidence(self):
        db=fresh();poll(db,at('16:00'))
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'NO IN-SESSION EVIDENCE')
    def test_in_session_poll_then_complete(self):
        db=fresh();poll(db,at('08:30'));poll(db,at('10:00'))
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'COMPLETE')

class MetadataBoundAndSizes(unittest.TestCase):
    def test_policy_names_the_budget_as_derived_payload(self):
        p=eb.load_policy()
        for t in p['tables'].values():
            self.assertIn('derived_payload_budget_mb_per_session',t)
            self.assertIn('metadata_budget_runs_per_session',t)
            self.assertNotIn('session_budget_mb',t)
    def test_runs_capped_with_incident(self):
        db=fresh();p=policy()
        p['tables']['architecture_evaluations']['metadata_budget_runs_per_session']=2
        out=[poll(db,at('10:00'),symbol=s,policy=p) for s in ('A','B','C','D')]
        self.assertEqual(out,['WRITTEN','WRITTEN','METADATA_BUDGET','METADATA_BUDGET'])
        self.assertEqual(db.execute('SELECT COUNT(*) FROM evidence_log_runs').fetchone()[0],2)
        self.assertEqual(rows(db),2)
        self.assertIn('METADATA_BUDGET_REACHED',kinds(db))
        self.assertEqual(eb.evidence_status(db,'2026-10-27')['status'],'INCOMPLETE')
        self.assertEqual(poll(db,at('10:01'),symbol='A',policy=p),'REPEAT')  # tracked streams keep counting in place
    def test_db_and_wal_sizes_reported_separately(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'e.sqlite3';db=fresh(path);db.execute('PRAGMA journal_mode=WAL');poll(db,at('10:00'));db.commit()
            f=eb.evidence_status(db,'2026-10-27')['files']
            self.assertEqual(f['db_bytes'],os.path.getsize(path))
            self.assertEqual(f['wal_bytes'],os.path.getsize(str(path)+'-wal'))
            self.assertIn('derived_payload_bytes',f)
            self.assertGreater(f['derived_payload_bytes'],0)
    def test_status_for_path_reports_sizes(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'e.sqlite3';db=fresh(path);poll(db,at('10:00'));db.commit();db.close()
            self.assertEqual(eb.status_for_path(path,'2026-10-27')['files']['db_bytes'],os.path.getsize(path))

class DecisionHistory(unittest.TestCase):
    def test_intervals_only_no_invented_poll_times(self):
        db=fresh()
        polls=[at('10:00'),at('10:01'),at('10:03'),at('10:07')]
        for o in polls:poll(db,o)
        changed=json.loads(json.dumps(DECISION));changed['tier']='LONG CALL'
        poll(db,at('10:09'),changed)
        h=eb.decision_history(db,'architecture_evaluations','2026-10-27')
        self.assertEqual([(x['first_observed'],x['last_observed'],x['repeat_count']) for x in h],[(at('10:00'),at('10:07'),4),(at('10:09'),at('10:09'),1)])
        stamps={v for x in h for v in (x['first_observed'],x['last_observed'])}
        self.assertTrue(stamps<=set(polls+[at('10:09')]))
        self.assertEqual(h[0]['poll_times'],'NOT RECORDED: only first and last observed are stored')
        self.assertEqual(json.loads(h[0]['payload'])['tier'],'LONG WATCHLIST')
    def test_unlogged_payload_is_disclosed(self):
        db=fresh();p=policy(budget_mb=0.000001)
        poll(db,at('10:00'),policy=p)
        h=eb.decision_history(db,'architecture_evaluations','2026-10-27')
        self.assertIsNone(h[0]['payload']);self.assertIn('NOT LOGGED',h[0]['payload_status'])
    def test_history_is_bounded(self):
        db=fresh()
        for s in 'ABCDE':poll(db,at('10:00'),symbol=s)
        h=eb.decision_history(db,'architecture_evaluations','2026-10-27',max_rows=3)
        self.assertEqual(len(h),3);self.assertTrue(h.truncated)

class BoundedArchiveRead(unittest.TestCase):
    def setUp(self):
        from test_evidence_sources import Env
        self.e=Env()
    def tearDown(self):self.e.tmp.cleanup()
    def test_max_rows_truncation_is_flagged(self):
        r=es.read('architecture_calls',('session','hash','side','symbol'),registry=self.e.reg(),max_rows=2)
        self.assertTrue(r['truncated']);self.assertEqual(len(r['rows']),2)
        self.assertIn('TRUNCATED',r['sources']['archive-test']['status'])
    def test_default_read_is_bounded(self):
        import inspect
        self.assertIsNotNone(inspect.signature(es.read).parameters['max_rows'].default)

class Integration(unittest.TestCase):
    """Pattern Learning and EOD read archive + live through the registry; conflicts are excluded and counted;
    archive rows are never written into the live DB."""
    def setUp(self):
        from test_evidence_sources import Env
        self.e=Env()
        base=dict(rules_version='v',config_hash='h1',side='long',entry_time='2026-10-27T04:00:00+00:00',entry_ltp=100,families=['BREAKOUT'],return_frozen=True)
        a=sqlite3.connect(self.e.d/'archive.sqlite3')
        a.execute('DELETE FROM architecture_calls')
        self.arch={'SAME':dict(base,symbol='SAME',session_date='2026-10-27',gain_since_entry_pct=1.0),
                   'DIFF':dict(base,symbol='DIFF',session_date='2026-10-27',gain_since_entry_pct=1.0),
                   'OLD':dict(base,symbol='OLD',session_date='2026-10-27',gain_since_entry_pct=-1.0)}
        for s,c in self.arch.items():a.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',('2026-10-27','h1','long',s,json.dumps(c)))
        a.commit();a.close()
        reg=json.loads(self.e.registry.read_text())
        reg['sources'][0]['sha256']=es.file_sha256(self.e.d/'archive.sqlite3')
        reg['sources'][1]['path']='quanttrade_evidence.sqlite3'
        self.e.registry.write_text(json.dumps(reg))
        live=sqlite3.connect(self.e.d/'quanttrade_evidence.sqlite3')
        live.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(session,hash,side,symbol))')
        live.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',('2026-10-27','h1','long','SAME',json.dumps(self.arch['SAME'])))
        live.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',('2026-10-27','h1','long','DIFF',json.dumps(dict(self.arch['DIFF'],gain_since_entry_pct=-5.0))))
        live.commit();live.close()
    def tearDown(self):self.e.tmp.cleanup()
    def test_pattern_learning_unions_sources_and_excludes_conflicts(self):
        from pattern_learning import learn
        r=learn(self.e.d)
        self.assertEqual(r['observations'],2)                     # SAME (deduped) + OLD; DIFF excluded
        self.assertEqual(r['sources']['conflicts_excluded'],1)
        self.assertEqual(r['sources']['conflicted_identities'],[['2026-10-27','h1','long','DIFF']])
        self.assertEqual(r['sources']['by_source'],{'archive-test':2,'live':1})
        db=sqlite3.connect(self.e.d/'quanttrade_evidence.sqlite3')
        stored=[json.loads(i)[3] for i, in db.execute('SELECT id FROM learned_call_outcomes')]
        self.assertNotIn('OLD',stored)                            # archive-only call never copied into live
        self.assertFalse(r['sources']['truncated'])
    def test_pattern_learning_without_registry_is_live_only(self):
        from pattern_learning import learn
        os.remove(self.e.registry)
        r=learn(self.e.d)
        self.assertEqual(r['sources']['mode'],'LIVE ONLY (no evidence_sources.json)')
    def test_eod_pattern_report_uses_registry(self):
        from eod_pattern_report import generate_eod_pattern_report
        rep=generate_eod_pattern_report(day='2026-10-27',write=False,config=json.load(open(Path(__file__).with_name('rules.json'))),registry=es.load_registry(self.e.registry))
        self.assertEqual(sorted(c['symbol'] for c in rep['calls_detail']),['OLD','SAME'])
        self.assertEqual(rep['evidence_sources']['conflicts_excluded'],1)
        old=next(c for c in rep['calls_detail'] if c['symbol']=='OLD')
        self.assertEqual(old['provenance'],['archive-test'])
        self.assertTrue(old['historical'])
    def test_daily_summary_uses_registry(self):
        import generate_daily_summary as g
        s=g.main(['--sources',str(self.e.registry),'--session','2026-10-27','--out',str(self.e.d/'s.json')])
        self.assertEqual(s['calls'],2)
        self.assertEqual(s['sources']['conflicts_excluded'],1)
        self.assertLess(os.path.getsize(self.e.d/'s.json'),2048)

class ReplayBlocked(unittest.TestCase):
    def dedup_db(self):
        db=fresh();poll(db,'2026-10-21T05:00:00+00:00');db.execute('CREATE TABLE dashboard_row_history(captured_at_utc,symbol,scanner_family,columns_json)')
        db.execute('CREATE TABLE captured_alert_baseline(symbol,family,triggered,first_captured,session)');return db
    def legacy_db(self):
        db=fresh();db.execute('CREATE TABLE dashboard_row_history(captured_at_utc,symbol,scanner_family,columns_json)')
        db.execute('CREATE TABLE captured_alert_baseline(symbol,family,triggered,first_captured,session)');return db
    def test_shadow_replay_refuses_deduplicated_session(self):
        import shadow_replay
        with self.assertRaises(eb.IncompatibleEvidenceError):shadow_replay.load(self.dedup_db(),'2026-10-21')
    def test_ab_replay_refuses_deduplicated_session(self):
        import ab_credit_time_replay as ab
        with self.assertRaises(eb.IncompatibleEvidenceError):ab.load(self.dedup_db(),'2026-10-21','h1')
    def test_legacy_poll_complete_data_still_loads(self):
        import shadow_replay,ab_credit_time_replay as ab
        shadow_replay.load(self.legacy_db(),'2026-10-21');ab.load(self.legacy_db(),'2026-10-21','h1')
    def test_shadow_replay_refuses_later_deduplicated_session(self):
        import shadow_replay  # shadow_replay reads from `session` onward, so a later deduplicated day also blocks
        with self.assertRaises(eb.IncompatibleEvidenceError):shadow_replay.load(self.dedup_db(),'2026-10-20')

if __name__=='__main__':unittest.main()

class SummarySizesAndGuards(unittest.TestCase):
    def test_summary_reports_payload_and_file_sizes_separately(self):
        import generate_daily_summary as g
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'e.sqlite3';db=fresh(path)
            db.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT)')
            poll(db,at('10:00'));db.commit();db.close()
            s=g.main(['--db',str(path),'--session','2026-10-27','--out',str(Path(d)/'s.json')])
            e=s['evidence']
            self.assertGreater(e['derived_payload_bytes'],0)
            self.assertEqual(e['db_bytes'],os.path.getsize(path))
            self.assertIn('wal_bytes',e)
    def test_review_scripts_guard_their_per_poll_reads(self):
        # source check (these are one-off scripts with module-level I/O); the guard itself is tested in ReplayBlocked
        here=Path(__file__).parent
        for f in ('review_oct15_evidence.py','review_oct16_eod.py','review_oct19_eod.py','shadow_replay.py','ab_credit_time_replay.py'):
            self.assertIn('assert_poll_complete(db,',(here/f).read_text(),f)

class ArchiveOnlyDay(unittest.TestCase):
    def test_archive_only_day_reports_blockers_unavailable_not_empty(self):
        import generate_daily_summary as g
        from test_evidence_sources import Env
        e=Env()
        try:
            s=g.main(['--sources',str(e.registry),'--session','2026-10-27','--out',str(e.d/'s.json')])
            self.assertIsNone(s['active_blockers'])
            self.assertTrue(s['evidence']['status'].startswith('ARCHIVED SESSION'))
        finally:e.tmp.cleanup()

class CriticalDiskAddsNothing(unittest.TestCase):
    """storage-2026-10-28.3: at critical disk (or after a contained SQLITE_FULL) a NEW decision state adds no
    payload row AND no evidence_log_runs row; only counters/incident rows are touched."""
    def test_critical_new_state_inserts_no_metadata(self):
        db=fresh();poll(db,at('10:00'))
        changed=json.loads(json.dumps(DECISION));changed['tier']='LONG CALL'
        self.assertEqual(poll(db,at('10:01'),changed,disk_usage=critical),'LOW_DISK')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM evidence_log_runs').fetchone()[0],1)
        self.assertEqual(rows(db),1)
        self.assertEqual(eb.usage(db,'2026-10-27')['architecture_evaluations']['run_rows'],1)
    def test_critical_first_poll_inserts_no_metadata(self):
        db=fresh();poll(db,at('10:00'),disk_usage=critical)
        self.assertEqual(db.execute('SELECT COUNT(*) FROM evidence_log_runs').fetchone()[0],0)
    def test_contained_sqlite_full_inserts_no_metadata(self):
        from test_evidence_budget import FullDisk
        db=fresh();poll(FullDisk.Full(db),at('10:00'))
        self.assertEqual(db.execute('SELECT COUNT(*) FROM evidence_log_runs').fetchone()[0],0)
    def test_payload_budget_still_records_bounded_metadata(self):
        db=fresh();p=policy(budget_mb=0.000001)
        self.assertEqual(poll(db,at('10:00'),policy=p),'BUDGET')
        self.assertEqual(db.execute('SELECT payload_logged FROM evidence_log_runs').fetchall(),[(0,)])
