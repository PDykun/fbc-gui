# ✨ AI in FBC GUI: Step-by-Step User Guide

**Русская версия:** [AI в FBC GUI (RU)](AI_GUIDE_RU.md) • **Main User Guide:** [USER_GUIDE_EN.md](USER_GUIDE_EN.md) • **Release History:** [docs/README.md](README.md)

All AI features in **FBC GUI** are strictly **optional** (disabled by default) and designed **Local-First**: you can run everything for free on your own computer without sending books to the cloud, or connect cloud APIs (**OpenAI**, **OpenRouter**, **Google Gemini**) whenever you prefer.

This guide walks you through everything step by step — from what to install first and how to add models, to connecting them in FBC GUI, verifying that everything works, and running ready-to-use commands.

---

## Table of Contents

1. [What AI Can Do in FBC GUI (In Plain Language)](#1-what-ai-can-do-in-fbc-gui-in-plain-language)
2. [5-Minute Quick Start (Easiest Path)](#2-5-minute-quick-start-easiest-path)
3. [Where AI Settings Live & How API Keys Are Stored](#3-where-ai-settings-live--how-api-keys-are-stored)
4. [Connecting a Language Model (LLM) — for X-Ray, Word Wise & Cover Prompts](#4-connecting-a-language-model-llm--for-x-ray-word-wise--cover-prompts)
5. [Connecting an Image Generator — for Cover Studio Backgrounds](#5-connecting-an-image-generator--for-cover-studio-backgrounds)
6. [Spoiler-Free X-Ray Glossary & Word Wise](#6-spoiler-free-x-ray-glossary--word-wise)
7. [Narrating Books into Audiobooks (TTS → `.m4b`)](#7-narrating-books-into-audiobooks-tts--m4b)
8. [Testing & Verification (GUI & Headless CLI `fbc_cli.py`)](#8-testing--verification-gui--headless-cli-fbc_clipy)
9. [Troubleshooting Common Issues](#9-troubleshooting-common-issues)

---

## 1. What AI Can Do in FBC GUI (In Plain Language)

| Feature | What It Does | What You Need | Works Offline? |
| :--- | :--- | :--- | :---: |
| **🎨 Cover Studio AI Backgrounds** | Generates atmospheric background artwork from the book's annotation and automatically preserves text legibility on E Ink screens (*E Ink Contrast Guard*). | An image generator (local ComfyUI / Flux / Automatic1111 / Forge or OpenAI Images) + optional LLM to craft the visual scene prompt. | ✅ Yes (with local generator) |
| **🔎 Spoiler-Free X-Ray Glossary** | Reads chapters in order and builds a reference glossary of characters, locations, and terms **strictly without spoilers** from later chapters. Embeds into any format (`EPUB`/`KEPUB`/`AZW3`/`KFX`/`PDF`) or exports `XRAY.entities.<ASIN>.asc` for Kindle. | Any LLM (Ollama / LM Studio / OpenAI / Gemini / OpenRouter) — **or works without AI at all** using built-in offline heuristics. | ✅ Yes (100%) |
| **📖 Word Wise (Rare Words)** | Finds difficult, rare, or foreign words in a book and creates concise explanations or translations (great for reading in a second language). | Any LLM (local or cloud) — or built-in offline heuristics. | ✅ Yes (100%) |
| **🎧 Audiobook Narration (TTS → `.m4b`)** | Converts selected chapters into a chaptered `.m4b` audiobook with table of contents (`FFMETADATA1`) and embedded cover art (or automatic Cover Studio cover). | `ffmpeg` + any of the 5 TTS backends (**Kokoro**, **Piper**, **Silero**, **Edge-TTS**, or **OS System TTS**). | ✅ Yes (except Edge-TTS) |
| **🖥️ Headless CLI (`fbc_cli.py`)** | Runs `ai-check`, `xray`, `tts`, `convert`, `watch`, and `serve` on Linux / Docker / NAS without a GUI. | Python 3.11+ and `requirements-headless.txt` (no PyQt6). | ✅ Yes |

> **Good to know:** you do **not** need to install everything at once. If you only want X-Ray and Word Wise, set up Ollama (or a cloud LLM key). If you only want audiobooks, install `ffmpeg` and pick a TTS engine.

---

## 2. 5-Minute Quick Start (Easiest Path)

If you are new to local AI and want to try it in FBC GUI **for free with zero accounts**:

1. **Install Ollama** (for X-Ray, Word Wise, and cover prompts):
   - **macOS:** download from `ollama.com` or install via Homebrew (`brew install ollama`).
   - **Windows:** download the installer from `ollama.com` or install via WinGet (`winget install Ollama.Ollama`).
2. **Download a fast, capable model** (~4.7 GB, handles English, Russian, and many other languages well):
   ```bash
   ollama pull qwen2.5:7b
   ```
3. **Enable AI in FBC GUI:**
   - Open **Settings → AI & Plugins**.
   - Turn on **Enable AI modules**.
   - Under **LANGUAGE MODEL (LLM)**, choose **Ollama (Local)**, keep `http://localhost:11434`, and enter `qwen2.5:7b` in **LLM model**.
   - Click **Test** — you should see a success message listing your installed models.
4. **Try it on a book:**
   - Add any book to the **Converter** queue → right-click it → **X-Ray Glossary & Word Wise...** → **Generate**.

Want to try **audiobooks** right away too? Install `ffmpeg` (`brew install ffmpeg` on macOS or `winget install Gyan.FFmpeg` on Windows), select **OS System TTS** in Settings, then right-click a book → **Export as Audiobook (.m4b)...** — it works immediately with no extra model downloads.

---

## 3. Where AI Settings Live & How API Keys Are Stored

All AI configuration lives in **Settings → AI & Plugins** (the 8th category in the Settings sidebar).

The top card (**INTELLIGENT LAYER (OPTIONAL MODULES)**) controls:
- **Enable AI modules** — master toggle. When off, FBC GUI never sends any AI requests.
- **Local AI endpoints** (enabled by default) — allows HTTP connections to servers on your computer (`localhost`) or home LAN (e.g., a desktop PC with a GPU or NAS). Built-in protection always blocks link-local and reserved network addresses.
- **AI results cache (`ai_cache.sqlite`)** — stores LLM outputs and generated cover backgrounds separately from your library and `user_state.db`. When you change fonts, templates, or E Ink preview in Cover Studio, rendering is instant with zero extra AI calls. Click **Clear Cache** anytime to free space safely.

### Key Security
- In the desktop app, API keys (**LLM API key**, **Image API key**) are **never written in plaintext to `settings.json`** — they are stored in your OS secret vault (**macOS Keychain** or **Windows Credential Manager** via `keyring`).
- In Headless CLI / Docker mode (`fbc_cli.py`), keys can be passed via the `FBC_LLM_API_KEY` and `FBC_IMAGE_API_KEY` environment variables.

---

## 4. Connecting a Language Model (LLM) — for X-Ray, Word Wise & Cover Prompts

An LLM powers three features:
1. **Cover Studio → From Annotation** — turns a book's blurb into a clean visual scene description (no text or watermarks) for image generation.
2. **X-Ray** — reads chapters sequentially and writes spoiler-free summaries of characters, places, and terms.
3. **Word Wise** — explains rare or foreign words in clear, concise language.

### Option A (Local, Free): Ollama

**Ollama** is the easiest way to run modern open-weight LLMs locally on macOS (especially Apple Silicon M1–M4), Windows (NVIDIA/AMD GPU or CPU), and Linux.

#### Step 1. Install Ollama
- **macOS:** download from `ollama.com` and launch it (a llama icon appears in the Menu Bar), or install via Homebrew:
  ```bash
  brew install ollama
  brew services start ollama
  ```
- **Windows:** download from `ollama.com` or run in PowerShell:
  ```powershell
  winget install Ollama.Ollama
  ```
- **Linux:** follow the official guide on `ollama.com` or run the official `ollama/ollama` Docker image.

#### Step 2. Download a Model
Open Terminal (macOS/Linux) or PowerShell (Windows) and pull one of these recommended models:

| Command | Size | Recommended RAM / VRAM | Best For |
| :--- | :---: | :---: | :--- |
| `ollama pull qwen2.5:3b` | ~1.9 GB | 8 GB | Lightweight & fast on older laptops; strong multilingual support. |
| `ollama pull qwen2.5:7b` | ~4.7 GB | 16 GB | **Best all-around default** for X-Ray, Word Wise, and cover prompts. |
| `ollama pull llama3.1:8b` | ~4.9 GB | 16 GB | Great for English books and vivid cover art prompts. |
| `ollama pull gemma3:12b` | ~8.1 GB | 24 GB+ | Higher detail and nuance on high-RAM machines. |

Verify the model is installed:
```bash
ollama list
```
If the background service isn't running, start it in a terminal with `ollama serve`.

#### Step 3. Connect in FBC GUI
1. Open **Settings → AI & Plugins**.
2. Enable **Enable AI modules** and **Local AI endpoints**.
3. Under **LANGUAGE MODEL (LLM)**:
   - **LLM provider:** `Ollama (Local)`
   - **LLM server URL:** `http://localhost:11434` *(or your LAN server IP with port `11434`)*
   - **LLM model:** `qwen2.5:7b` *(exact name from `ollama list`)*
   - No API key is needed (the key field is hidden automatically).
4. Click **Test** under **Test LLM connection**.

### Option B (Local, Graphical UI): LM Studio

If you prefer a graphical desktop app over the terminal, **LM Studio** makes searching and running local models effortless (this provider also works with `llama.cpp server`, `vLLM`, and `LocalAI`).

1. Download and install **LM Studio** from `lmstudio.ai`.
2. Open the **Discover** tab, search for `Qwen2.5 7B Instruct` (GGUF `Q4_K_M`), and click **Download**.
3. Open the **Developer (Local Server)** tab on the left:
   - Load the downloaded model from the top bar.
   - Click **Start Server** — it listens on `http://localhost:1234`.
4. In **FBC GUI → Settings → AI & Plugins → LANGUAGE MODEL (LLM)**:
   - **LLM provider:** `LM Studio / OpenAI-Compatible`
   - **LLM server URL:** `http://localhost:1234/v1`
   - **LLM model:** copy the exact loaded model ID shown in LM Studio.
   - **LLM API key:** leave blank.
5. Click **Test**.

### Option C (Cloud): OpenAI, OpenRouter, Google Gemini

Cloud models require zero local RAM/GPU and respond quickly on any computer — you only need an API key.

| Provider in FBC GUI | Where to Get an API Key | LLM Server URL (Auto-Filled) | Example Models |
| :--- | :--- | :--- | :--- |
| **OpenAI API** | OpenAI Platform (`platform.openai.com` → API Keys) | `https://api.openai.com/v1` | `gpt-4o-mini` *(fast & low cost)*, `gpt-4.1-mini` |
| **OpenRouter API** | OpenRouter (`openrouter.ai` → Keys — one key for dozens of models, including free tiers) | `https://openrouter.ai/api/v1` | `google/gemini-2.5-flash`, `openai/gpt-4o-mini`, `qwen/qwen-2.5-72b-instruct` |
| **Google Gemini API** | Google AI Studio (`aistudio.google.com` → Get API key — offers a free tier) | `https://generativelanguage.googleapis.com/v1beta` | `gemini-2.5-flash` *(fast)*, `gemini-2.5-pro` |

#### Setup Steps:
1. Create and copy an API key from your chosen provider's dashboard.
2. In **FBC GUI → Settings → AI & Plugins**, turn on **Enable AI modules**.
3. Under **LANGUAGE MODEL (LLM)**, choose the provider — **LLM server URL** fills in automatically.
4. Enter a model name (e.g., `gemini-2.5-flash` or `gpt-4o-mini`) and paste your key into **LLM API key**.
5. Click **Test** to verify connectivity and credentials.

---

## 5. Connecting an Image Generator — for Cover Studio Backgrounds

**Cover Studio** creates clean typographic covers completely offline without AI. Connecting an image generator unlocks custom illustrated cover backgrounds tailored to each book.

FBC GUI supports **4 local** and **1 cloud** image provider under **IMAGE GENERATION (COVER STUDIO AI)**:

### Local: ComfyUI (SDXL & Flux)

**ComfyUI** is a fast, flexible local image generation backend.

1. **Install ComfyUI:** the easiest option is **ComfyUI Desktop** (official macOS & Windows installer from `comfy.org`), or install ComfyUI from GitHub (`comfyanonymous/ComfyUI`).
2. **Add a model checkpoint:**
   - For **SDXL / SD 1.5**: place a `.safetensors` checkpoint (e.g., `sd_xl_base_1.0.safetensors` or `juggernautXL.safetensors`) in `ComfyUI/models/checkpoints/`.
   - For **Flux** (e.g., `flux1-schnell` — fast and crisp): place the checkpoint in `ComfyUI/models/checkpoints/` (or `models/unet/` depending on your ComfyUI setup).
3. **Start ComfyUI:** by default it listens on `http://localhost:8188`.
4. **Configure in FBC GUI → Settings → AI & Plugins → IMAGE GENERATION:**
   - **Image provider:** **`ComfyUI (Local)`** (for SDXL / SD 1.5) or **`Flux (ComfyUI, Local)`** (for Flux).
   - **Image server URL:** `http://localhost:8188`
   - **Model / checkpoint:** checkpoint filename (e.g., `sd_xl_base_1.0.safetensors` or `flux1-schnell.safetensors`), or leave blank to use ComfyUI's default.
   - Click **Test**.

### Local: Automatic1111 WebUI & SD WebUI Forge

If you already use **Automatic1111** or **SD WebUI Forge** (supports SDXL & Flux):

1. **Enable the API flag on launch (`--api` is mandatory):**
   - **Windows:** edit `webui-user.bat` and set `set COMMANDLINE_ARGS=--api`.
   - **macOS / Linux:** edit `webui-user.sh` and set `export COMMANDLINE_ARGS="--api"`, or launch directly with `./webui.sh --api`.
2. Ensure at least one `.safetensors` checkpoint is in `models/Stable-diffusion/` and start WebUI (`http://localhost:7860`).
3. **Configure in FBC GUI → Settings → AI & Plugins → IMAGE GENERATION:**
   - **Image provider:** **`Automatic1111 (Local)`** or **`SD WebUI Forge (Local)`**.
   - **Image server URL:** `http://localhost:7860`
   - **Model / checkpoint:** optional (leave blank to use the currently loaded WebUI checkpoint).
   - Click **Test**.

### Cloud: OpenAI Images API

Requires no local GPU or extra software:

1. Create an API key in **OpenAI Platform** (`platform.openai.com`).
2. In **FBC GUI → Settings → AI & Plugins → IMAGE GENERATION**:
   - **Image provider:** **`OpenAI Images API`**
   - **Image server URL:** `https://api.openai.com/v1` *(auto-filled)*
   - **Model / checkpoint:** `gpt-image-1` *(or `dall-e-3`)*
   - **Image API key:** paste your key (stored in OS keychain).
3. Click **Test**.

### How to Create an AI Cover in Cover Studio

1. Select a book in the **Converter** queue and click **Create Cover...** on the right panel (or right-click → **Create Cover in Cover Studio...**).
2. Pick a template — **Art Poster** is tailored for illustrated covers, though AI backgrounds work with other templates too.
3. In the **AI Background (Optional)** section:
   - Choose a **Style** (*Auto by genre*, *Painterly*, *E Ink Engraving*, *Sci-Fi Art*, *Watercolor*, *Minimalist*).
   - Click **From Annotation** — FBC GUI builds a no-text, no-watermark scene prompt (using your LLM if configured, or deterministic genre rules otherwise). You can edit the prompt freely.
   - Click **Generate**.
4. Once the artwork renders, **E Ink Contrast Guard** automatically applies an adaptive scrim (*Light / Medium / Strong*) so the title and author remain legible (`≥ 7:1` WCAG contrast) even on monochrome Kindle/Kobo screens.
5. Toggle **Tint with series color** to keep all volumes in a series visually cohesive (the generation `seed` is also derived deterministically from the series name).
6. Generated backgrounds are cached in `ai_cache.sqlite`, so switching fonts, templates, scrims, or **E Ink Display Simulation** is instantaneous. Click **Apply Cover**.

---

## 6. Spoiler-Free X-Ray Glossary & Word Wise

Ideal for epic fantasy/sci-fi series, classics with large casts, and reading books in a foreign language.

### Running in FBC GUI
1. Add a book to the **Converter** queue.
2. Right-click it → **X-Ray Glossary & Word Wise...**.
3. Keep **Use LLM (when configured in Settings → AI & Plugins)** checked.
   - *Tip:* if you uncheck it (or haven't configured an LLM), FBC GUI still builds a useful baseline glossary using built-in offline heuristics (100% offline, no AI required).
4. On the **X-Ray Glossary** tab, click **Generate**:
   - Chapters are analyzed in strict reading order. Once a character, location, or term is recorded on its first appearance, later chapters never overwrite that summary — keeping the glossary completely spoiler-free.
   - Use **Remove Selected** to prune any entry you don't want.
5. On the **Word Wise (Rare Words)** tab, choose **Hint language** (English / Russian) and **Difficulty** (*Medium* / *Advanced*), then click **Generate**.

### Saving Results
- **Embed into Book (Queue)** — appends clean reference sections to the queued book without modifying the source file (full **Undo/Redo** support). Works across **every output format** (`EPUB`, `KEPUB`, `AZW3`, `KFX`, `PDF`), and re-running updates the sections cleanly without duplicates.
- **Export Kindle (.asc)...** — writes a native Kindle SQLite sidecar (`XRAY.entities.<ASIN>.asc`). To use it on a Kindle, place the file inside the book's `.sdr` folder on the device (e.g., `documents/BookName.sdr/XRAY.entities.<ASIN>.asc`).

---

## 7. Narrating Books into Audiobooks (TTS → `.m4b`)

FBC GUI can turn any book into a proper **`.m4b` audiobook** with chapter markers (`FFMETADATA1`, supported by Apple Books, BookPlayer, Smart AudioBook Player, Voice, VLC) and embedded cover art (or an automatic Cover Studio cover when the book has none).

### Step 1. Install `ffmpeg` (Required for `.m4b`)

`ffmpeg` merges narrated chapters into an `.m4b` container, encodes speech to AAC, and embeds chapters and cover art.

- **macOS (Homebrew):**
  ```bash
  brew install ffmpeg
  ```
- **Windows (WinGet in PowerShell):**
  ```powershell
  winget install Gyan.FFmpeg
  ```
  *(Restart FBC GUI after installing so `PATH` is refreshed.)*
- **Linux (Debian / Ubuntu):**
  ```bash
  sudo apt update && sudo apt install -y ffmpeg
  ```

Verify installation:
```bash
ffmpeg -version
```

### Step 2. Choose & Install a TTS Engine

Configure your preferred engine under **Settings → AI & Plugins → AUDIOBOOK NARRATION (TTS → M4B)**:

#### 1. OS System TTS (Zero Setup — Fastest Way to Test)
- Uses your operating system's built-in voices: `say` on **macOS**, `System.Speech` on **Windows**, `espeak-ng` on **Linux**.
- **In FBC GUI:** select **`OS System TTS (say / SAPI / espeak)`**. Leave **Voice / speaker** empty to auto-pick by book language, or enter an OS voice name (on macOS, list installed voices with `say -v '?'`).

#### 2. Edge-TTS (High-Quality Neural Voices, Easy Install, Requires Internet)
Uses Microsoft Edge neural voices across dozens of languages.

1. Install `edge-tts`:
   ```bash
   pip install edge-tts
   ```
   *(If running FBC GUI from source inside `.venv`, run `.venv/bin/pip install edge-tts`.)*
2. List available voices (optional):
   ```bash
   edge-tts --list-voices | grep -E "en-US|en-GB|ru-RU"
   ```
3. **In FBC GUI:**
   - **TTS engine:** `Edge-TTS (Cloud plugin)`
   - **Voice / speaker:** e.g., `en-US-AriaNeural`, `en-US-GuyNeural`, `ru-RU-DmitryNeural` (leave empty for automatic selection by book language).

#### 3. Piper CLI (100% Local, Fast Even Without a GPU)
**Piper** is a lightweight, fast local ONNX neural TTS engine.

1. Install `piper-tts`:
   ```bash
   pip install piper-tts
   ```
2. Download a voice model (**both** `.onnx` and `.onnx.json` into the same folder) from the official `rhasspy/piper-voices` catalog on Hugging Face:
   - **English example:** `en_US-lessac-medium`.
   - **Russian example:** `ru_RU-dmitri-medium` or `ru_RU-irina-medium`.
   - You can download directly with Piper's built-in downloader:
     ```bash
     mkdir -p ~/piper-voices && cd ~/piper-voices
     python3 -m piper.download_voices en_US-lessac-medium
     ```
3. **In FBC GUI:**
   - **TTS engine:** `Piper CLI (Local, ONNX)`
   - **TTS model / .onnx file:** full path to the `.onnx` file (e.g., `/Users/name/piper-voices/en_US-lessac-medium.onnx`).

#### 4. Silero TTS API (100% Local, Ideal for Russian)
**Silero** offers natural local voices for Russian (`aidar`, `baya`, `kseniya`, `xenia`, `eugene`).

1. Start `silero-api-server`:
   ```bash
   pip install silero-api-server
   python -m silero_api_server --port 8010
   ```
2. **In FBC GUI:**
   - **TTS engine:** `Silero TTS API (Local)`
   - **TTS server URL:** `http://localhost:8010`
   - **Voice / speaker:** `aidar`, `baya`, `kseniya`, `xenia`, or `eugene`.

#### 5. Kokoro-FastAPI (100% Local, Very Natural English; OpenAI TTS Compatible)
**Kokoro-82M** produces remarkably lifelike speech locally.

1. Run **Kokoro-FastAPI** with Docker (CPU works on any machine; replace `cpu` with `gpu` for NVIDIA GPUs):
   ```bash
   docker run -p 8880:8880 ghcr.io/remsky/kokoro-fastapi-cpu:latest
   ```
2. **In FBC GUI:**
   - **TTS engine:** `Kokoro-FastAPI (Local / OpenAI TTS)`
   - **TTS server URL:** `http://localhost:8880`
   - **Voice / speaker:** `af_heart`, `af_bella`, `am_michael`, etc.
   - *(Also works with **OpenAI TTS API**: set URL to `https://api.openai.com`, model `tts-1`, voice `alloy` or `nova` — uses your **LLM API key**.)*

#### 6. Advanced Local Neural TTS for Russian & Multilingual Books (Qwen3-TTS, Chatterbox, F5-TTS Russian, XTTS v2)

FBC GUI's **`Kokoro-FastAPI (Local / OpenAI TTS)`** mode speaks the standard `POST /v1/audio/speech` protocol. This means you can already connect any local OpenAI-compatible neural TTS server with voice cloning and expressive narration:

| Engine / Model | Russian Quality | Voice Cloning | Recommended Hardware | OpenAI-Compatible Server |
| :--- | :---: | :---: | :--- | :--- |
| **Qwen3-TTS** (`QwenLM/Qwen3-TTS`, `1.7B` / `0.6B`) | ★★★★★ | ✅ 3–10s reference clip | Apple Silicon M1–M4 (**MLX**), NVIDIA GPU (CUDA) | `groxaxo/Qwen3-TTS-Openai-Fastapi` (port `8880`), `malaiwah/qwen3-tts-server`, `Neywa-Labs/mlx-audio` |
| **Chatterbox Multilingual** (`ResembleAI`) | ★★★★☆ | ✅ 5–15s reference clip + emotion control | NVIDIA CUDA, AMD ROCm, Apple Silicon MPS | `devnen/chatterbox-tts-server` (port `8004`) |
| **F5-TTS Russian** (`Misha24-10/F5-TTS_RUSSIAN`) | ★★★★★ | ✅ 5–12s reference clip + exact transcript | NVIDIA GPU (6+ GB VRAM), Apple Silicon MPS | OpenAI-compatible `F5-TTS` wrapper servers (best paired with `RUAccent`) |
| **XTTS v2** (`Coqui`) | ★★★☆☆ | ✅ 6–30s reference clip | NVIDIA GPU (4+ GB VRAM) | `matatonic/openedai-speech` (port `8000`, model `tts-1-hd`; upstream archived) |

##### Connecting Right Now (Examples: Qwen3-TTS & Chatterbox)
1. **Apple Silicon (macOS M1–M4) via MLX (`mlx-audio` + Qwen3-TTS):**
   ```bash
   pip install -U mlx-audio
   mlx_audio.server --host 127.0.0.1 --port 8880
   ```
   In **FBC GUI → Settings → AI & Plugins → AUDIOBOOK NARRATION**:
   - **TTS engine:** `Kokoro-FastAPI (Local / OpenAI TTS)`
   - **TTS server URL:** `http://localhost:8880`
   - **TTS model:** `mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit` *(or `0.6B` for lower memory usage)*
   - **Voice / speaker:** preset voice name (e.g., `Ryan`, `Serena`) or a saved clone profile on the server.

2. **Windows / Linux (NVIDIA GPU) or macOS — Chatterbox Multilingual (`devnen/chatterbox-tts-server`):**
   - Launch `devnen/chatterbox-tts-server` (default port `8004`), select **Chatterbox Multilingual** in its Web UI, and upload your reference voice clip (6–15s WAV).
   - In **FBC GUI**, select **`Kokoro-FastAPI (Local / OpenAI TTS)`**, set URL to `http://localhost:8004`, and enter your uploaded voice name in **Voice / speaker**.

3. **F5-TTS Russian (`Misha24-10/F5-TTS_RUSSIAN`):**
   - Use the `F5TTS_v1_Base_v2` or `F5TTS_v1_Base_accent_tune` checkpoint (trained on 5,000+ hours of speech with full Russian stress annotation).
   - Pairing with **`RUAccent`** (inserting `+` before stressed vowels) dramatically reduces mispronunciations in Russian fiction.

##### Best Practices for Russian Audiobooks
- **Reference voice sample:** use a clean **6–12 second** studio recording (WAV, mono, 24 kHz, no background music or reverb) in a calm narrative tone with an exact transcript (`ref_text`).
- **Stress & text normalization:** neural models (especially F5-TTS Russian and XTTS v2) perform significantly better when Russian stress marks (`RUAccent`) and expanded abbreviations/numbers are applied before synthesis.
- **Chunk length:** while Piper and Edge-TTS handle up to 900 characters per chunk, voice-cloning neural models (Chatterbox, F5-TTS, XTTS v2) sound most consistent with **250–450 character** sentence-aligned chunks, preventing voice drift or clipped endings.

#### Verify TTS in Settings
Choose your preferred **Audiobook bitrate (AAC)** (`64k` is ideal for spoken audio) and click **Test** next to **Test TTS & ffmpeg**. FBC GUI checks both the selected engine and `ffmpeg`.

### Step 3. Export an Audiobook in FBC GUI

1. Add a book to the **Converter** queue.
2. Right-click it → **Export as Audiobook (.m4b)...**.
3. Adjust **TTS engine**, **Voice**, **Speed** (`0.5×–2.0×`), and **Bitrate** (`48k–128k`) if needed.
4. Keep **Generate a Cover Studio cover when the book has no cover** checked for clean cover art.
5. Pick the chapters to narrate (for a quick test, click **Clear All** and check just Chapter 1).
6. Choose the output `.m4b` path and click **Create .m4b**.

---

## 8. Testing & Verification (GUI & Headless CLI `fbc_cli.py`)

### In the Desktop App (FBC GUI)
Open **Settings → AI & Plugins** and click **Test** in each card you use:
- **Test LLM connection** — verifies the LLM server and lists available models.
- **Test image generator** — verifies ComfyUI / Automatic1111 / Forge / OpenAI Images connectivity.
- **Test TTS & ffmpeg** — verifies both the TTS backend and `ffmpeg`.

### In the Command Line (`fbc_cli.py`) — Linux, Docker & NAS

Headless mode requires zero GUI libraries (`requirements-headless.txt`, no `PyQt6`).

#### 1. Check All AI Connections at Once
```bash
# Test LLM, image generator, and TTS + ffmpeg together:
python3 fbc_cli.py ai-check --target all

# Or test a single component:
python3 fbc_cli.py ai-check --target llm
python3 fbc_cli.py ai-check --target image
python3 fbc_cli.py ai-check --target tts
```

#### 2. Generate X-Ray & Word Wise from CLI
```bash
# Using your configured LLM — embed into FB2 and export Kindle .asc:
python3 fbc_cli.py xray book.fb2 \
  --lang en \
  --wordwise \
  --difficulty medium \
  --out-fb2 book_with_xray.fb2 \
  --kindle-asc XRAY.entities.B001EXAMPLE.asc \
  --asin B001EXAMPLE

# 100% offline without an LLM (built-in heuristic):
python3 fbc_cli.py xray book.fb2 --no-llm --out-fb2 book_with_xray.fb2
```

#### 3. Export an `.m4b` Audiobook from CLI
```bash
# Quick test of chapters 1-3 using OS System TTS:
python3 fbc_cli.py tts book.fb2 \
  --out book.m4b \
  --engine system \
  --chapters 1-3

# Narrate the whole book locally with Piper ONNX:
python3 fbc_cli.py tts book.fb2 \
  --out book.m4b \
  --engine piper \
  --model ~/piper-voices/en_US-lessac-medium.onnx \
  --bitrate 64k

# Narrate specific chapters via Edge-TTS or Kokoro-FastAPI:
python3 fbc_cli.py tts book.fb2 \
  --out book.m4b \
  --engine edge_tts \
  --voice en-US-AriaNeural \
  --speed 1.05 \
  --chapters 1,2,5-8
```

---

## 9. Troubleshooting Common Issues

| Symptom / Message | Cause | Fix |
| :--- | :--- | :--- |
| **Generate button in Cover Studio is disabled** | Master AI switch is turned off. | Open **Settings → AI & Plugins** and enable **Enable AI modules**. |
| **Cannot connect to `http://localhost:...`** | Local server is not running, or local endpoints are disabled. | 1. Make sure Ollama / LM Studio / ComfyUI / Automatic1111 is running.<br>2. Verify **Local AI endpoints** is enabled in **Settings → AI & Plugins**. |
| **Ollama connects, but reports `model not found`** | Model name typo or model hasn't been pulled yet. | Run `ollama list` in Terminal and paste the exact name (e.g., `qwen2.5:7b`) into **LLM model**. |
| **Automatic1111 / Forge fails test (404 / Connection refused)** | WebUI was launched without the API flag. | Restart Automatic1111 / Forge with `--api` (see Section 5). |
| **Cloud API returns `401 Unauthorized` or `403`** | Invalid API key or billing/quota limit reached. | Re-check the key in **API key** (no trailing spaces) and confirm active quota/billing on OpenAI / OpenRouter / Google AI Studio. |
| **`ffmpeg was not found on your system` when exporting `.m4b`** | `ffmpeg` is not installed or not in `PATH`. | Install via `brew install ffmpeg` (macOS), `winget install Gyan.FFmpeg` (Windows), or `sudo apt install ffmpeg` (Linux), then restart FBC GUI. |
| **Piper fails to load voice model** | Wrong path or missing companion `.onnx.json` file. | Keep both `*.onnx` and `*.onnx.json` in the same directory and enter the full `.onnx` path in **TTS model / .onnx file**. |
| **Cover Studio keeps showing a previous background** | Cached result in `ai_cache.sqlite` matched the same prompt & style. | Adjust the prompt/style or click **Clear Cache** in **Settings → AI & Plugins**. |
