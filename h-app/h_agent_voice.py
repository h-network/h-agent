# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Optional local speech. Only setup downloads files. Each reply uses a fresh process."""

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
MAX_CHARS = 600


def directory():
    root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return root.resolve() / "h-agent/telegram-voice" / ("bryce-v1-" + sys.implementation.cache_tag)


def install():
    """Publish a working bundle only after an offline synthesis check."""
    target = directory()
    if target.exists() or target.is_symlink():
        if ready(target):
            check(target)
            return
        raise ValueError(f"Check the private voice directory at {target}.")
    print("Installing local Bryce speech. This needs pip and about 425 MiB of disk space.", flush=True)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "voice"
        stage.mkdir(mode=0o700)
        try:
            subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--no-cache-dir",
                            "--disable-pip-version-check", "--only-binary=:all:", "--no-input",
                            "--target", str(stage / "lib"), "piper-tts==1.9.2", "imageio-ffmpeg==0.8.2"],
                           check=True, stdout=subprocess.DEVNULL, timeout=300)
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
            check(stage)
        except (HTTPException, OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError("Voice setup failed. Check pip, network and disk space.") from error
        stage.rename(target)


def spoken_text(text):
    text = " ".join(text.split())
    if len(text) <= MAX_CHARS:
        return text
    excerpt = text[:MAX_CHARS].rsplit(" ", 1)[0].rstrip(".,:;")
    return excerpt + ". The rest is in the text reply."


def ready(target):
    return (not target.is_symlink() and target.is_dir()
            and target.stat().st_uid == os.getuid() and target.stat().st_mode & 0o077 == 0
            and (target / "lib").is_dir() and all((target / name).is_file() for name in FILES))


def check(bundle):
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve())],
            input=b"Voice replies are ready.", env={"TELEGRAM_VOICE_DIR": str(bundle)},
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=40, check=True,
        )
    except subprocess.SubprocessError as exc:
        raise ValueError("Local voice synthesis check failed.") from exc
    if not result.stdout.startswith(b"OggS") or b"OpusHead" not in result.stdout[:128]:
        raise ValueError("The voice renderer did not produce Ogg Opus audio.")


def _synthesize():
    # Run only in the isolated child. The bot itself never imports the model runtime.
    bundle = Path(os.environ["TELEGRAM_VOICE_DIR"])
    if not bundle.is_absolute() or not ready(bundle):
        return 1
    os.chdir(bundle)
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    sys.path.insert(0, str(Path.cwd() / "lib"))
    import onnxruntime as ort
    from piper_tts.config import PiperConfig
    from piper_tts.voice import PiperVoice

    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    config = PiperConfig.from_dict(json.loads(Path(MODEL + ".json").read_text(encoding="utf-8")))
    session = ort.InferenceSession(MODEL, sess_options=options, providers=["CPUExecutionProvider"])
    voice = PiperVoice(config=config, session=session)
    ffmpeg = next(Path("lib/imageio_ffmpeg/binaries").glob("ffmpeg-*"))
    # Match the pitch-preserving 1.2x sample. Stream PCM to the encoder, with no files on disk.
    args = [str(ffmpeg), "-v", "error", "-threads", "1", "-f", "s16le", "-ar", str(config.sample_rate),
            "-ac", "1", "-i", "pipe:0", "-af", "atempo=1.2", "-c:a", "libopus", "-b:a", "24k",
            "-f", "ogg", "pipe:1"]
    with subprocess.Popen(args, stdin=subprocess.PIPE) as encoder:
        for chunk in voice.synthesize(spoken_text(sys.stdin.buffer.read().decode("utf-8"))):
            encoder.stdin.write(chunk.audio_int16_bytes)
        encoder.stdin.close()
    return encoder.returncode


if __name__ == "__main__":
    sys.exit(_synthesize())
