import argparse
import json

import ctranslate2
from faster_whisper import WhisperModel

from backend.config import settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("audio_path")
    args = parser.parse_args()

    device = settings.WHISPER_DEVICE
    if device == "cuda" and not ctranslate2.get_cuda_device_count():
        raise RuntimeError("WHISPER_DEVICE is 'cuda' but no CUDA device is available.")
    compute_type = "float16" if device == "cuda" else "int8"
    model = WhisperModel(
        settings.WHISPER_MODEL_SIZE,
        device=device,
        compute_type=compute_type,
    )
    segments, info = model.transcribe(args.audio_path, task="transcribe")
    transcript = "".join(segment.text for segment in segments).strip()
    print(json.dumps({"text": transcript, "language": info.language}))


if __name__ == "__main__":
    main()
