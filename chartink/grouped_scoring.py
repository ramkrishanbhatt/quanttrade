"""Explicit grouped AND/OR evaluation over captured values; score is not probability."""
from research_policy import number

def score(row,families,side,config):
    spec=config.get('grouped_scoring')
    if not spec:return None
    families=set(families);get=lambda k:number(row.get(k))
    buy,sell=get('5m buy qty'),get('5m sell qty')
    derived={'executed_ratio':buy/sell if buy is not None and buy>=0 and sell is not None and sell>0 else None}
    def condition(c):
        if 'all' in c:return all(condition(x) for x in c['all'])
        if 'any' in c:return any(condition(x) for x in c['any'])
        if 'family' in c:return c['family'] in families
        left=derived.get(c['field']) if c['field'] in derived else get(c['field'])
        right=get(c['other_field']) if 'other_field' in c else number(c.get('value'))
        if left is None or right is None:return False
        return {'>':lambda:left>right,'<':lambda:left<right,'>=':lambda:left>=right,'<=':lambda:left<=right,'==':lambda:left==right}[c['op']]()
    results=[dict(name=g['name'],required=g.get('required',False),weight=g['weight'],passed=condition(g['logic'])) for g in spec[side]]
    earned=sum(g['weight'] for g in results if g['passed']);total=sum(g['weight'] for g in results)
    won=sum(g['passed'] for g in results);required_failed=[g['name'] for g in results if g['required'] and not g['passed']]
    return dict(groups=results,groups_won=won,groups_total=len(results),score=round(100*earned/total,2),required_failed=required_failed,passed=not required_failed,score_is_probability=False)
