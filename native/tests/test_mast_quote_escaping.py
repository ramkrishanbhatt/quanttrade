"""Local quote URLs must preserve NSE symbols and all 200-item chunks. No network."""
import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from qtn import mast_weekly as M

class QuoteEscaping(unittest.TestCase):
    def test_ampersand_does_not_drop_later_held_stocks(self):
        expected=['ICIL','M&M','PATANJALI','SAREGAMA']
        def fake(url,timeout):
            syms=parse_qs(urlsplit(url).query)['symbols'][0].split(',')
            return io.BytesIO(json.dumps({'quotes':{s:{'status':'OK'} for s in syms}}).encode())
        with patch.object(M,'urlopen',fake): out=M.fetch_quotes(expected)
        self.assertEqual(set(out),set(expected))

    def test_batches_bounded_complete_deduplicated_and_special_symbols_roundtrip(self):
        expected=['M&M','M&MFIN','J&KBANK']+['S%03d'%i for i in range(410)]
        seen=[]
        def fake(url,timeout):
            query=parse_qs(urlsplit(url).query)
            self.assertEqual(set(query),{'symbols'})
            syms=query['symbols'][0].split(',');self.assertLessEqual(len(syms),200)
            seen.extend(syms)
            return io.BytesIO(json.dumps({'quotes':{s:{'status':'OK'} for s in syms}}).encode())
        with patch.object(M,'urlopen',fake):out=M.fetch_quotes(expected+expected)
        self.assertEqual(set(out),set(expected));self.assertEqual(len(seen),len(set(expected)))

    def test_staged_chartink_fix_preserves_ampersand_and_following_symbols(self):
        import ast
        from pathlib import Path
        from types import SimpleNamespace
        from urllib.parse import urlencode
        source_path=next((parent/'chrome_capture_test/mast_weekly_chartink.py'
                          for parent in Path(__file__).resolve().parents
                          if (parent/'chrome_capture_test/mast_weekly_chartink.py').is_file()),None)
        self.assertIsNotNone(source_path,'Chartink adapter not found in this workspace')
        source=source_path.read_text()
        # Exercise the precisely staged change, without importing operational Chartink code.
        source=source.replace('"%s/api/quotes?symbols=%s" % (base, ",".join(syms[i:i + 200]))',
                              '"%s/api/quotes?%s" % (base, urlencode({"symbols": ",".join(syms[i:i + 200])}))')
        fn=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=='run_quotes')
        symbols=['ICIL','M&M','PATANJALI','SAREGAMA'];applied={}
        def fake(url,timeout):
            syms=parse_qs(urlsplit(url).query)['symbols'][0].split(',')
            return io.BytesIO(json.dumps({'quotes':{s:{'status':'OK'} for s in syms}}).encode())
        book=SimpleNamespace(signals=lambda state:[],positions=lambda states:[{'symbol':s} for s in symbols],
                             on_quote=lambda sym,q,*args:applied.update({sym:q}))
        ns={'urlopen':fake,'urlencode':urlencode,'json':json}
        exec(compile(ast.Module(body=[fn],type_ignores=[]),'staged_chartink','exec'),ns)
        # run_quotes imports the shared sizing module; a no-policy stub keeps this on the legacy quote loop it tests,
        # independent of any installed data/paper_sizing_policy.json or its effective date.
        import sys
        stub=SimpleNamespace(load_policy=lambda now:None)
        with patch.dict(sys.modules,{'paper_quantity':stub}):
            out=ns['run_quotes']({},book,None)
        self.assertEqual(out['_coverage']['ok'],len(symbols));self.assertTrue(all(applied.values()))
