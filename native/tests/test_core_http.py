"""Real existing-dashboard routes, served only against isolated fixture records."""
import json,tempfile,threading,unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen
from qtn.app import Runtime
from qtn.config import Config
from qtn import fixture
from qtn.server import make_handler
from qtn.timeutil import IST
from datetime import date as _date
# Fixture prices are seeded by the session date; a fixed session keeps these tests independent of the run date
# (with today's date some sessions generate no positions). Test-only; no runtime change.
FIXTURE_SESSION = _date(2026, 11, 18)
class CoreHttp(unittest.TestCase):
 def test_core_is_connected_in_existing_native_routes_without_broker_start(self):
  with tempfile.TemporaryDirectory() as td:
   cfg=Config({'HOME':td,'QTN_DATA_DIR':td,'QTN_DB':td+'/main.sqlite3','QTN_PROVIDER':'fixture','QTN_RULES_CHALLENGERS':'','QTN_CORE_PAPER_ENABLED':'1','UPSTOX_API_KEY':'','UPSTOX_API_SECRET':''})
   rt=Runtime(cfg);rt.build_desk([], 'fixture');httpd=ThreadingHTTPServer(('127.0.0.1',0),make_handler(rt));threading.Thread(target=httpd.serve_forever,daemon=True).start()
   try:
    base='http://127.0.0.1:'+str(httpd.server_address[1])
    v=json.load(urlopen(base+'/api/gems'));self.assertTrue(v['connected']);self.assertTrue(v['paper_only']);self.assertEqual(len(v['accounts']),9);self.assertFalse(v.get('demo',False));self.assertEqual(v['active'],[])
    r=json.load(urlopen(base+'/api/core/research'));self.assertIn('learning',r);self.assertFalse(r['today_entries'])
    body=urlopen(base+'/').read().decode();self.assertIn('data-source="gems"',body);self.assertIn('dashboard_v4.js',body)
    self.assertIsNone(rt.feed);self.assertFalse(rt.cfg.has_app_credentials)
   finally:httpd.shutdown();httpd.server_close();rt.stop.set();rt.core.close();rt.ledger.db.close()
 def test_baseline_fixture_positions_identical_with_core_observer_enabled_or_disabled(self):
  snapshots=[]
  for flag in ['0','1']:
   with tempfile.TemporaryDirectory() as td:
    cfg=Config({'HOME':td,'QTN_DATA_DIR':td,'QTN_DB':td+'/main.sqlite3','QTN_PROVIDER':'fixture','QTN_RULES_CHALLENGERS':'','QTN_CORE_PAPER_ENABLED':flag})
    rt=Runtime(cfg, session_date=FIXTURE_SESSION);rt.build_desk(fixture.fixture_members(),'fixture')
    try:
     end=datetime.combine(rt.session,datetime.min.time(),IST).replace(hour=10)
     fixture.run_fixture_day(rt.desk,rt.session,until=end,tick_s=15)
     snapshots.append([[{k:p.get(k) for k in ['id','symbol','side','entry_time','entry_price','quantity','initial_stop','trailing_stop','exit_time','exit_price','booked_pnl']} for p in r.positions.values()] for r in rt.desk.runners])
    finally:
     rt.stop.set()
     if rt.core:rt.core.close()
     rt.ledger.db.close()
  self.assertEqual(snapshots[0],snapshots[1]);self.assertTrue(any(snapshots[0]))
