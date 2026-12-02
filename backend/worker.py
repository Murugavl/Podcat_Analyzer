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
    clear_model_cache,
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

                async def run_model_stage(
                    load_stage_name,
                    stage_name,
                    model_loader,
                    operation,
                    *operation_args,
                    loader_args=(),
                ):
                    model = None
                    try:
                        model = await run_stage(
                            load_stage_name, model_loader, *loader_args
                        )
                        return await run_stage(
                            stage_name, operation, model, *operation_args
                        )
                    finally:
                        model = None
                        clear_model_cache()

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
                    translated_transcript = await run_model_stage(
                        "load translator",
                        "translation to English",
                        get_translator_to_en,
                        processor.translate_text,
                        transcript,
                    )

                # 3. Summarize text
                summary_en = await run_model_stage(
                    "load summarizer",
                    "summarization",
                    get_summarizer,
                    processor.summarize_text,
                    translated_transcript,
                )

                # 4. Translate summary back if lang != "en".
                # This is an optional convenience: an opus-mt-en-<lang> model
                # doesn't exist for every language, so a failure here must not
                # sink the whole job — fall back to the English summary.
                summary_original = summary_en
                if detected_lang != "en":
                    try:
                        summary_original = await run_model_stage(
                            "load back-translator",
                            "translation to original language",
                            get_translator_back,
                            processor.translate_text,
                            summary_en,
                            1000,  # max length for back translation
                            loader_args=(detected_lang,),
                        )
                    except Exception:
                        logger.warning(
                            "Back-translation to '%s' unavailable for job %s; "
                            "keeping English summary.", detected_lang, job_id,
                            exc_info=True
                        )
                        summary_original = summary_en

                # 5. Analyze sentiment
                sentiment_res = await run_model_stage(
                    "load sentiment model",
                    "sentiment analysis",
                    get_sentiment_analyzer,
                    processor.analyze_sentiment,
                    translated_transcript,
                )

                # 6. Analyze emotions
                emotions_res = await run_model_stage(
                    "load emotion model",
                    "emotion analysis",
                    get_emotion_analyzer,
                    processor.analyze_emotions,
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
