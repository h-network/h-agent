# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Telegram speech in an isolated child. Bryce is local, Edge is opt-in and online."""

from http.client import HTTPException
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.request import urlopen


MODEL = "en_US-bryce-medium.onnx"
URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/bryce/medium/"
FILES = {
    MODEL: "dc9caa6c313199ffb5ac698b6e542fa6cba388aeaf2731e25262e33b9810aef1",
    MODEL + ".json": "7ceb1bc4af6d4e41b6d1edbb86c67e91e01eaa71f66db4cd0ae92ac704d415be",
}
MAX_CHARS = 3000
BRYCE_BUNDLE = "bryce-v1-" + sys.implementation.cache_tag
EDGE_BUNDLE = "edge-v1-" + sys.implementation.cache_tag
EDGE_VOICE = "en-GB-RyanNeural"


def directory(*, edge=False):
    root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return root.resolve() / "h-agent/telegram-voice" / (EDGE_BUNDLE if edge else BRYCE_BUNDLE)


def install(*, edge=False):
    """Keep the two engines independent. Test each before publishing its files."""
    target = directory(edge=edge)
    if edge:
        print("Edge uses Microsoft online speech. Setup sends a fixed test phrase.", flush=True)
    if target.exists() or target.is_symlink():
        if ready(target):
            check(target)
            return
        raise ValueError(f"Check the private voice directory at {target}.")
    if edge:
        print("Installing Microsoft Ryan speech. This needs pip and about 180 MiB of disk space.", flush=True)
    else:
        print("Installing local Bryce speech. This needs pip and about 425 MiB of disk space.", flush=True)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / target.name
        stage.mkdir(mode=0o700)
        package = "edge-tts==7.4.2" if edge else "piper-tts==1.9.2"
        try:
            subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--no-cache-dir",
                            "--disable-pip-version-check", "--only-binary=:all:", "--no-input",
                            "--target", str(stage / "lib"), package, "imageio-ffmpeg==0.8.2"],
                           check=True, stdout=subprocess.DEVNULL, timeout=300)
            if not edge:
                _download_bryce(stage)
        except (HTTPException, OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError("Voice setup failed. Check pip, network and disk space.") from error
        check(stage)
        stage.rename(target)


def _download_bryce(stage):
    for name, digest in FILES.items():
        checksum = hashlib.sha256()
        with urlopen(URL + name, timeout=60) as response, (stage / name).open("wb") as file:
            while block := response.read(1024 * 1024):
                if file.tell() + len(block) > 65_000_000:
                    raise ValueError("Unexpected voice model size.")
                checksum.update(block)
                file.write(block)
        if checksum.hexdigest() != digest:
            raise ValueError("Unexpected voice model checksum.")


def spoken_text(text):
    text = " ".join(text.split())
    if len(text) <= MAX_CHARS:
        return text
    # A space immediately after the limit still ends a complete word.
    boundary = text.rfind(" ", 0, MAX_CHARS + 1)
    excerpt = text[:boundary if boundary >= 0 else MAX_CHARS].rstrip(".,:;")
    return excerpt + ". The rest is in the text reply."


def ready(target):
    if (target.is_symlink() or not target.is_dir() or target.stat().st_uid != os.getuid()
            or target.stat().st_mode & 0o077 or not (target / "lib").is_dir()):
        return False
    if target.name == EDGE_BUNDLE:
        return (target / "lib/edge_tts/__init__.py").is_file()
    return target.name == BRYCE_BUNDLE and all((target / name).is_file() for name in FILES)


def check(bundle):
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve())],
            input=b"Voice replies are ready.", env={"TELEGRAM_VOICE_DIR": str(bundle)},
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=40, check=True,
        )
    except subprocess.SubprocessError as exc:
        if bundle.name == EDGE_BUNDLE:
            raise ValueError("Edge voice test failed. Check access to Microsoft speech and retry.") from exc
        raise ValueError("Local voice synthesis check failed.") from exc
    if not result.stdout.startswith(b"OggS") or b"OpusHead" not in result.stdout[:128]:
        raise ValueError("The voice renderer did not produce Ogg Opus audio.")


async def _edge_mp3(text):
    import edge_tts

    client = edge_tts.Communicate(text, EDGE_VOICE, connect_timeout=8, receive_timeout=15, max_retries=0)
    audio = bytearray()
    async for part in client.stream():
        if part["type"] == "audio":
            if len(audio) + len(part["data"]) > 4 * 1024 * 1024:
                raise ValueError("Edge voice output too large")
            audio.extend(part["data"])
    if not audio:
        raise ValueError("Edge returned no audio")
    return audio


def _edge_audio(text, timeout=30):
    import asyncio
    import signal

    # This helper is a disposable process. Socket timeouts alone can miss
    # stalled DNS or WebSocket setup. Leave time for FFmpeg inside the
    # Telegram client's 40-second per-note deadline.
    signal.alarm(timeout)
    try:
        return asyncio.run(_edge_mp3(text))
    finally:
        signal.alarm(0)


def _synthesize():
    # Run only in the isolated child. The bot itself never imports the model runtime.
    bundle = Path(os.environ["TELEGRAM_VOICE_DIR"])
    if not bundle.is_absolute() or not ready(bundle):
        return 1
    os.chdir(bundle)
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    sys.path.insert(0, str(Path.cwd() / "lib"))
    text = spoken_text(sys.stdin.buffer.read().decode("utf-8"))
    ffmpeg = next(Path("lib/imageio_ffmpeg/binaries").glob("ffmpeg-*"))
    args = [str(ffmpeg), "-v", "error", "-threads", "1"]
    output = ["-c:a", "libopus", "-b:a", "24k", "-f", "ogg", "pipe:1"]
    # h-ui passes only the selected bundle path. Never select Edge by availability.
    if bundle.name == EDGE_BUNDLE:
        audio = _edge_audio(text)
        return subprocess.run(args + ["-f", "mp3", "-i", "pipe:0"] + output, input=audio).returncode

    import onnxruntime as ort
    from piper_tts.config import PiperConfig
    from piper_tts.voice import PiperVoice

    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    config = PiperConfig.from_dict(json.loads(Path(MODEL + ".json").read_text(encoding="utf-8")))
    session = ort.InferenceSession(MODEL, sess_options=options, providers=["CPUExecutionProvider"])
    voice = PiperVoice(config=config, session=session)
    # Match the pitch-preserving 1.2x sample. Stream PCM to the encoder, with no files on disk.
    args += ["-f", "s16le", "-ar", str(config.sample_rate), "-ac", "1", "-i", "pipe:0", "-af", "atempo=1.2"]
    with subprocess.Popen(args + output, stdin=subprocess.PIPE) as encoder:
        for chunk in voice.synthesize(text):
            encoder.stdin.write(chunk.audio_int16_bytes)
        encoder.stdin.close()
    return encoder.returncode


if __name__ == "__main__":
    sys.exit(_synthesize())
