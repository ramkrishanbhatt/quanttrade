"""Broker connection state for the console: DISCONNECTED -> CONNECTING -> CONNECTED -> EXPIRED.

Connected means a broker session exists. It never enables live trading: the mode, the settings and the user's
authorization file are separate, and today the only broker behind the icon is the offline simulator. The session
lifetime mirrors Axis's documented 15-minute auth token (refreshed while connected).
"""
from __future__ import annotations

from datetime import timedelta

from .ledger import utc

STATES = ("DISCONNECTED", "CONNECTING", "CONNECTED", "EXPIRED")


class Connection:
    def __init__(self, broker_factory, clock, kind="SIMULATOR", ttl_s=900):
        self.factory, self.clock, self.kind, self.ttl = broker_factory, clock, kind, timedelta(seconds=ttl_s)
        self.broker, self.state, self.expires, self.error = None, "DISCONNECTED", None, None
        self.connected_utc = None

    def connect(self):
        self.state, self.error = "CONNECTING", None
        try:
            b = self.factory()
            if not b.auth_ok():
                raise RuntimeError("broker refused the session")
        except Exception as e:                 # any failure leaves a clean, visible DISCONNECTED state
            self.broker, self.state, self.error = None, "DISCONNECTED", str(e)[:200]
            return self.status()
        self.broker, self.state, self.connected_utc = b, "CONNECTED", utc()
        self.expires = self.clock() + self.ttl
        return self.status()

    def refresh(self):
        if self._tick() == "CONNECTED":
            self.expires = self.clock() + self.ttl
        return self.status()

    def disconnect(self):
        self.broker, self.state, self.expires, self.connected_utc = None, "DISCONNECTED", None, None
        return self.status()

    def _tick(self):
        if self.state == "CONNECTED" and self.clock() >= self.expires:
            self.state = "EXPIRED"
            if hasattr(self.broker, "authenticated"):
                self.broker.authenticated = False
        return self.state

    def status(self):
        self._tick()
        return {"state": self.state, "broker": self.kind, "connected_utc": self.connected_utc,
                "expires_ist": self.expires.isoformat(timespec="seconds") if self.expires and self.state != "DISCONNECTED" else None,
                "error": self.error, "live_trading": False}
