import unittest
from position_size_calculator import calculate

class SizingTests(unittest.TestCase):
    def test_symmetric_directional_risk(self):
        a=calculate('long',100,98,1000,100000,10000)
        b=calculate('short',100,102,1000,100000,10000)
        self.assertEqual(a['quantity'],500);self.assertEqual(a['quantity'],b['quantity'])
    def test_cost_and_notional_caps(self):
        self.assertEqual(calculate('long',100,98,1000,100000,10000,cost_allowance_per_share=1)['quantity'],333)
        self.assertEqual(calculate('long',100,98,1000,12000,10000)['quantity'],120)
    def test_quantity_lot_caps(self):
        r=calculate('short',100,102,1000,100000,99,lot_step=10)
        self.assertEqual(r['quantity'],90)
    def test_missing_or_wrong_side_fails(self):
        for side,stop in [('long',101),('short',99)]:
            with self.assertRaises(ValueError):calculate(side,100,stop,1000,100000,10000)
        with self.assertRaises(ValueError):calculate('long',100,98,0,100000,10000)
    def test_nonfinite_rejected(self):
        for value in ['NaN','Infinity']:
            with self.assertRaises(ValueError):calculate('long',100,98,value,100000,10000)

if __name__=='__main__':unittest.main()
