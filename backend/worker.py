# backend/worker.py
import asyncio
import os
import logging
from time import perf_counter
from concurrent.futures import ThreadPoolExecutor

from backend import session_store
from backend.ml import processor
from backend.ml.model_cache import (
    get_translator_to_en,
    get_summarizer,
    get_sentiment_analyzer,
    get_emotion_analyzer,
    get_translator_back,
)

logger = logging.getLogger(__name__)

class PodcastWorker:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.running = False

    async def start(self):
        self.running = True
        logger.info("Podcast background worker started.")
        while self.running:
            try:
                session_id, job_id, audio_path, filename = await self.queue.get()
                await self.process_job(session_id, job_id, audio_path, filename)
                self.queue.task_done()
            except Exception as e:
                logger.exception("Error in worker main loop")
                await asyncio.sleep(1)  # prevent tight loop on error

    async def enqueue(self, session_id, job_id, audio_path, filename):
        await self.queue.put((session_id, job_id, audio_path, filename))
        logger.info(f"Enqueued job {job_id} for file {filename}")

    async def process_job(self, session_id, job_id, audio_path, filename):
        job_started = perf_counter()
        logger.info(f"Started processing job {job_id}")
        try:
            session_store.update_job_status(session_id, job_id, "processing")

            # Run CPU-bound tasks in ThreadPoolExecutor
            loop = asyncio.get_running_loop()
            with ThreadPoolExecutor() as pool:
                async def run_stage(stage_name, operation, *args):
                    stage_started = perf_counter()
                    try:
                        return await loop.run_in_executor(pool, operation, *args)
                    finally:
                        logger.info(
                            "Job %s stage '%s' took %.2f seconds",
                            job_id,
                            stage_name,
                            perf_counter() - stage_started,
                        )

                # 1. Transcribe audio
                transcript, detected_lang = await run_stage(
                    "transcription",
                    processor.transcribe_audio,
                    audio_path,
                )

                if not transcript.strip():
                    raise ValueError("Transcript is empty.")

                # 2. Translate text if lang != "en"
                translated_transcript = transcript
                if detected_lang != "en":
                    translator_to_en = await run_stage(
                        "load translator",
                        get_translator_to_en,
                    )
                    translated_transcript = await run_stage(
                        "translation to English",
                        processor.translate_text,
                        translator_to_en,
                        transcript,
                    )

                # 3. Summarize text
                summarizer_model = await run_stage(
                    "load summarizer",
                    get_summarizer,
                )
                summary_en = await run_stage(
                    "summarization",
                    processor.summarize_text,
                    summarizer_model,
                    translated_transcript,
                )

                # 4. Translate summary back if lang != "en".
                # This is an optional convenience: an opus-mt-en-<lang> model
                # doesn't exist for every language, so a failure here must not
                # sink the whole job — fall back to the English summary.
                summary_original = summary_en
                if detected_lang != "en":
                    try:
                        translator_back = await run_stage(
                            "load back-translator",
                            get_translator_back,
                            detected_lang,
                        )
                        summary_original = await run_stage(
                            "translation to original language",
                            processor.translate_text,
                            translator_back,
                            summary_en,
                            1000,  # max length for back translation
                        )
                    except Exception:
                        logger.warning(
                            "Back-translation to '%s' unavailable for job %s; "
                            "keeping English summary.", detected_lang, job_id,
                            exc_info=True
                        )
                        summary_original = summary_en

                # 5. Analyze sentiment
                sentiment_analyzer = await run_stage(
                    "load sentiment model",
                    get_sentiment_analyzer,
                )
                sentiment_res = await run_stage(
                    "sentiment analysis",
                    processor.analyze_sentiment,
                    sentiment_analyzer,
                    translated_transcript,
                )

                # 6. Analyze emotions
                emotion_analyzer = await run_stage(
                    "load emotion model",
                    get_emotion_analyzer,
                )
                emotions_res = await run_stage(
                    "emotion analysis",
                    processor.analyze_emotions,
                    emotion_analyzer,
                    translated_transcript,
                )

            result_data = {
                "detected_language": detected_lang,
                "transcript": transcript,
                "translated_transcript": translated_transcript,
                "summary_en": summary_en,
                "summary_original": summary_original,
                "sentiment": sentiment_res,
                "emotions": [
                    {"chunk": r["Chunk"], "emotion": r["Emotion"], "score": r["Score"]}
                    for r in emotions_res
                ] if emotions_res else [],
            }

            session_store.update_job_status(session_id, job_id, "complete", result_data)
            logger.info(f"Completed job {job_id} successfully.")

        except Exception as e:
            logger.exception(f"Job {job_id} failed")
            session_store.update_job_status(session_id, job_id, "failed", error=str(e))
        finally:
            logger.info(
                "Job %s total processing time: %.2f seconds",
                job_id,
                perf_counter() - job_started,
            )
            # Clean up temporary audio file
            if os.path.exists(audio_path):
                try:
                    os.remove(audio_path)
                    logger.info(f"Cleaned up audio file for job {job_id}")
                except Exception as e:
                    logger.error(f"Failed to remove temporary file {audio_path}: {e}")

podcast_worker = PodcastWorker()
