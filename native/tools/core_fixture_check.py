#!/usr/bin/env python3
"""Visual QA of the EXISTING dashboard/routes with an isolated simulated Core book. No Runtime.start/feed/login.
Closes its temporary HTTP server/browser, leaves screenshots only. Never changes operational records.
"""
import sys,json,tempfile,threading
from pathlib import Path
from datetime import datetime,timedelta
from http.server import ThreadingHTTPServer
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from qtn.app import Runtime
from qtn.config import Config
from qtn.server import make_handler
from qtn import fixture
from qtn.timeutil import IST

def main():
 from playwright.sync_api import sync_playwright
 out=ROOT/'docs/research/2026-11-17/core_paper_v1';out.mkdir(parents=True,exist_ok=True)
 with tempfile.TemporaryDirectory(prefix='core-ui-fixture-') as td:
  cfg=Config({'HOME':td,'QTN_DATA_DIR':td+'/data','QTN_DB':td+'/main.sqlite3','QTN_PROVIDER':'fixture','QTN_RULES_CHALLENGERS':'','UPSTOX_API_KEY':'','UPSTOX_API_SECRET':'','QTN_CORE_PAPER_ENABLED':'1'})
  rt=Runtime(cfg);rt.build_desk(fixture.fixture_members(),'fixture');d=rt.desk
  T=datetime.combine(d.session,datetime.min.time(),IST).replace(hour=10,minute=0)
  fixture.run_fixture_day(d,d.session,until=T,tick_s=15);d.clock=lambda:T+timedelta(seconds=3)
  cs=[]
  for sym,score,side in [('FXBULL',98,'long'),('FXMOMO',91,'long'),('FXBEAR',96,'short')]:
   key=d.by_symbol[sym]['instrument_key'];price=d.quotes[key]['ltp'];q=dict(d.quotes[key],symbol=sym,ltt=T,recv=T)
   cs.append({'symbol':sym,'instrument_key':key,'side':side,'score':score,'bucket':T.isoformat(),'families':['BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'],'credit_groups':['m1_momentum','m5_volume_breakout'],'source_rules':[{'id':'FIXTURE_SIMULATED','hash':'fixture'}],'assessment':{'groups':{x:'PASS' for x in ['STRUCTURE','PARTICIPATION','MOMENTUM','RANGE_LOCATION','TREND']}},'reference_price':price,'initial_stop':price*(.99 if side=='long' else 1.01),'target1':price*1.02,'target2':price*1.04,'entry_range_low':price*.999,'entry_range_high':price*1.001,'volume':100000,'quote':q,'daily':{'status':'BULL','session':'SIMULATED'},'entry_snapshot':{'basis':'SIMULATED UI FIXTURE'}})
  rt.core.book.boundary(cs,T)
  for c in cs:
   qq=dict(c['quote'],ltt=T+timedelta(seconds=1),recv=T+timedelta(seconds=1));rt.core.latest[c['symbol']]=qq;rt.core.process(('quote',qq),T+timedelta(seconds=1))
  original_view=rt.core.view;rt.core.view=lambda:original_view(T+timedelta(seconds=3))
  httpd=ThreadingHTTPServer(('127.0.0.1',0),make_handler(rt));threading.Thread(target=httpd.serve_forever,daemon=True).start();errors=[]
  try:
   with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True,args=['--disable-background-networking','--disable-sync','--no-first-run'])
    page=browser.new_page(viewport={'width':1680,'height':1080},device_scale_factor=1)
    page.on('pageerror',lambda e:errors.append(str(e)));page.route('https://**/*',lambda route:route.abort())
    page.goto('http://127.0.0.1:%s'%httpd.server_address[1]);page.wait_for_selector('[data-source="gems"]');page.wait_for_timeout(1200)
    page.locator('[data-source="gems"]').click();page.wait_for_selector('[data-gem]');page.locator('[data-gem]').first.click()
    coretab=page.locator('[data-summary-tab="core_diamond_v1"]')
    if coretab.count():coretab.click()
    page.wait_for_timeout(300);page.screenshot(path=str(out/'CORE_EXISTING_DASHBOARD_FIXTURE.png'),full_page=True)
    text=page.locator('body').inner_text();assert 'Core ledger not connected' not in text;assert 'PAPER EXPERIMENT' in text;assert 'Multi-day LONG' in text;assert page.locator('.opp-row[data-gem]').count()>0
    print(json.dumps({'fixture_only':True,'same_dashboard':True,'core_cards':page.locator('[data-gem]').count(),'console_errors':errors,'screenshot':str(out/'CORE_EXISTING_DASHBOARD_FIXTURE.png')}));assert not errors,errors
    browser.close()
  finally:httpd.shutdown();httpd.server_close();rt.stop.set();rt.core.close();rt.ledger.db.close()
if __name__=='__main__':main()
