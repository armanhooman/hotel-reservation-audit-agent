import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import gettempdir
from threading import Lock
from time import monotonic, sleep
from urllib.request import ProxyHandler, build_opener


LOCAL_URL = "http://127.0.0.1:11434"
_LOCAL_HTTP = build_opener(ProxyHandler({}))
_START_LOCK = Lock()


class OllamaSetupError(RuntimeError):
    """Local Ollama or the requested model could not start."""


def installed_models():
    """Return local model names, or None when Ollama cannot be reached."""
    try:
        with _LOCAL_HTTP.open(f"{LOCAL_URL}/api/tags", timeout=1) as response:
            return {model["name"] for model in json.load(response)["models"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def find_ollama():
    if executable := shutil.which("ollama"):
        return Path(executable)
    if not os.getenv("LOCALAPPDATA"):
        return None
    programs = Path(os.environ["LOCALAPPDATA"]) / "Programs"
    folders = [programs / "Ollama", *sorted(programs.glob("OllamaPortable-v*"), reverse=True)]
    return next(
        (folder / "ollama.exe" for folder in folders if (folder / "ollama.exe").is_file()),
        None,
    )


def ensure_local_model(model):
    """Start the installed runtime when necessary and verify the model is present."""
    with _START_LOCK:
        models = installed_models()
        if models is None:
            executable = find_ollama()
            if executable is None:
                raise OllamaSetupError("برنامهٔ Ollama پیدا نشد. ابتدا نصبش کن و دوباره سؤال بپرس.")
            env = {**os.environ, "OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_NO_CLOUD": "1"}
            log_path = Path(gettempdir()) / "hotel-agent-ollama.log"
            try:
                with log_path.open("ab") as log:
                    process = subprocess.Popen(
                        [str(executable), "serve"],
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
            except OSError as error:
                raise OllamaSetupError("اجرای Ollama ممکن نشد. برنامه را از مسیر نصب باز کن.") from error

            deadline = monotonic() + 15
            while models is None and monotonic() < deadline:
                if process.poll() is not None:
                    # A second app may have started Ollama on the same address.
                    models = installed_models()
                    break
                sleep(0.35)
                models = installed_models()
            if models is None:
                raise OllamaSetupError(
                    "Ollama پاسخ نداد. گزارش راه‌اندازی در فایل `hotel-agent-ollama.log` در پوشهٔ موقت ویندوز ثبت شده است."
                )

        if model not in models:
            raise OllamaSetupError(f"مدل `{model}` در Ollama پیدا نشد. دستور `ollama pull {model}` را اجرا کن.")
