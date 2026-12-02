# backend/ml/model_cache.py
import gc
from functools import lru_cache


def _create_pipeline(task, model_name, options):
    from transformers import pipeline

    return pipeline(task, model=model_name, **dict(options))


# Keep only one heavyweight Transformers pipeline resident at a time.
@lru_cache(maxsize=1)
def _load_pipeline(task, model_name, options=()):
    return _create_pipeline(task, model_name, options)


def clear_model_cache():
    _load_pipeline.cache_clear()
    gc.collect()


def get_translator_to_en():
    return _load_pipeline("translation", "Helsinki-NLP/opus-mt-mul-en")


def get_summarizer():
    return _load_pipeline("summarization", "sshleifer/distilbart-cnn-12-6")


def get_sentiment_analyzer():
    return _load_pipeline("sentiment-analysis", None)


def get_emotion_analyzer():
    return _load_pipeline(
        "text-classification",
        "j-hartmann/emotion-english-distilroberta-base",
        (("top_k", None),),
    )


def get_translator_back(lang_code):
    model_name = f"Helsinki-NLP/opus-mt-en-{lang_code}"
    return _load_pipeline("translation", model_name)
