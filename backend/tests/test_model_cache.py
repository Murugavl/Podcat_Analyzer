import asyncio
import sys
from unittest.mock import Mock

from backend.ml import model_cache


def test_transformers_import_is_deferred():
    assert "transformers" not in sys.modules


def test_model_cache_reuses_only_the_current_pipeline(monkeypatch):
    loaded = []

    def fake_pipeline(task, model_name, options):
        result = object()
        loaded.append((task, model_name, dict(options), result))
        return result

    monkeypatch.setattr(model_cache, "_create_pipeline", fake_pipeline)
    model_cache.clear_model_cache()

    summarizer = model_cache.get_summarizer()
    assert model_cache.get_summarizer() is summarizer
    assert len(loaded) == 1

    emotion_analyzer = model_cache.get_emotion_analyzer()
    assert emotion_analyzer is not summarizer
    assert len(loaded) == 2
    assert loaded[-1][:3] == (
        "text-classification",
        "j-hartmann/emotion-english-distilroberta-base",
        {"top_k": None},
    )
    assert model_cache._load_pipeline.cache_info().currsize == 1

    model_cache.clear_model_cache()
    assert model_cache._load_pipeline.cache_info().currsize == 0


def test_app_startup_does_not_load_models(monkeypatch):
    from backend import main

    model_cache.clear_model_cache()
    create_pipeline = Mock(side_effect=AssertionError("Model loaded during startup"))
    monkeypatch.setattr(model_cache, "_create_pipeline", create_pipeline)

    scheduled = []

    async def worker_start():
        return None

    def schedule_task(coroutine):
        scheduled.append(coroutine)
        coroutine.close()

    monkeypatch.setattr(main.podcast_worker, "start", worker_start)
    monkeypatch.setattr(main.asyncio, "create_task", schedule_task)

    asyncio.run(main.startup())

    assert len(scheduled) == 1
    create_pipeline.assert_not_called()
