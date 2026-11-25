"""Card chart indicator parity: web/card_chart.js Supertrend/SMA/MAST colour equal qtn.mast_core on real weekly bars."""
import gzip,json,shutil,subprocess,unittest
from pathlib import Path
from qtn import mast_core as M
ROOT=Path(__file__).resolve().parents[1]

@unittest.skipUnless(shutil.which('node'),'node not installed')
class Parity(unittest.TestCase):
    def test_supertrend_sma_and_mast_colour_match_python(self):
        p=ROOT/'data/mast_weekly/weekly_bars_latest.json.gz'
        if p.exists():
            bars=json.load(gzip.open(p,'rt'))['bars']
            bars=next(v for k,v in sorted(bars.items()) if len(v)>150)[-200:]
        else:  # deterministic synthetic fallback
            import math
            bars=[{'high':100+10*math.sin(i/7)+2,'low':100+10*math.sin(i/7)-2,'close':100+10*math.sin(i/7)+math.cos(i)} for i in range(200)]
        h,l,c=[b['high'] for b in bars],[b['low'] for b in bars],[b['close'] for b in bars]
        st,dirn,_,_=M.pine_supertrend(h,l,c,3.0,10);ma=M.pine_sma(c,10)
        js="const C=require(%r);const d=JSON.parse(require('fs').readFileSync(0));const s=C.supertrend(d.h,d.l,d.c,3,10),m=C.sma(d.c,10);"\
           "console.log(JSON.stringify({st:s.line,dir:s.dir,ma:m,col:d.c.map((v,i)=>C.mastColour(v,m[i],s.line[i]))}))"%str(ROOT/'web/card_chart.js')
        out=json.loads(subprocess.run(['node','-e',js],input=json.dumps({'h':h,'l':l,'c':c}),capture_output=True,text=True,check=True).stdout)
        self.assertEqual(out['dir'],dirn)
        for a,b in zip(out['st'],st):
            self.assertTrue((a is None and b is None) or abs(a-b)<1e-6)
        for a,b in zip(out['ma'],ma):
            self.assertTrue((a is None and b is None) or abs(a-b)<1e-6)
        self.assertEqual(out['col'],[M.mast_colour(x,y,z) for x,y,z in zip(c,ma,st)])

if __name__=='__main__':unittest.main()
