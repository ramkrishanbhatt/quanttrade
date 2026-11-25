"""Public-source-only smoke check. No Runtime, broker client, auth, browser or trading DB imports."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qtn.native_context import ContextService, ContextStore  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--instruments', type=Path)
    args = p.parse_args()
    members = []
    if args.instruments:
        raw = json.loads(args.instruments.read_text())
        members = [{'symbol': r.get('trading_symbol', r.get('symbol')), 'name': r.get('name')}
                   for r in raw if r.get('segment') == 'NSE_EQ' and r.get('trading_symbol', r.get('symbol'))]
    service = ContextService(ContextStore(':memory:'), members)
    service.poll_public()
    result = {'as_of': datetime.now(timezone.utc).isoformat(), 'public_only': True,
              'broker_or_browser_contacted': False, 'sources': service.state,
              'limitations': ['No numeric fundamental verification', 'No Upstox entitlement/login test',
                              'RSS windows are not complete exchange/news coverage']}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2))
    for k, v in service.state.items():
        print(k, v['status'], 'items', v.get('visible_items'), 'latest', v.get('latest_publication'))


if __name__ == '__main__':
    main()
