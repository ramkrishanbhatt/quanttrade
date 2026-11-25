"""Isolated UI test server. Uses synthetic data; never touches capture or orders."""
import json
from datetime import datetime,timezone
from http import HTTPStatus
from live_dashboard import DashboardHandler,ThreadingHTTPServer

class FixtureHandler(DashboardHandler):
    def do_GET(self):
        if self.path=='/api/history':
            self._json(HTTPStatus.OK,{'history':[]});return
        if self.path=='/api/report':
            now=datetime.now(timezone.utc).isoformat()
            def call(symbol,side,score):
                return dict(symbol=symbol,side=side,session_date='2026-10-14',rules_version='UI TEST FIXTURE',ltp=100,entry_ltp=99,entry_time=now,lifecycle_status='ACTIVE',quote_stale=False,rank_score=score,tier='DIAMOND',families=['Volume Blast','Breakout'],technical={'15m vwap':99,'15m avg true range':1},entry_range_low=99,entry_range_high=100,initial_stop=98,trailing_stop=99,target1=103,target2=106,gain_since_entry_pct=1)
            self._json(HTTPStatus.OK,dict(session_valid=True,captured_at_utc=now,rules_version='UI TEST FIXTURE',session_date='2026-10-14',long_lifecycle=[call('TESTLONG','long',90)],short_lifecycle=[call('TESTSHORT','short',85)],portfolio=[dict(symbol='TESTPORT',ltp=120,quantity=10,average_price=100,overall_pnl=200,trade_date='2026-10-13T04:00:00Z')],indices=[],market_regime='UI TEST ONLY'));return
        if self.path.startswith('/api/chart'):
            self._json(HTTPStatus.OK,{'points':[]});return
        if self.path.startswith(('/api/refresh','/api/eod')):
            self._json(HTTPStatus.OK,{'error':'Disabled in fixture'});return
        super().do_GET()

if __name__=='__main__':
    print('Isolated UI fixture http://127.0.0.1:8789',flush=True)
    ThreadingHTTPServer(('127.0.0.1',8789),FixtureHandler).serve_forever()
