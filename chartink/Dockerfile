FROM python:3.11-slim

WORKDIR /app
COPY eod_analysis_web.py quanttrade_engine.py research_policy.py snapshot_store.py rules.json symbol_map.json ./
COPY output ./output

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 QUANTTRADE_DB_IMMUTABLE=1
ENTRYPOINT ["python", "eod_analysis_web.py"]
