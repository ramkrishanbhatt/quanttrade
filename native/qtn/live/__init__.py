"""Live-execution core for a supervised broker pilot. ISOLATED: nothing in the paper app imports this package.

No module here talks to a real broker. `broker.SimBroker` is an offline simulator with failure injection; a real
adapter must implement `broker.Broker` and is added only after the broker's API access is verified
(docs/live_pilot/AXIS_LIMITED_CAPITAL_READINESS.md). Orders are refused unless a `policy.LivePolicy` with explicit
user-chosen limits and a matching `policy.LiveAuthorization` both exist.
"""
