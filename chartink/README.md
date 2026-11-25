# QuantTrade local Chrome capture and Playwright test

This is a local-only browser-readability test. It does not place orders, submit credentials, or send data to a cloud service.

## Start

1. In Terminal, run:

   ```bash
   python3 receiver.py
   ```

2. Open Chrome extensions at `chrome://extensions`.
3. Enable Developer mode.
4. Choose **Load unpacked** and select this `chrome_capture_test` folder.
5. Open the Chartink Alert History, Chartink Dashboard, or Axis Direct Portfolio tab.
6. Click the extension icon and choose **Capture current tab**.
7. Inspect stored captures:

   ```bash
   python3 inspect_captures.py JAYKAY
   ```

## Test protocol

Capture each of these separately:

1. Chartink Alert History - Day view, with JAYKAY search results and every pagination page captured.
2. Chartink Dashboard - each widget containing JAYKAY captured after scrolling it into view.
3. Axis Direct Portfolio - the full holdings list.

The resulting SQLite file is a raw audit trail. The next version of the Python engine can normalize those captures, but live production discovery should use Chartink webhooks rather than browser parsing.

## Playwright attachment test

Playwright is the read-only browser collector. It captures the three permitted
tabs, their visible text, conventional HTML tables, and a local screenshot. It
does **not** click Buy/Sell or submit any form.

1. Start a separate Chrome profile with local debugging enabled. Do not expose
   this port to a network:

   ```bash
   open -na "Google Chrome" --args \\
     --remote-debugging-address=127.0.0.1 \\
     --remote-debugging-port=9222 \\
     --user-data-dir=/Users/ramkrishanbhatt/QuantTradeChromeProfile
   ```

2. In that Chrome window, log in manually and open only:
   - `https://chartink.com/alert_triggers/all?page=1&per_page=50`
   - `https://chartink.com/dashboard/429885`
   - `https://invest.axisdirect.in/portfolio/stocks`

   Optional context tabs for the professional version:
   - `https://www.moneycontrol.com/stocksmarketsindia/`
   - `https://www.moneycontrol.com/markets/technicals/sector-trends/`
   - `https://www.moneycontrol.com/markets/corporate-filings/`

3. Install Playwright for the Python used to run this folder, if needed:

   ```bash
   python3 -m pip install playwright
   python3 -m playwright install chromium
   ```

4. Verify tab visibility, then capture:

   ```bash
   python3 quanttrade_playwright.py probe
   python3 quanttrade_playwright.py capture
   python3 quanttrade_playwright.py report
   ```

   If `probe` says `ECONNREFUSED 127.0.0.1:9222`, the separate debugging
   Chrome window was not started. Open that window using step 1; an ordinary
   already-running Chrome window is not enough.

Evidence remains under `evidence/` and `quanttrade_evidence.sqlite3`. A capture
is a snapshot only; it does not reconstruct an earlier alert timestamp. Use a
Chartink webhook as the canonical discovery-time trigger in the next MVP step.

## Deterministic local evaluation

After a fresh capture, create the research report:

```bash
python3 quanttrade_engine.py
```

The engine reads only the captured local database. Its thresholds are editable
in `rules.json`; broker-to-dashboard aliases are explicit in `symbol_map.json`.
It never uses an LLM to determine a technical pass/fail and does not place
orders. The first observed time becomes reliable only once it has accumulated
multiple scheduled captures; a future webhook will provide the canonical first
event time.

Moneycontrol is context only: sector regime and dated corporate filings. It
does not replace Chartink alert time or dashboard gates, and it cannot create a
Long or Short by itself.

## Local live dashboard

Keep the dedicated debugging Chrome session open, then start the local dashboard:

```bash
python3 live_dashboard.py
```

Open `http://127.0.0.1:8787` in Chrome. It captures the three approved tabs
and refreshes the local evidence every 60 seconds. It is a local read-only
research surface; it has no order-placement capability.
