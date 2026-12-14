"""Headless Piper ONNX voice manager and local neural TTS server deployment generator (Stage 3).

Pure-Python module (zero PyQt6 imports). Keeps FBC GUI lightweight:
- Downloads Piper ONNX voice models (.onnx + .onnx.json) on demand with streaming progress,
  cancellation, and optional SHA-256 verification.
- Generates clean docker-compose.yml and setup guides for external neural TTS servers
  (Qwen3-TTS CUDA/MLX, F5-TTS Russian, Chatterbox Multilingual, XTTS v2, Kokoro-FastAPI).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core.ai.http import AiCancelledError
from core.fs_utils import atomic_replace, ensure_within_dir
from core.logger import get_logger
from core.updater import _build_ssl_context, safe_urlopen
from core.version import __version__ as _APP_VERSION

logger = get_logger("ai_tts_installer")

__all__ = [
    "GeneratedServerBundle",
    "InstalledPiperVoice",
    "PIPER_HF_BASE_URL",
    "PIPER_VOICE_CATALOG",
    "PiperVoiceSpec",
    "TTS_SERVER_PRESETS",
    "TtsInstallerError",
    "TtsServerPreset",
    "delete_piper_voice",
    "detect_local_deploy_tools",
    "download_piper_voice",
    "generate_tts_server_bundle",
    "get_piper_voice_spec",
    "get_piper_voices_dir",
    "get_tts_server_preset",
    "list_installed_piper_voices",
]

PIPER_HF_BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
_PIPER_ALLOWED_HOSTS = (
    "huggingface.co",
    "hf.co",
    "cdn-lfs.huggingface.co",
    "cdn-lfs-us-1.huggingface.co",
    "cdn-lfs.hf.co",
)
_SAFE_VOICE_ID_RE = re.compile(r"^[a-zA-Z0-9_\-.]{2,80}$")
_DOWNLOAD_CHUNK_BYTES = 64 * 1024
_MAX_PIPER_FILE_BYTES = 512 * 1024 * 1024


class TtsInstallerError(RuntimeError):
    """Raised when downloading a Piper voice or generating a TTS server bundle fails."""


@dataclass(frozen=True)
class PiperVoiceSpec:
    """Catalog entry for a downloadable Piper ONNX voice model."""

    voice_id: str
    name: str
    lang: str
    quality: str
    size_mb: int
    onnx_rel_path: str
    config_rel_path: str
    sha256: str = ""
    config_sha256: str = ""
    description_ru: str = ""
    description_en: str = ""

    @property
    def onnx_url(self) -> str:
        return f"{PIPER_HF_BASE_URL}/{self.onnx_rel_path.lstrip('/')}"

    @property
    def config_url(self) -> str:
        return f"{PIPER_HF_BASE_URL}/{self.config_rel_path.lstrip('/')}"


@dataclass(frozen=True)
class InstalledPiperVoice:
    """Locally installed Piper ONNX voice."""

    voice_id: str
    onnx_path: Path
    config_path: Path
    size_bytes: int


@dataclass(frozen=True)
class TtsServerPreset:
    """Deployment preset for an external local neural TTS server."""

    preset_id: str
    title: str
    engine: str
    platform_hint: str
    base_url: str
    default_model: str
    default_voice: str
    summary_ru: str
    summary_en: str
    start_command: str
    compose_yaml: str = ""
    instructions_md: str = ""

    def settings_patch(self) -> dict[str, str]:
        """Return FBC GUI settings keys matching this server preset."""
        return {
            "ai_tts_engine": self.engine,
            "ai_tts_base_url": self.base_url,
            "ai_tts_model": self.default_model,
            "ai_tts_voice": self.default_voice,
        }


@dataclass(frozen=True)
class GeneratedServerBundle:
    """Result of generating a local TTS server deployment directory."""

    preset: TtsServerPreset
    target_dir: Path
    created_files: tuple[Path, ...]
    settings_patch: dict[str, str]


PIPER_VOICE_CATALOG: tuple[PiperVoiceSpec, ...] = (
    PiperVoiceSpec(
        voice_id="ru_RU-dmitri-medium",
        name="Дмитрий (RU, мужской)",
        lang="ru",
        quality="medium",
        size_mb=63,
        onnx_rel_path="ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx",
        config_rel_path="ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx.json",
        description_ru="Спокойный мужской голос для художественной прозы и нон-фикшн (CPU).",
        description_en="Calm Russian male voice for fiction and non-fiction (CPU).",
    ),
    PiperVoiceSpec(
        voice_id="ru_RU-irina-medium",
        name="Ирина (RU, женский)",
        lang="ru",
        quality="medium",
        size_mb=63,
        onnx_rel_path="ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx",
        config_rel_path="ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx.json",
        description_ru="Чёткий женский голос на русском языке, быстрый синтез на CPU.",
        description_en="Clear Russian female voice with fast CPU synthesis.",
    ),
    PiperVoiceSpec(
        voice_id="ru_RU-denis-medium",
        name="Денис (RU, мужской)",
        lang="ru",
        quality="medium",
        size_mb=63,
        onnx_rel_path="ru/ru_RU/denis/medium/ru_RU-denis-medium.onnx",
        config_rel_path="ru/ru_RU/denis/medium/ru_RU-denis-medium.onnx.json",
        description_ru="Выразительный мужской дикторский голос на русском языке.",
        description_en="Expressive Russian male narrator voice.",
    ),
    PiperVoiceSpec(
        voice_id="ru_RU-ruslan-medium",
        name="Руслан (RU, мужской)",
        lang="ru",
        quality="medium",
        size_mb=63,
        onnx_rel_path="ru/ru_RU/ruslan/medium/ru_RU-ruslan-medium.onnx",
        config_rel_path="ru/ru_RU/ruslan/medium/ru_RU-ruslan-medium.onnx.json",
        description_ru="Низкий мужской голос на русском языке (среднее качество ONNX).",
        description_en="Deep Russian male voice (medium ONNX quality).",
    ),
    PiperVoiceSpec(
        voice_id="en_US-lessac-medium",
        name="Lessac (EN-US, female)",
        lang="en",
        quality="medium",
        size_mb=63,
        onnx_rel_path="en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        config_rel_path="en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
        description_ru="Популярный американский английский женский голос для книг на английском.",
        description_en="Popular US English female voice for English audiobooks.",
    ),
    PiperVoiceSpec(
        voice_id="en_GB-alba-medium",
        name="Alba (EN-GB, female)",
        lang="en",
        quality="medium",
        size_mb=63,
        onnx_rel_path="en/en_GB/alba/medium/en_GB-alba-medium.onnx",
        config_rel_path="en/en_GB/alba/medium/en_GB-alba-medium.onnx.json",
        description_ru="Британский английский голос (Шотландия) для художественной литературы.",
        description_en="British English voice well-suited for fiction narration.",
    ),
)

TTS_SERVER_PRESETS: tuple[TtsServerPreset, ...] = (
    TtsServerPreset(
        preset_id="qwen3_cuda_docker",
        title="Qwen3-TTS (Docker + NVIDIA CUDA)",
        engine="qwen3_tts",
        platform_hint="Linux / Windows WSL2 (NVIDIA GPU 8+ GB VRAM)",
        base_url="http://localhost:8880",
        default_model="Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
        default_voice="Ryan",
        summary_ru="Лучший универсальный локальный движок для русского языка с управлением стилем (instruct) и клонированием.",
        summary_en="Top local Russian neural TTS with style instructions and zero-shot voice cloning.",
        start_command="docker compose up -d",
        compose_yaml=(
            "services:\n"
            "  qwen3-tts:\n"
            "    image: ghcr.io/groxaxo/qwen3-tts-openai-fastapi:latest\n"
            "    container_name: fbc-qwen3-tts\n"
            "    ports:\n"
            "      - \"8880:8880\"\n"
            "    environment:\n"
            "      - TTS_MODEL=Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice\n"
            "      - TTS_LANGUAGE=Russian\n"
            "    volumes:\n"
            "      - ./hf_cache:/root/.cache/huggingface\n"
            "    deploy:\n"
            "      resources:\n"
            "        reservations:\n"
            "          devices:\n"
            "            - driver: nvidia\n"
            "              count: 1\n"
            "              capabilities: [gpu]\n"
            "    restart: unless-stopped\n"
        ),
        instructions_md=(
            "# Qwen3-TTS (Docker + NVIDIA CUDA)\n\n"
            "1. Install Docker Desktop / Docker Engine with NVIDIA Container Toolkit.\n"
            "2. Choose the model variant in `docker-compose.yml` (`TTS_MODEL`) and matching FBC GUI **TTS model** field:\n"
            "   - Built-in voices + `instruct` style: `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (default)\n"
            "   - Zero-shot voice cloning (**Clones...**): `Qwen/Qwen3-TTS-12Hz-1.7B-Base` (or `...0.6B-Base`)\n"
            "   - Russian stress-tuned voice cloning (`U+0301` + `RUAccent`): `siriusfreak/qwen3-tts-12hz-1.7b-ru-stress-cf`\n"
            "   - Voice design from text description (`instruct`): `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign`\n"
            "3. Open a terminal in this folder and run:\n\n"
            "```bash\n"
            "docker compose up -d\n"
            "```\n\n"
            "4. Wait for the first model download (~3.5 GB) to finish (`docker compose logs -f`).\n"
            "   Built-in CustomVoice speakers are bundled inside the model: `Ryan`, `Vivian`, `Serena`, `Aiden`, `Ono_Anna`, `Sohee`, `Uncle_Fu`, `Dylan`, `Eric`.\n"
            "5. In FBC GUI Settings -> AI -> TTS, click **Voices...** and **Test** (URL: `http://localhost:8880`).\n"
        ),
    ),
    TtsServerPreset(
        preset_id="qwen3_mlx_macos",
        title="Qwen3-TTS MLX (macOS Apple Silicon)",
        engine="qwen3_tts",
        platform_hint="macOS M1/M2/M3/M4 (16+ GB Unified Memory)",
        base_url="http://localhost:8880",
        default_model="mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit",
        default_voice="Ryan",
        summary_ru="Нативный запуск Qwen3-TTS на Apple Silicon через MLX без Docker и CUDA.",
        summary_en="Native Apple Silicon MLX server for Qwen3-TTS without Docker or CUDA.",
        start_command="uvx --from 'mlx-audio[server,tts]' mlx_audio.server --port 8880",
        compose_yaml="",
        instructions_md=(
            "# Qwen3-TTS MLX (macOS Apple Silicon)\n\n"
            "1. Install `uv` (`brew install uv`) or use Python 3.11+.\n"
            "2. Start the OpenAI-compatible MLX audio server (loads requested models lazily, no restart needed when switching models):\n\n"
            "```bash\n"
            "uvx --from 'mlx-audio[server,tts]' mlx_audio.server --port 8880\n"
            "```\n\n"
            "3. Choose which model ID to enter in FBC GUI **TTS model** depending on your task:\n"
            "   - **Built-in speakers + `instruct` style** (9 speakers: `Ryan`, `Vivian`, `Serena`, `Aiden`, `Ono_Anna`, `Sohee`, `Uncle_Fu`, `Dylan`, `Eric`):\n"
            "     `mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit`\n"
            "   - **Zero-shot voice cloning** (record 6-12s clip + exact `ref_text` in **Clones...**):\n"
            "     `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit` (or `...-Base-bf16` / `...-0.6B-Base-4bit`)\n"
            "   - **Russian stress-tuned voice cloning** (`U+0301` + `RUAccent`, ~96% stress accuracy):\n"
            "     `3Xj90Ibl4U/qwen3-tts-12hz-1.7b-ru-stress-cf-mlx4`\n"
            "   - **Voice design from text description (`instruct`)**:\n"
            "     `mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-bf16`\n\n"
            "4. (Optional) Pre-download models into the Hugging Face cache so the first request starts immediately:\n\n"
            "```bash\n"
            "uvx --from huggingface_hub hf download mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit\n"
            "uvx --from huggingface_hub hf download mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit\n"
            "```\n\n"
            "5. In FBC GUI Settings -> AI -> TTS, click **Voices...** and **Test** (URL: `http://localhost:8880`).\n"
        ),
    ),
    TtsServerPreset(
        preset_id="f5_tts_russian",
        title="F5-TTS Russian (Python / uv venv)",
        engine="f5_tts",
        platform_hint="macOS / Linux / Windows (GPU recommended)",
        base_url="http://localhost:7860",
        default_model="Misha24-10/F5-TTS_RUSSIAN",
        default_voice="default",
        summary_ru="Специализированная русская модель клонирования голоса. ВАЖНО: встроенных голосов нет — обязательна запись эталонного голоса (8–12 сек) и выбор профиля в «Клоны...».",
        summary_en="Specialized Russian zero-shot voice cloning model. IMPORTANT: has no built-in voices — a reference voice clip (8–12s) and profile selection in Clones... are mandatory.",
        start_command="uv venv && uv pip install f5-tts fastapi uvicorn soundfile huggingface_hub ruaccent",
        compose_yaml="",
        instructions_md=(
            "# F5-TTS Russian (Isolated Python Environment)\n\n"
            "## Step 1. Create an isolated Python environment\n\n"
            "```bash\n"
            "uv venv .venv\n"
            "uv pip install --python .venv/bin/python f5-tts fastapi uvicorn soundfile huggingface_hub ruaccent\n"
            "```\n\n"
            "*(Note: `ruaccent` is optional — recommended for accurate Russian stress marks; if omitted, `server.py` still runs normally without it.)*\n\n"
            "## Step 2. Download the Russian checkpoint and vocab from Hugging Face\n\n"
            "Repository: https://huggingface.co/Misha24-10/F5-TTS_RUSSIAN\n\n"
            "You need **two files** placed into a `models/` folder:\n"
            "1. Vocabulary (shared by all Russian F5-TTS checkpoints): `F5TTS_v1_Base/vocab.txt`\n"
            "2. Weights (recommended): `F5TTS_v1_Base_v2/model_last_inference.safetensors`\n"
            "   (or `F5TTS_v1_Base_v2/model_last.pt`)\n\n"
            "Download via `huggingface-cli` / `hf` CLI:\n\n"
            "```bash\n"
            "mkdir -p models\n"
            ".venv/bin/hf download Misha24-10/F5-TTS_RUSSIAN F5TTS_v1_Base/vocab.txt --local-dir models\n"
            ".venv/bin/hf download Misha24-10/F5-TTS_RUSSIAN F5TTS_v1_Base_v2/model_last_inference.safetensors --local-dir models\n"
            "```\n\n"
            "Or download directly with `curl` (or in your browser from the Files tab on Hugging Face):\n\n"
            "```bash\n"
            "mkdir -p models\n"
            "curl -L -o models/vocab.txt https://huggingface.co/Misha24-10/F5-TTS_RUSSIAN/resolve/main/F5TTS_v1_Base/vocab.txt\n"
            "curl -L -o models/model_last_inference.safetensors https://huggingface.co/Misha24-10/F5-TTS_RUSSIAN/resolve/main/F5TTS_v1_Base_v2/model_last_inference.safetensors\n"
            "```\n\n"
            "## Step 3. Create `server.py` and run it on port 7860\n\n"
            "Save the following file as `server.py` in this folder (next to `models/`):\n\n"
            "```python\n"
            "import base64, io, os, re, tempfile\n"
            "from pathlib import Path\n"
            "import soundfile as sf\n"
            "from fastapi import FastAPI, HTTPException\n"
            "from fastapi.responses import Response\n"
            "from pydantic import BaseModel\n"
            "from f5_tts.api import F5TTS\n\n"
            "def _find(pattern: str) -> str:\n"
            "    found = sorted(Path(\"models\").rglob(pattern))\n"
            "    if not found:\n"
            "        raise FileNotFoundError(f\"{pattern} not found inside models/\")\n"
            "    return str(found[0])\n\n"
            "app = FastAPI()\n"
            "tts = F5TTS(\n"
            "    model=\"F5TTS_v1_Base\",\n"
            "    ckpt_file=_find(\"*.safetensors\"),\n"
            "    vocab_file=_find(\"vocab.txt\"),\n"
            ")\n\n"
            "# Optional RUAccent: if not installed in .venv, the server runs normally without it\n"
            "accentizer = None\n"
            "try:\n"
            "    from ruaccent import RUAccent\n"
            "    accentizer = RUAccent()\n"
            "    accentizer.load(omograph_model_size=\"turbo3.1\", use_dictionary=True, tiny_mode=False)\n"
            "except Exception:\n"
            "    accentizer = None\n\n"
            "_STRESSED_WORD_RE = re.compile(r\"[А-Яа-яЁё]*\\+[А-Яа-яЁё+]*\")\n\n"
            "def _accentize(text: str, enabled: bool) -> str:\n"
            "    clean = (text or \"\").strip()\n"
            "    if not clean or not enabled or accentizer is None:\n"
            "        return clean\n"
            "    protected = []\n"
            "    def _shield(m):\n"
            "        tok = f\"XACC{len(protected)}X\"\n"
            "        protected.append((tok, m.group(0)))\n"
            "        return tok\n"
            "    shielded = _STRESSED_WORD_RE.sub(_shield, clean)\n"
            "    try:\n"
            "        out = str(accentizer.process_all(shielded) or shielded)\n"
            "    except Exception:\n"
            "        return clean\n"
            "    for tok, orig in protected:\n"
            "        out = out.replace(tok, orig, 1)\n"
            "    return out\n\n"
            "class SpeechReq(BaseModel):\n"
            "    input: str\n"
            "    voice: str = \"default\"\n"
            "    speed: float = 1.0\n"
            "    ref_audio: str = \"\"\n"
            "    ref_text: str = \"\"\n"
            "    ruaccent: bool = False\n\n"
            "@app.get(\"/v1/models\")\n"
            "def list_models():\n"
            "    return {\"data\": [{\"id\": \"F5TTS_v1_Base_v2\", \"ruaccent\": accentizer is not None}]}\n\n"
            "def _pad(text: str) -> str:\n"
            "    clean = (text or \"\").strip()\n"
            "    if not clean:\n"
            "        return \"\"\n"
            "    if clean[-1] not in \".!?…\":\n"
            "        clean += \".\"\n"
            "    return clean + \" \"\n\n"
            "@app.post(\"/v1/audio/speech\")\n"
            "def speech(req: SpeechReq):\n"
            "    if not req.ref_audio:\n"
            "        raise HTTPException(400, \"Select a voice profile in FBC GUI (Clones...)\")\n"
            "    tmp_path = \"\"\n"
            "    try:\n"
            "        with tempfile.NamedTemporaryFile(suffix=\".wav\", delete=False) as tf:\n"
            "            tf.write(base64.b64decode(req.ref_audio))\n"
            "            tmp_path = tf.name\n"
            "        wav, sr, _ = tts.infer(\n"
            "            ref_file=tmp_path,\n"
            "            ref_text=_pad(_accentize(req.ref_text, req.ruaccent)),\n"
            "            gen_text=_pad(_accentize(req.input, req.ruaccent)),\n"
            "            speed=req.speed,\n"
            "            cross_fade_duration=0.15,\n"
            "            nfe_step=32,\n"
            "            remove_silence=False,\n"
            "        )\n"
            "        buf = io.BytesIO()\n"
            "        sf.write(buf, wav, sr, format=\"WAV\")\n"
            "        return Response(content=buf.getvalue(), media_type=\"audio/wav\")\n"
            "    finally:\n"
            "        if tmp_path and os.path.exists(tmp_path):\n"
            "            os.unlink(tmp_path)\n"
            "```\n\n"
            "Start the server in this folder:\n\n"
            "```bash\n"
            ".venv/bin/uvicorn server:app --host 127.0.0.1 --port 7860\n"
            "```\n\n"
            "Verify it is running in another terminal:\n\n"
            "```bash\n"
            "curl http://localhost:7860/v1/models\n"
            "```\n\n"
            "*(Alternative: ready-made wrappers on GitHub — https://github.com/matthewhand/openai-f5-tts or https://github.com/asaddi/f5-tts-serve.)*\n\n"
            "## Step 4. Connect in FBC GUI (Mandatory Voice Clone Profile)\n\n"
            "> **IMPORTANT:** F5-TTS Russian has **no built-in voices**. Narration will fail with HTTP 400\n"
            "> until you record/import a voice clip and select it in **Clones...**.\n\n"
            "1. Record a clean **10–11.5s** Russian sample (strictly **<= 12s** — F5-TTS auto-trims audio\n"
            "   longer than 12s while keeping full `ref_text`, which clips word endings; leave ~0.5–1s\n"
            "   of silence at the end). Recommended calibration text:\n"
            "   `Тёплым осенним вечером лёгкий ветер шуршал жёлтой листвой, а в тишине старого сада мерцали фонари, обещая спокойный и долгий рассказ.`\n"
            "2. In FBC GUI Settings -> AI & Plugins -> Audiobook Narration, click **Clones...**,\n"
            "   import the recording, paste the exact `ref_text`, click **Save Text**, test with\n"
            "   **Test TTS (1 sentence)**, and click **Use Profile**.\n"
            "3. (Recommended) Keep `ruaccent` installed in the TTS server `.venv` and enable **RUAccent stress marks**.\n"
            "4. Click **Test** to verify `http://localhost:7860`.\n"
        ),
    ),
    TtsServerPreset(
        preset_id="chatterbox_docker",
        title="Chatterbox Multilingual (Docker)",
        engine="chatterbox",
        platform_hint="Linux / Windows / macOS (GPU 8+ GB VRAM recommended)",
        base_url="http://localhost:8004",
        default_model="chatterbox-multilingual",
        default_voice="default",
        summary_ru="Эмоциональная озвучка на 23 языках (включая русский) с параметрами exaggeration и cfg_weight.",
        summary_en="Expressive 23-language TTS (including Russian) with exaggeration and cfg_weight controls.",
        start_command="docker compose up -d",
        compose_yaml=(
            "services:\n"
            "  chatterbox-tts:\n"
            "    image: ghcr.io/devnen/chatterbox-tts-server:latest\n"
            "    container_name: fbc-chatterbox-tts\n"
            "    ports:\n"
            "      - \"8004:8004\"\n"
            "    volumes:\n"
            "      - ./voices:/app/voices\n"
            "      - ./hf_cache:/root/.cache/huggingface\n"
            "    restart: unless-stopped\n"
        ),
        instructions_md=(
            "# Chatterbox Multilingual TTS (Docker)\n\n"
            "1. Start the container in this folder:\n\n"
            "```bash\n"
            "docker compose up -d\n"
            "```\n\n"
            "2. Wait until `http://localhost:8004/v1/models` responds.\n"
            "3. Tune **Exaggeration** (0.4–0.65) and **CFG weight** (0.4–0.5) in FBC GUI Settings.\n"
        ),
    ),
    TtsServerPreset(
        preset_id="xtts_v2_docker",
        title="XTTS v2 / OpenedAI-Speech (Docker)",
        engine="xtts_v2",
        platform_hint="Linux / Windows / macOS (CUDA or CPU)",
        base_url="http://localhost:8000",
        default_model="tts-1",
        default_voice="alloy",
        summary_ru="Проверенный временем OpenAI-совместимый сервер OpenedAI-Speech с движком Coqui XTTS v2.",
        summary_en="Battle-tested OpenedAI-Speech OpenAI-compatible server powered by Coqui XTTS v2.",
        start_command="docker compose up -d",
        compose_yaml=(
            "services:\n"
            "  openedai-speech:\n"
            "    image: ghcr.io/matatonic/openedai-speech:latest\n"
            "    container_name: fbc-xtts-v2\n"
            "    ports:\n"
            "      - \"8000:8000\"\n"
            "    environment:\n"
            "      - TTS_HOME=/app/voices\n"
            "      - HF_HOME=/app/voices\n"
            "    volumes:\n"
            "      - ./voices:/app/voices\n"
            "      - ./config:/app/config\n"
            "    restart: unless-stopped\n"
        ),
        instructions_md=(
            "# XTTS v2 / OpenedAI-Speech (Docker)\n\n"
            "1. Run in this folder:\n\n"
            "```bash\n"
            "docker compose up -d\n"
            "```\n\n"
            "2. Check server status at `http://localhost:8000` in FBC GUI Settings -> AI -> TTS.\n"
        ),
    ),
    TtsServerPreset(
        preset_id="kokoro_docker",
        title="Kokoro-FastAPI (Docker CPU/GPU)",
        engine="kokoro",
        platform_hint="Linux / Windows / macOS (fast on CPU)",
        base_url="http://localhost:8880",
        default_model="kokoro",
        default_voice="af_heart",
        summary_ru="Сверхбыстрый и лёгкий TTS-сервер (идеально для английских книг даже без GPU).",
        summary_en="Ultra-fast lightweight TTS server (ideal for English audiobooks even on CPU).",
        start_command="docker compose up -d",
        compose_yaml=(
            "services:\n"
            "  kokoro-tts:\n"
            "    image: ghcr.io/remsky/kokoro-fastapi-cpu:latest\n"
            "    container_name: fbc-kokoro-tts\n"
            "    ports:\n"
            "      - \"8880:8880\"\n"
            "    restart: unless-stopped\n"
        ),
        instructions_md=(
            "# Kokoro-FastAPI (Docker)\n\n"
            "1. Run in this folder:\n\n"
            "```bash\n"
            "docker compose up -d\n"
            "```\n\n"
            "2. Click **Test** in FBC GUI Settings -> AI -> TTS (`http://localhost:8880`).\n"
        ),
    ),
)


def get_piper_voices_dir(base_dir: str | Path) -> Path:
    """Return the local storage directory for downloaded Piper ONNX voices."""
    return Path(base_dir) / "tts_voices" / "piper"


def get_piper_voice_spec(voice_id: str) -> PiperVoiceSpec | None:
    """Look up a Piper voice specification in the built-in catalog."""
    key = (voice_id or "").strip()
    for spec in PIPER_VOICE_CATALOG:
        if spec.voice_id == key:
            return spec
    return None


def get_tts_server_preset(preset_id: str) -> TtsServerPreset | None:
    """Look up a local TTS server deployment preset by ID."""
    key = (preset_id or "").strip()
    for preset in TTS_SERVER_PRESETS:
        if preset.preset_id == key:
            return preset
    return None


def _ensure_within_dir(root: Path, candidate: Path) -> Path:
    return ensure_within_dir(
        root,
        candidate,
        error_cls=TtsInstallerError,
        error_message="Invalid target path outside voices directory",
    )


def _validate_voice_id(voice_id: str) -> str:
    clean = (voice_id or "").strip()
    if not _SAFE_VOICE_ID_RE.match(clean) or ".." in clean:
        raise TtsInstallerError(f"Invalid Piper voice ID: {voice_id!r}")
    return clean


def list_installed_piper_voices(voices_dir: str | Path) -> list[InstalledPiperVoice]:
    """List all downloaded Piper ONNX voices in ``voices_dir``."""
    root = Path(voices_dir)
    if not root.is_dir():
        return []
    found: list[InstalledPiperVoice] = []
    for onnx_fp in sorted(root.glob("*.onnx")):
        cfg_fp = root / f"{onnx_fp.name}.json"
        size_bytes = onnx_fp.stat().st_size if onnx_fp.is_file() else 0
        found.append(
            InstalledPiperVoice(
                voice_id=onnx_fp.stem,
                onnx_path=onnx_fp,
                config_path=cfg_fp,
                size_bytes=size_bytes,
            )
        )
    return found


def _download_https_file(
    url: str,
    dest_path: Path,
    *,
    timeout_sec: float = 60.0,
    expected_sha256: str = "",
    strict_sha256: bool = True,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    label: str = "",
) -> int:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise TtsInstallerError(f"Only HTTPS download URLs are allowed: {url!r}")

    if cancel_event is not None and cancel_event.is_set():
        raise AiCancelledError("Download cancelled")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.parent / f".{dest_path.name}.part"
    hasher = hashlib.sha256()
    downloaded = 0

    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"FBC-GUI/{_APP_VERSION}"},
        method="GET",
    )
    ctx = _build_ssl_context()
    try:
        with safe_urlopen(
            req,
            timeout=timeout_sec,
            context=ctx,
            require_https=True,
            allowed_hosts=_PIPER_ALLOWED_HOSTS,
            allow_private_ips=False,
        ) as resp:
            raw_len = resp.headers.get("Content-Length")
            total = int(raw_len) if raw_len and raw_len.isdigit() else 0
            if total > _MAX_PIPER_FILE_BYTES:
                raise TtsInstallerError("Remote voice file exceeds maximum allowed size")

            with open(tmp_path, "wb") as out_f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise AiCancelledError("Download cancelled")
                    chunk = resp.read(_DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > _MAX_PIPER_FILE_BYTES:
                        raise TtsInstallerError("Downloaded voice file exceeds maximum allowed size")
                    out_f.write(chunk)
                    hasher.update(chunk)
                    if progress_callback is not None:
                        progress_callback(downloaded, total or downloaded, label or dest_path.name)

        want_hash = (expected_sha256 or "").strip().lower()
        if want_hash:
            got_hash = hasher.hexdigest().lower()
            if not hmac.compare_digest(got_hash, want_hash):
                msg = f"SHA-256 mismatch for {dest_path.name}: expected {want_hash[:12]}..., got {got_hash[:12]}..."
                if strict_sha256:
                    raise TtsInstallerError(msg)
                logger.warning("%s; continuing with fallback", msg)

        atomic_replace(tmp_path, dest_path)
        return downloaded
    except AiCancelledError:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    except (ValueError, urllib.error.URLError, OSError, TtsInstallerError) as e:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        if isinstance(e, TtsInstallerError):
            raise
        raise TtsInstallerError(f"Failed to download {dest_path.name}: {e}") from e


def download_piper_voice(
    voice_spec_or_id: PiperVoiceSpec | str,
    voices_dir: str | Path,
    *,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    timeout_sec: float = 60.0,
    expected_sha256: str = "",
    expected_config_sha256: str = "",
    strict_sha256: bool | None = None,
) -> InstalledPiperVoice:
    """Download a Piper ONNX model and its JSON config into ``voices_dir``."""
    if isinstance(voice_spec_or_id, PiperVoiceSpec):
        spec = voice_spec_or_id
    else:
        spec = get_piper_voice_spec(str(voice_spec_or_id))
        if spec is None:
            raise TtsInstallerError(f"Unknown Piper voice ID: {voice_spec_or_id!r}")

    safe_id = _validate_voice_id(spec.voice_id)
    root = Path(voices_dir)
    root.mkdir(parents=True, exist_ok=True)

    onnx_dest = _ensure_within_dir(root, root / f"{safe_id}.onnx")
    cfg_dest = _ensure_within_dir(root, root / f"{safe_id}.onnx.json")

    explicit_onnx_sha = (expected_sha256 or "").strip()
    explicit_cfg_sha = (expected_config_sha256 or "").strip()
    sha = explicit_onnx_sha or (spec.sha256 or "").strip()
    cfg_sha = explicit_cfg_sha or (spec.config_sha256 or "").strip()
    eff_strict_onnx = bool(strict_sha256) if strict_sha256 is not None else bool(explicit_onnx_sha)
    eff_strict_cfg = bool(strict_sha256) if strict_sha256 is not None else bool(explicit_cfg_sha)

    size_bytes = _download_https_file(
        spec.onnx_url,
        onnx_dest,
        timeout_sec=timeout_sec,
        expected_sha256=sha,
        strict_sha256=eff_strict_onnx,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
        label=f"{safe_id}.onnx",
    )
    _download_https_file(
        spec.config_url,
        cfg_dest,
        timeout_sec=timeout_sec,
        expected_sha256=cfg_sha,
        strict_sha256=eff_strict_cfg,
        progress_callback=None,
        cancel_event=cancel_event,
        label=f"{safe_id}.onnx.json",
    )

    return InstalledPiperVoice(
        voice_id=safe_id,
        onnx_path=onnx_dest,
        config_path=cfg_dest,
        size_bytes=size_bytes,
    )


def delete_piper_voice(voices_dir: str | Path, voice_id: str) -> bool:
    """Delete an installed Piper ONNX voice and its JSON config."""
    root = Path(voices_dir)
    if not root.is_dir():
        return False
    safe_id = _validate_voice_id(voice_id)
    onnx_dest = _ensure_within_dir(root, root / f"{safe_id}.onnx")
    cfg_dest = _ensure_within_dir(root, root / f"{safe_id}.onnx.json")
    removed = False
    for fp in (onnx_dest, cfg_dest):
        if fp.is_file():
            fp.unlink()
            removed = True
    return removed


def detect_local_deploy_tools() -> dict[str, str]:
    """Detect installed local deployment tools (docker, uv, python3, piper, ffmpeg)."""
    tools = ("docker", "uv", "python3", "piper", "ffmpeg")
    return {name: (shutil.which(name) or "") for name in tools}


def generate_tts_server_bundle(
    preset_id: str,
    target_dir: str | Path,
) -> GeneratedServerBundle:
    """Generate docker-compose.yml and setup instructions for a local neural TTS server."""
    preset = get_tts_server_preset(preset_id)
    if preset is None:
        raise TtsInstallerError(f"Unknown TTS server preset: {preset_id!r}")

    dest = Path(target_dir).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)

    created: list[Path] = []
    if preset.compose_yaml.strip():
        compose_fp = dest / "docker-compose.yml"
        compose_fp.write_text(preset.compose_yaml, encoding="utf-8")
        created.append(compose_fp)

    readme_fp = dest / "README_START.md"
    readme_fp.write_text(preset.instructions_md or f"# {preset.title}\n\n{preset.start_command}\n", encoding="utf-8")
    created.append(readme_fp)

    return GeneratedServerBundle(
        preset=preset,
        target_dir=dest,
        created_files=tuple(created),
        settings_patch=preset.settings_patch(),
    )
