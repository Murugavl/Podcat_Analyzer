import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.ml.processor import (
    analyze_emotions,
    analyze_sentiment,
    summarize_text,
    transcribe_audio,
)
from backend.ml import processor


def test_summarize_text_batches_long_chunks_and_keeps_short_chunks_in_order():
    summarizer = Mock(
        return_value=[
            {"summary_text": "First summary."},
            {"summary_text": "Second summary."},
        ]
    )
    long_chunk_one = "alpha " * 29 + "alpha."
    long_chunk_two = "beta " * 29 + "beta."
    text = f"Short intro. {long_chunk_one} {long_chunk_two}"

    summary = summarize_text(summarizer, text, max_chunk_chars=100)

    summarizer.assert_called_once_with(
        [long_chunk_one, long_chunk_two],
        max_length=150,
        min_length=40,
        do_sample=False,
        truncation=True,
        batch_size=8,
    )
    assert summary == "Short intro. First summary. Second summary."


def test_analyze_sentiment_uses_bounded_batches():
    analyzer = Mock(
        return_value=[
            {"label": "positive", "score": 0.9},
            {"label": "positive", "score": 0.7},
        ]
    )

    result = analyze_sentiment(analyzer, "a" * 513)

    analyzer.assert_called_once_with(["a" * 512, "a"], batch_size=16)
    assert result == {"label": "positive", "score": 0.8}


def test_analyze_emotions_batches_chunks_without_dropping_scores():
    analyzer = Mock(
        return_value=[
            [{"label": "joy", "score": 0.9}, {"label": "sadness", "score": 0.1}],
            [{"label": "sadness", "score": 0.8}, {"label": "joy", "score": 0.2}],
        ]
    )
    text = "a" * 513

    rows = analyze_emotions(analyzer, text)

    analyzer.assert_called_once_with(["a" * 512, "a"], batch_size=16)
    assert rows == [
        {"Chunk": "Chunk 1", "Emotion": "joy", "Score": 0.9},
        {"Chunk": "Chunk 1", "Emotion": "sadness", "Score": 0.1},
        {"Chunk": "Chunk 2", "Emotion": "sadness", "Score": 0.8},
        {"Chunk": "Chunk 2", "Emotion": "joy", "Score": 0.2},
    ]


def test_transcribe_audio_uses_isolated_faster_whisper_worker(monkeypatch):
    result = SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"text": "Hello world.", "language": "en"}),
        stderr="",
    )
    run = Mock(return_value=result)
    monkeypatch.setattr(processor.subprocess, "run", run)

    transcript, language = transcribe_audio("episode.mp3")

    assert (transcript, language) == ("Hello world.", "en")
    run.assert_called_once_with(
        [
            sys.executable,
            "-m",
            "backend.ml.whisper_worker",
            "episode.mp3",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_transcribe_audio_surfaces_worker_failures(monkeypatch):
    run = Mock(
        return_value=SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="model could not be loaded",
        )
    )
    monkeypatch.setattr(processor.subprocess, "run", run)

    with pytest.raises(RuntimeError, match="model could not be loaded"):
        transcribe_audio("episode.mp3")
