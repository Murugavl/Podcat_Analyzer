# backend/ml/processor.py
import json
import re
import logging
import subprocess
import sys

# Logging is configured centrally in backend/main.py; a library module
# shouldn't call logging.basicConfig() itself as an import side effect
# (it silently wins the race against the app's own config and writes to
# whatever the current working directory happens to be).

def chunk_text(text, max_chars=512, overlap=50):
    """Summarization/Sentiment chunking logic with sliding window."""
    chunks = []
    start = 0
    if not text:
        return chunks
    while start < len(text):
        end = start + max_chars
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = end - overlap
    return chunks

def transcribe_audio(audio_path):
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "backend.ml.whisper_worker",
                audio_path,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(
                "faster-whisper worker failed with exit code "
                f"{result.returncode}: {result.stderr.strip()}"
            )

        payload = json.loads(result.stdout)
        transcript = payload.get("text")
        language = payload.get("language")
        if not isinstance(transcript, str) or not isinstance(language, str):
            raise RuntimeError("faster-whisper worker returned an invalid result.")
        return transcript, language
    except Exception:
        logging.exception("Error during transcription")
        raise

def translate_text(translator, text, max_length=512):
    """Translate text, splitting it to fit the model's positional limit.

    Marian / opus-mt models accept at most 512 input tokens; a longer
    sequence raises "index out of range in self". We tokenise once, walk
    the ids in model-sized windows, and translate each window separately.
    """
    try:
        if not text or not text.strip():
            return ""

        tokenizer = getattr(translator, "tokenizer", None)
        if tokenizer is None:
            result = translator(text, max_length=max_length, truncation=True)
            return result[0]["translation_text"]

        model_max = getattr(tokenizer, "model_max_length", 512) or 512
        if model_max <= 0 or model_max > 100000:  # guard sentinel values
            model_max = 512
        window = max(64, model_max - 16)  # headroom for special tokens

        # The decoder shares the 512-position limit, so the generation
        # length must be clamped too or generation raises the same
        # "index out of range in self".
        gen_max = min(max_length, window)

        ids = tokenizer.encode(text, add_special_tokens=False)
        pieces = []
        for start in range(0, len(ids), window):
            piece = tokenizer.decode(
                ids[start:start + window], skip_special_tokens=True
            )
            if piece.strip():
                pieces.append(piece)
        if not pieces:
            pieces = [text]

        outputs = []
        for piece in pieces:
            result = translator(piece, max_length=gen_max, truncation=True)
            outputs.append(result[0]["translation_text"])
        return " ".join(outputs).strip()
    except Exception:
        logging.exception("Error during translation")
        raise

def summarize_text(summarizer, text, max_chunk_chars=1000):
    try:
        # Simple splitting for summarization chunks (sentences preferred)
        sentences = re.split(r'(?<=[.!?]) +', text)
        chunks = []
        current_chunk = ""
        for sentence in sentences:
            if len(current_chunk) + len(sentence) <= max_chunk_chars:
                current_chunk += sentence + " "
            else:
                chunks.append(current_chunk.strip())
                current_chunk = sentence + " "
        if current_chunk:
            chunks.append(current_chunk.strip())

        summaries = []
        long_chunks = []
        long_chunk_indices = []
        for index, chunk in enumerate(chunks):
            if len(chunk.split()) < 30:
                summaries.append(chunk)
            else:
                summaries.append("")
                long_chunks.append(chunk)
                long_chunk_indices.append(index)

        if long_chunks:
            results = summarizer(
                long_chunks,
                max_length=150,
                min_length=40,
                do_sample=False,
                truncation=True,
                batch_size=8,
            )
            if len(results) != len(long_chunk_indices):
                raise RuntimeError("Summarizer returned an unexpected number of results.")
            for index, result in zip(long_chunk_indices, results):
                summaries[index] = result["summary_text"]
        return " ".join(summaries)
    except Exception:
        logging.exception("Error during summarization")
        raise

def analyze_sentiment(sentiment_analyzer, text):
    try:
        # No overlap here (unlike translation/summarization): overlap only
        # helps continuity for generative tasks, and classifying the same
        # text twice just wastes CPU time on a slow instance.
        chunks = chunk_text(text, max_chars=512, overlap=0)
        # One batched pipeline call instead of one call per chunk — far
        # fewer Python/tokenizer round trips, which matters a lot on a
        # CPU-constrained (e.g. Render free tier) instance.
        results = sentiment_analyzer(chunks, batch_size=16) if chunks else []
        labels = [r['label'] for r in results]
        scores = [r['score'] for r in results]

        # Simple aggregation: Most frequent label and average score for that label?
        # Or just average everything if they are same label.
        from collections import Counter
        most_common_label = Counter(labels).most_common(1)[0][0]
        
        avg_score = sum(s for l, s in zip(labels, scores) if l == most_common_label) / labels.count(most_common_label)
        
        return {
            'label': most_common_label,
            'score': avg_score
        }
    except Exception:
        logging.exception("Error during sentiment analysis")
        raise

def analyze_emotions(emotion_analyzer, text):
    try:
        # Same reasoning as analyze_sentiment: no overlap, one batched call
        # instead of a per-chunk loop — this was the main reason a full
        # episode's emotion pass could take 20+ minutes on a slow CPU.
        chunks = chunk_text(text, max_chars=512, overlap=0)
        rows = []
        if chunks:
            # Transformers defaults to batch_size=1, even for list inputs.
            all_scores = emotion_analyzer(chunks, batch_size=16)
            for i, scores in enumerate(all_scores):
                for s in scores:
                    rows.append({"Chunk": f"Chunk {i+1}", "Emotion": s['label'], "Score": s['score']})
        return rows
    except Exception:
        logging.exception("Error during emotion analysis")
        raise
