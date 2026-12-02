web: PYTHONPATH=.:ai-domain-search-engine/src:zone-universe/src GLASSWING_RUNTIME_MODE=${GLASSWING_RUNTIME_MODE:-cloud} uvicorn web_api:app --host 0.0.0.0 --port $PORT
intel: PYTHONPATH=.:ai-domain-search-engine/src:zone-universe/src GLASSWING_RUNTIME_MODE=${GLASSWING_RUNTIME_MODE:-cloud} python -m intel.worker
pipeline: PYTHONPATH=.:ai-domain-search-engine/src:zone-universe/src GLASSWING_RUNTIME_MODE=${GLASSWING_RUNTIME_MODE:-cloud} python continuous_pipeline.py
zone: PYTHONPATH=.:ai-domain-search-engine/src:zone-universe/src GLASSWING_RUNTIME_MODE=${GLASSWING_RUNTIME_MODE:-cloud} python -m zone_universe.worker
ai: PYTHONPATH=.:ai-domain-search-engine/src:zone-universe/src GLASSWING_RUNTIME_MODE=${GLASSWING_RUNTIME_MODE:-cloud} python -m ai_search.worker
founders: PYTHONPATH=.:ai-domain-search-engine/src:zone-universe/src GLASSWING_RUNTIME_MODE=${GLASSWING_RUNTIME_MODE:-cloud} python founder_signals_worker.py
