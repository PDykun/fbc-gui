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
| **🎧 Audiobook Narration (TTS → `.m4b`)** | Converts selected chapters into a chaptered `.m4b` audiobook with cover art (or automatic Cover Studio cover), voice cloning, loudness normalization, and resumable chapter caching. | `ffmpeg` + any of the 10 TTS backends (**Qwen3-TTS**, **F5-TTS Russian**, **Chatterbox**, **XTTS v2**, **Ollama TTS**, **Kokoro**, **Piper**, **Silero**, **Edge-TTS**, or **OS System TTS**). | ✅ Yes (except Edge-TTS) |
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

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-settings-categories-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-settings-categories-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Settings → AI & Plugins (Modular Toggles)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-settings-categories-v218-dark-en.webp" width="850">
</picture>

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

#### Step 3. Connect & Manage Models Directly in FBC GUI
1. Open **Settings → AI & Plugins**.
2. Enable **Enable AI modules** and **Local AI endpoints**.
3. Under **LANGUAGE MODEL (LLM)**:
   - **LLM provider:** `Ollama (Local)`
   - **LLM server URL:** `http://localhost:11434` *(or your LAN server IP with port `11434`)*
   - **LLM model:** type a model name or use the built-in buttons next to the field:
     - **Models...** — queries installed models from your local Ollama server (`GET /api/tags`) and lets you pick one in 1 click.
     - **Pull...** — opens a pre-download dialog (`POST /api/pull` with live MB progress and Stop button) pre-filled with recommended models (`qwen2.5:7b`, `qwen2.5:3b`, `qwen3:8b`, `gemma3:12b`, `llama3.1:8b`) or any custom Ollama tag, and selects the model automatically when done.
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
   - **Model / checkpoint:** click **Models...** to fetch and pick an installed checkpoint from the server, or leave blank to let FBC GUI automatically pick the first available ComfyUI checkpoint.
   - **Render timeout (sec):** defaults to 600 s (total render cap). Set `0` to disable the total limit and use an idle timeout that automatically extends whenever ComfyUI reports new progress steps (live progress is shown on the Cover Studio progress bar).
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
   - **Model / checkpoint:** optional (click **Models...** to pick an installed checkpoint, or leave blank to use the currently loaded WebUI checkpoint).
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

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Cover Studio with AI Backgrounds & E Ink Contrast Guard" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp" width="820">
</picture>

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

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Spoiler-Free X-Ray Glossary & Word Wise" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-dark-en.webp" width="820">
</picture>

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

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Local TTS Audiobook Export (.m4b)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-dark-en.webp" width="820">
</picture>

FBC GUI turns any book into a proper **`.m4b` audiobook** with chapter markers (`FFMETADATA1`, supported by Apple Books, BookPlayer, Smart AudioBook Player, Voice, VLC), embedded cover art (or an automatic Cover Studio cover), zero-shot voice cloning, broadcast loudness normalization, and resumable chapter caching.

### Step 1. Install `ffmpeg` (Required for `.m4b`)

`ffmpeg` merges narrated chapters into `.m4b`, normalizes loudness, encodes speech to AAC, and embeds chapter markers and cover art.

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

### Step 2. Easiest Setup — Built-in “Voices & Servers Manager...”

You don't need to hunt for voice files or write Docker files by hand. Open **Settings → AI & Plugins → AUDIOBOOK NARRATION (TTS → M4B)** and click **Voices & Servers Manager...**.

The dialog has two tabs:

#### Tab 1: “Piper ONNX Voices” (1-Click Local CPU Voices)
Ideal if you don't have a dedicated GPU and want fast 100% offline narration on any laptop.

1. Install `piper-tts` once (the top of the tab shows immediately whether `piper` is detected on your `PATH`):
   ```bash
   pip install piper-tts
   ```
2. Pick a voice from the built-in catalog (Russian **Dmitri**, **Irina**, **Denis**, **Ruslan** or English **Lessac**, **Alba**, ~63 MB each) and click **Download Voice**.
   - Downloads stream directly from Hugging Face with a live progress bar, **Cancel** button, and integrity checks.
3. Once marked **`[Installed]`**, click **Use in Settings** — FBC GUI switches to `Piper CLI` and fills in the `.onnx` path automatically.

#### Tab 2: “Local TTS Server Wizard” (Studio Neural TTS & Voice Cloning)
Ideal for high-realism neural models with expressive delivery and voice cloning (**Qwen3-TTS**, **F5-TTS Russian**, **Chatterbox Multilingual**, **XTTS v2**, **Kokoro-FastAPI**).

1. The banner at the top detects your local tools (`docker`, `uv`, `python3`, `ffmpeg`, `piper`).
2. Choose a **Server preset** matching your hardware:
   - **Qwen3-TTS MLX (macOS Apple Silicon)** — best choice for Mac M1–M4 (runs natively without Docker).
   - **Qwen3-TTS (Docker + NVIDIA CUDA)** — best choice for PCs with an NVIDIA GPU (8+ GB VRAM).
   - **F5-TTS Russian (Python / uv venv)** — top-tier zero-shot Russian voice cloning from a 5–12s clip.
   - **Chatterbox Multilingual (Docker)** — expressive 23-language narration with emotion controls.
   - **XTTS v2 / OpenedAI-Speech (Docker)** — classic OpenAI-compatible voice-cloning server.
   - **Kokoro-FastAPI (Docker CPU/GPU)** — ultra-fast English narration even on CPU.
3. Pick a target folder (defaults to `~/fbc-tts-servers/<preset>`) and preview the generated `docker-compose.yml` and `README_START.md`.
4. Click **Generate & Apply to Settings** — FBC GUI writes the files and automatically applies the matching TTS engine, server URL, model, and default voice in Settings.
5. Click **Copy Start Command**, open a terminal in the generated folder, and run it (e.g., `docker compose up -d` or `uvx --from 'mlx-audio[server,tts]' mlx_audio.server --port 8880`).
6. Click **Test** next to **Test TTS & ffmpeg** in Settings.

### Step 3. Comparing All 10 Built-In TTS Engines

| Engine in FBC GUI | Russian Quality | Voice Cloning | Requirements | Default Endpoint |
| :--- | :---: | :---: | :--- | :---: |
| **Qwen3-TTS (OpenAI / MLX)** | ★★★★★ | ✅ + `instruct` style | Mac Apple Silicon (MLX) or NVIDIA GPU (Docker) | `http://localhost:8880` |
| **F5-TTS Russian** | ★★★★★ | ✅ + exact `ref_text` | NVIDIA GPU 6+ GB or Apple Silicon MPS | `http://localhost:7860` |
| **Chatterbox Multilingual** | ★★★★☆ | ✅ + `exaggeration` | NVIDIA / AMD / Apple Silicon (Docker) | `http://localhost:8004` |
| **XTTS v2 / OpenedAI-Speech** | ★★★☆☆ | ✅ | NVIDIA GPU or CPU (Docker) | `http://localhost:8000` |
| **Ollama TTS (Phonon / LFM3)** | — *(EN / 18+ langs ★★★★★)* | — | Ollama v0.40.11+ (no extra TTS server) | `http://localhost:11434` |
| **Kokoro-FastAPI / OpenAI TTS** | ★★☆☆☆ *(EN ★★★★★)* | — | Any PC (Docker CPU/GPU) or OpenAI API | `http://localhost:8880` |
| **Piper CLI (ONNX)** | ★★★☆☆ | — | Any CPU (`pip install piper-tts`) | local `.onnx` file |
| **Silero TTS API** | ★★★★☆ | — | Any CPU (`pip install silero-api-server`) | `http://localhost:8010` |
| **Edge-TTS (Cloud)** | ★★★★☆ | — | Internet + `pip install edge-tts` | Microsoft Cloud |
| **OS System TTS** | ★★☆☆☆ | — | Built into macOS / Windows / Linux | OS built-in |

#### Native Ollama TTS (Phonon / LFM3 — Zero Extra TTS Server)

If you already run **Ollama v0.40.11+** (`v0.40.13+` for `lfm3-audio` on Linux/Windows), you can narrate English and multilingual books directly through Ollama without Docker or Python environments:

| Ollama Model | Size | Speech Languages | Platform | Notes |
| :--- | :---: | :--- | :--- | :--- |
| **`phonon`** | ~65 MB | English (EN) | macOS Apple Silicon | Ultra-lightweight Gradium Phonon 31M (Apache 2.0); voices include `default`, `Zoey`, `Easton`, `Freya`. |
| **`phonon:40m`** | ~141 MB | EN, FR, DE, ES, PT | macOS Apple Silicon | 5 Western European languages (CC BY-NC). |
| **`lfm3-audio`** | ~1.7–2.1 GB | 18+ languages (EN, DE, FR, ES, IT, PT, PL, JP, ZH, etc.) | macOS, Linux, Windows | Liquid AI LFM3 2B (24 kHz), cross-platform since Ollama v0.40.13. |

> **Note on Russian:** current official Ollama speech models (`phonon`, `lfm3-audio`) **do not support Russian speech yet**. For Russian audiobooks, use **Qwen3-TTS**, **F5-TTS Russian**, **Chatterbox Multilingual**, **Piper**, or **Silero**.

**Configuring Ollama TTS in FBC GUI (no terminal required):**
1. Under **Settings → AI & Plugins → AUDIOBOOK NARRATION (TTS → M4B)**, choose **`Ollama TTS (Phonon / LFM3, Local)`** — the URL `http://localhost:11434` fills in automatically.
2. Next to **TTS model**, use the built-in buttons:
   - **Pull...** — downloads `phonon`, `phonon:40m`, or `lfm3-audio` straight into Ollama with live progress and cancellation (`POST /api/pull`).
   - **Models...** — lists speech-capable models already installed in your Ollama server.
3. Click **Voices...** next to **Voice / speaker** — FBC GUI queries `/api/show` for the selected model's voice list.
4. Click **Test** to verify Ollama connectivity, model availability, and `ffmpeg`.
5. *Speech speed (`0.8×`–`1.5×`):* because Ollama's `/v1/audio/speech` strictly rejects unsupported fields like `speed`, FBC GUI sends a minimal request and applies your chosen playback speed cleanly via `ffmpeg`'s `atempo` filter during chapter assembly.

#### Quick Manual Commands (Optional)
- **OS System TTS:** zero setup — on macOS, list voices with `say -v '?'`.
- **Edge-TTS:** `pip install edge-tts` (voices: `en-US-AriaNeural`, `en-US-GuyNeural`, `ru-RU-DmitryNeural`).
- **Silero TTS API:**
  ```bash
  pip install silero-api-server
  python -m silero_api_server --port 8010
  ```
- **Dynamic voice picker:** click **Voices...** next to **Voice / speaker** (in Settings or the Audiobook dialog) to query voices from your running TTS server (passing `?model=...` for `mlx_audio.server`, and falling back to the 9 built-in Qwen3-TTS `CustomVoice` speakers before the model is lazy-loaded).

#### Which Model Names to Enter in “TTS model / model file” (Reference Across All Engines)

The **TTS model / model file** field under **Settings → AI & Plugins → AUDIOBOOK NARRATION** tells FBC GUI which checkpoint or model file to use. Pick the value matching your engine and use case:

| Engine in FBC GUI | Value for “TTS model / model file” | When to Use / Notes |
| :--- | :--- | :--- |
| **Qwen3-TTS (MLX, macOS)** | `mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit` | **Default for Mac (built-in speakers + `instruct` style)** — 9 bundled voices, ~2.1 GB; does not use voice cloning. |
| **Qwen3-TTS (MLX, macOS)** | `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit` *(or `...-Base-bf16`)* | **Zero-shot voice cloning via Clones...** on Apple Silicon (requires reference WAV + `ref_text`). |
| **Qwen3-TTS (MLX, macOS)** | `mlx-community/Qwen3-TTS-12Hz-0.6B-Base-4bit` *(or `...-0.6B-Base-bf16`)* | **Lightweight voice cloning** for 8–16 GB Macs or faster synthesis. |
| **Qwen3-TTS (MLX, macOS)** | `mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-bf16` | **Voice design from text description** via `Reading style (instruct)` without a reference audio clip. |
| **Qwen3-TTS (MLX, macOS, RU stress)** | `3Xj90Ibl4U/qwen3-tts-12hz-1.7b-ru-stress-cf-mlx4` | **Stress-tuned `Base` model (MLX 4-bit)** following `U+0301` Russian stress marks (~96% accuracy) + voice cloning via **Clones...** and `RUAccent`. |
| **Qwen3-TTS (Docker / CUDA)** | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` *(or `...0.6B-CustomVoice`)* | Built-in speakers + `instruct` on NVIDIA GPU *(must match `TTS_MODEL` in `docker-compose.yml`)*. |
| **Qwen3-TTS (Docker / CUDA)** | `Qwen/Qwen3-TTS-12Hz-1.7B-Base` *(or `...0.6B-Base`)* | Voice cloning on NVIDIA GPU *(also update `TTS_MODEL` in `docker-compose.yml` and restart the container)*. |
| **Qwen3-TTS (Docker / CUDA, RU stress)** | `siriusfreak/qwen3-tts-12hz-1.7b-ru-stress-cf` *(or mirror `shib79/qwen3-tts-12hz-1.7b-ru-stress-cf`)* | **Stress-tuned `Base` model (PyTorch)** following `U+0301` Russian stress marks + voice cloning *(also set in `TTS_MODEL`)*. |
| **Qwen3-TTS (Docker / CUDA)** | `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` | Voice creation from text prompt (`instruct`) on NVIDIA GPU. |
| **F5-TTS Russian** | `F5TTS_v1_Base_v2` *(or `Misha24-10/F5-TTS_RUSSIAN`)* | Display identifier (actual weights are loaded by `server.py` from `models/`). |
| **Chatterbox Multilingual** | `chatterbox-multilingual` *(or `chatterbox`)* | Default for the `chatterbox-tts-server` Docker container. |
| **XTTS v2 / OpenedAI-Speech** | `tts-1-hd` *(or `tts-1`)* | In `openedai-speech`, `tts-1-hd` selects XTTS v2 (multilingual + voice cloning), while `tts-1` uses fast Piper. |
| **Ollama TTS** | `phonon`, `phonon:40m`, or `lfm3-audio` | Pick/download via **Models...** / **Pull...** next to the field (Russian not supported yet). |
| **Kokoro-FastAPI / OpenAI** | `kokoro` *(local)* or `tts-1` / `gpt-4o-mini-tts` *(OpenAI API)* | Keep `kokoro` for local Kokoro-FastAPI. |
| **Piper CLI (ONNX)** | Full path to `.onnx` file *(e.g. `.../en_US-lessac-medium.onnx`)* | Filled automatically via **Voices & Servers Manager... → Use in Settings**. |
| **Silero / Edge-TTS / System** | *Leave blank* | Select the speaker in **Voice / speaker** only. |

#### Complete Qwen3-TTS Guide: Model Variants, `instruct` Style & Voice Cloning

**Qwen3-TTS** supports 10 major languages (including **English** and **Russian**) and ships as **three distinct checkpoint families**. Key rule: **a single checkpoint does not combine built-in speakers and voice cloning** — choose the checkpoint matching your workflow:

| Checkpoint Family | What It Does | “Voice / speaker” Field | “Clones...” Profile | “Reading style (`instruct`)” |
| :--- | :--- | :--- | :--- | :--- |
| **`CustomVoice`** | 9 built-in studio speakers + natural-language emotion & style control | Pick a speaker (`Ryan`, `Vivian`, `Serena`, `Aiden`, etc.) | **Not used** *(FBC GUI automatically ignores any active clone profile to prevent errors)* | ✅ Supported (including dynamic per-line prompts in Professional LLM mode) |
| **`Base`** | **Zero-shot voice cloning** from a 6–12s audio sample | Leave blank or `Ryan` | ✅ **Required** — select a profile with WAV + exact `ref_text` | Limited *(prosody primarily follows the reference clip)* |
| **`VoiceDesign`** | Invents a brand-new voice from a text description (age, timbre, delivery) | Leave blank | Not used | ✅ **Required** — describe the voice (e.g., *“Warm, deep male narrator in his 40s, calm steady audiobook delivery”*) |

##### 1. Running Qwen3-TTS on Apple Silicon (MLX)
`mlx_audio.server` downloads and switches models lazily based on the model ID sent by FBC GUI — **you do not need to restart the server when switching between `CustomVoice` and `Base`**:
```bash
brew install uv
# Start the local MLX server on port 8880:
uvx --from 'mlx-audio[server,tts]' mlx_audio.server --port 8880
```
To avoid waiting on the first synthesis request, you can pre-download checkpoints into your Hugging Face cache:
```bash
# Built-in voices + instruct style (~2.1 GB):
uvx --from huggingface_hub hf download mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit

# Zero-shot voice cloning (~2.1 GB):
uvx --from huggingface_hub hf download mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit
```
*(For 8–16 GB Macs or faster speed, use `mlx-community/Qwen3-TTS-12Hz-0.6B-Base-4bit` or `...-0.6B-Base-bf16`.)*

##### 2. Built-In Speakers + `instruct` Style (`CustomVoice`)
1. In **Settings → AI & Plugins → AUDIOBOOK NARRATION**, choose **`Qwen3-TTS (OpenAI / MLX, Local)`** with URL `http://localhost:8880`.
2. Set **TTS model** to **`mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit`** (on NVIDIA Docker: `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice`).
3. Click **Voices...** and pick one of the 9 built-in speakers (all support all 10 languages including English and Russian):
   - Male: **`Ryan`** *(clear dynamic narrator, recommended default)*, **`Aiden`** *(warm bright tone)*, **`Uncle_Fu`** *(mature deep timbre)*, **`Dylan`**, **`Eric`**.
   - Female: **`Vivian`** *(bright youthful voice)*, **`Serena`** *(warm gentle voice)*, **`Ono_Anna`**, **`Sohee`**.
4. Enter a style prompt in **Reading style (`instruct`)** (e.g., `Calm, steady audiobook narrator voice`). In **Professional mode (LLM)**, FBC GUI dynamically adapts `instruct` per segment (whisper, tense, ironic, etc.).

##### 3. Step-by-Step Voice Cloning with Qwen3-TTS (`Base`)
1. **Prepare a clean 6–12s voice sample** without music or reverb (see [Step 4](#step-4-voice-cloning--reference-voices-manager-clones) below for recording tips).
2. Open **Clones...** → **+ Add WAV/MP3...** — FBC GUI automatically normalizes the clip to **24 kHz mono WAV**.
3. Enter the **exact verbatim transcript** with punctuation in **Exact transcript (`ref_text`)** and click **Save Text**. *Providing accurate `ref_text` dramatically improves voice similarity and pronunciation in Qwen3-TTS Base.*
4. Click **Use Profile**, close the dialog, and **switch “TTS model” to a Base checkpoint**:
   - **macOS (MLX):** **`mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit`** *(or `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16` for maximum fidelity, or `mlx-community/Qwen3-TTS-12Hz-0.6B-Base-4bit` for lower RAM usage)*.
   - **Docker + NVIDIA CUDA:** update `TTS_MODEL=Qwen/Qwen3-TTS-12Hz-1.7B-Base` in `docker-compose.yml`, run `docker compose up -d`, and set **TTS model** to `Qwen/Qwen3-TTS-12Hz-1.7B-Base`.
5. Open **Clones...** again and click **Test TTS (1 sentence)** — FBC GUI passes the local WAV path and `ref_text` to `mlx_audio.server` and plays back the cloned test sentence.
   - *Note:* the first request with a `Base` checkpoint on MLX takes ~1–2 minutes while `mlx_audio.server` downloads the weights (~2.1 GB); subsequent requests are fast.
   - *Switching back to built-in speakers:* simply change **TTS model** back to `mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit` — even if a clone profile remains selected, FBC GUI automatically ignores it for `CustomVoice` so built-in voices work cleanly without errors.

##### 4. Multi-Voice Dialogues with Qwen3-TTS (Professional Mode)
In **Export as Audiobook (.m4b)...** with **Professional mode (LLM)** checked, click **Script...**:
- With **`CustomVoice`**: assign built-in speakers per role (e.g., narrator `Ryan`, female dialogue `Serena` or `Vivian`, male dialogue `Aiden` or `Uncle_Fu`).
- With **`Base`**: create 2–3 voice profiles in **Clones...** (e.g., narrator + male/female voices) and assign them in the role profile dropdowns inside **Script...** — each dialogue line is synthesized with its own cloned voice.

##### 5. Russian Stress Marks (`RUAccent`) & Stress-Tuned Qwen3-TTS Models (`ru-stress-cf`)
Unlike `f5_tts_russian/server.py`, external Qwen3-TTS servers (`mlx_audio.server`, Docker `qwen3-tts-openai-fastapi`) do **not** run `RUAccent` server-side — for Qwen3-TTS it runs **client-side inside FBC GUI**:
1. **Install `ruaccent` in FBC GUI's Python environment** *(when running from source / CLI; if not installed, FBC GUI safely skips it without errors)*:
   ```bash
   # Inside the FBC GUI repo folder:
   .venv/bin/pip install ruaccent
   # (or: uv pip install --python .venv/bin/python ruaccent)
   ```
2. Enable **Russian text normalization** and **RUAccent stress marks (if installed)** in **Settings → AI & Plugins → AUDIOBOOK NARRATION**.
3. FBC GUI runs `RUAccent` and automatically converts its `+` marks (`зам+ок`) into Unicode combining acute **`U+0301`** (`замо́к`) for Qwen3-TTS (preserving LLM homograph accents from Professional mode).

**Stress-tuned Qwen3-TTS models (`ru-stress-cf`):**
Official `Qwen/Qwen3-TTS-*` and `mlx-community/Qwen3-TTS-*` checkpoints were trained without stress marks — they follow `U+0301` only ~17–31% of the time on non-dictionary/disputed words (and full-text stress marks can make stock models sound robotic). Community **stress-tuned `Base` checkpoints (`ru-stress-cf`)** (LoRA fine-tunes of `Qwen3-TTS-12Hz-1.7B-Base` trained on Russian LibriSpeech + `RUAccent` `U+0301` labels with counterfactual stress loss, Apache-2.0) follow `U+0301` reliably:

| Qwen3-TTS Model | Dictionary Stress (`U+0301`) | Non-Dictionary / Shifted Stress | Homographs (`за́мок`/`замо́к`) | Platform & Model ID in FBC GUI |
| :--- | :---: | :---: | :---: | :--- |
| Stock `Qwen3-TTS-12Hz-1.7B-Base` | ~65% | ~17% | inconsistent | `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit` / `Qwen/Qwen3-TTS-12Hz-1.7B-Base` |
| **`ru-stress-cf` (MLX 4-bit)** | **100%** | **96%** | **98–100%** | **`3Xj90Ibl4U/qwen3-tts-12hz-1.7b-ru-stress-cf-mlx4`** *(macOS Apple Silicon, `mlx_audio.server`)* |
| **`ru-stress-cf` (PyTorch merged)** | **100%** | **96%** | **98–100%** | **`siriusfreak/qwen3-tts-12hz-1.7b-ru-stress-cf`** *(or mirror `shib79/qwen3-tts-12hz-1.7b-ru-stress-cf`, Docker CUDA)* |

**Using a stress-tuned model in FBC GUI:**
- Because `ru-stress-cf` is fine-tuned from **`Base`**, it operates in **voice cloning mode** — select a profile in **Clones...** (6–12s WAV + exact `ref_text`).
- **macOS (MLX):** enter `3Xj90Ibl4U/qwen3-tts-12hz-1.7b-ru-stress-cf-mlx4` in **TTS model** *(optional pre-download: `uvx --from huggingface_hub hf download 3Xj90Ibl4U/qwen3-tts-12hz-1.7b-ru-stress-cf-mlx4`)*, install `ruaccent` in FBC GUI's `.venv`, and enable **RUAccent stress marks** — FBC GUI automatically passes the local WAV path and `U+0301`-accented text.
- **Docker + NVIDIA CUDA:** set `TTS_MODEL=siriusfreak/qwen3-tts-12hz-1.7b-ru-stress-cf` (or `shib79/qwen3-tts-12hz-1.7b-ru-stress-cf`) in `docker-compose.yml` and in **TTS model**, restart with `docker compose up -d`, and enable **RUAccent stress marks**.
- *If staying on stock `CustomVoice` / `Base` without `ru-stress-cf`:* keep `RUAccent` off and use **Professional mode (LLM)** for targeted homograph stress, or use **F5-TTS Russian** + `RUAccent`.

#### Detailed Setup: F5-TTS Russian (Where to Download & How to Run on Port `7860`)

The Russian **F5-TTS** checkpoint is hosted on Hugging Face at **`https://huggingface.co/Misha24-10/F5-TTS_RUSSIAN`**.

1. **Create a folder and isolated Python environment** *(`ruaccent` is optional, but strongly recommended for accurate Russian stress marks in `F5TTS_v1_Base_v2`; if omitted, `server.py` still runs normally without errors)*:
   ```bash
   mkdir -p ~/fbc-tts-servers/f5_tts_russian && cd ~/fbc-tts-servers/f5_tts_russian
   uv venv .venv
   uv pip install --python .venv/bin/python f5-tts fastapi uvicorn soundfile huggingface_hub ruaccent
   ```
   *(Without `uv`, use `python3 -m venv .venv` and `.venv/bin/pip install f5-tts fastapi uvicorn soundfile huggingface_hub ruaccent`.)*

2. **Download the 2 required files from Hugging Face** (the shared `vocab.txt` + the `F5TTS_v1_Base_v2` weights):
   - **Via browser:** open `https://huggingface.co/Misha24-10/F5-TTS_RUSSIAN/tree/main` and download:
     1. `F5TTS_v1_Base/vocab.txt` *(~14 KB)*
     2. `F5TTS_v1_Base_v2/model_last_inference.safetensors` *(or `F5TTS_v1_Base_v2/model_last.pt`)*
     into a `models/` subfolder.
   - **Or directly via `curl`:**
     ```bash
     mkdir -p models
     curl -L -o models/vocab.txt \
       https://huggingface.co/Misha24-10/F5-TTS_RUSSIAN/resolve/main/F5TTS_v1_Base/vocab.txt
     curl -L -o models/model_last_inference.safetensors \
       https://huggingface.co/Misha24-10/F5-TTS_RUSSIAN/resolve/main/F5TTS_v1_Base_v2/model_last_inference.safetensors
     ```
   - **Or via `hf` CLI:**
     ```bash
     .venv/bin/hf download Misha24-10/F5-TTS_RUSSIAN F5TTS_v1_Base/vocab.txt --local-dir models
     .venv/bin/hf download Misha24-10/F5-TTS_RUSSIAN F5TTS_v1_Base_v2/model_last_inference.safetensors --local-dir models
     ```

3. **Create `server.py` and start the server on port `7860`:**
   FBC GUI communicates using the standard OpenAI TTS API (`GET /v1/models` for health checks and `POST /v1/audio/speech` with `input`, base64 `ref_audio`, and `ref_text`). Save this self-contained `server.py` inside `~/fbc-tts-servers/f5_tts_russian` (next to `models/`):

   ```python
   import base64, io, os, re, tempfile
   from pathlib import Path
   import soundfile as sf
   from fastapi import FastAPI, HTTPException
   from fastapi.responses import Response
   from pydantic import BaseModel
   from f5_tts.api import F5TTS

   def _find(pattern: str) -> str:
       found = sorted(Path("models").rglob(pattern))
       if not found:
           raise FileNotFoundError(f"{pattern} not found inside models/")
       return str(found[0])

   app = FastAPI()
   tts = F5TTS(
       model="F5TTS_v1_Base",
       ckpt_file=_find("*.safetensors"),
       vocab_file=_find("vocab.txt"),
   )

   # Optional RUAccent: if not installed in .venv, the server runs normally without it
   accentizer = None
   try:
       from ruaccent import RUAccent
       accentizer = RUAccent()
       accentizer.load(omograph_model_size="turbo3.1", use_dictionary=True, tiny_mode=False)
   except Exception:
       accentizer = None

   _STRESSED_WORD_RE = re.compile(r"[А-Яа-яЁё]*\+[А-Яа-яЁё+]*")

   def _accentize(text: str, enabled: bool) -> str:
       clean = (text or "").strip()
       if not clean or not enabled or accentizer is None:
           return clean
       protected = []
       def _shield(m):
           tok = f"XACC{len(protected)}X"
           protected.append((tok, m.group(0)))
           return tok
       shielded = _STRESSED_WORD_RE.sub(_shield, clean)
       try:
           out = str(accentizer.process_all(shielded) or shielded)
       except Exception:
           return clean
       for tok, orig in protected:
           out = out.replace(tok, orig, 1)
       return out

   class SpeechReq(BaseModel):
       input: str
       voice: str = "default"
       speed: float = 1.0
       ref_audio: str = ""
       ref_text: str = ""
       ruaccent: bool = False

   @app.get("/v1/models")
   def list_models():
       return {"data": [{"id": "F5TTS_v1_Base_v2", "ruaccent": accentizer is not None}]}

   def _pad(text: str) -> str:
       clean = (text or "").strip()
       if not clean:
           return ""
       if clean[-1] not in ".!?…":
           clean += "."
       return clean + " "

   @app.post("/v1/audio/speech")
   def speech(req: SpeechReq):
       if not req.ref_audio:
           raise HTTPException(400, "Select a voice profile in FBC GUI (Clones...)")
       tmp_path = ""
       try:
           with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
               tf.write(base64.b64decode(req.ref_audio))
               tmp_path = tf.name
           wav, sr, _ = tts.infer(
               ref_file=tmp_path,
               ref_text=_pad(_accentize(req.ref_text, req.ruaccent)),
               gen_text=_pad(_accentize(req.input, req.ruaccent)),
               speed=req.speed,
               cross_fade_duration=0.15,
               nfe_step=32,
               remove_silence=False,
           )
           buf = io.BytesIO()
           sf.write(buf, wav, sr, format="WAV")
           return Response(content=buf.getvalue(), media_type="audio/wav")
       finally:
           if tmp_path and os.path.exists(tmp_path):
               os.unlink(tmp_path)
   ```

   Start the server from that folder:
   ```bash
   .venv/bin/uvicorn server:app --host 127.0.0.1 --port 7860
   ```
   *(On Windows: `.venv\Scripts\uvicorn server:app --host 127.0.0.1 --port 7860`.)*

   Verify it responds:
   ```bash
   curl http://localhost:7860/v1/models
   ```
   You should see `{"data":[{"id":"F5TTS_v1_Base_v2","ruaccent":true}]}` (`"ruaccent":false` when `ruaccent` is not installed). *(Alternatively, you can use community wrappers such as `https://github.com/matthewhand/openai-f5-tts` or `https://github.com/asaddi/f5-tts-serve`.)*

4. **Connect in FBC GUI:**
   - In **Settings → AI & Plugins → AUDIOBOOK NARRATION**, choose **`F5-TTS Russian (Local)`** with URL `http://localhost:7860`.
   - Click **Clones...**, import a clean **10–11.5s** voice clip (strictly **≤ 12s**), and enter the exact spoken transcript in **`ref_text`** (see Step 4 below).
   - Enable **RUAccent stress marks (if installed)** (FBC GUI sends `ruaccent: true` to `f5_tts_russian`, which runs `RUAccent` on both the book text and `ref_text` while preserving LLM homograph stress marks from Professional mode), then click **Test**.

### Step 4. Voice Cloning — “Reference Voices Manager” (`Clones...`)

> **Important for F5-TTS Russian:** F5-TTS has **no built-in preset voices** — it works **only** in zero-shot voice cloning mode. You **must** record/import a reference voice clip (**10–11.5s**, strictly **≤ 12s**) and select a profile in **Clones...** before narrating (otherwise the server returns `HTTP 400`). For **Qwen3-TTS**, **Chatterbox Multilingual**, and **XTTS v2**, voice cloning is optional.

#### Recommended Russian Calibration Script (10–11.5 seconds)
Read this sentence in a calm, unhurried audiobook voice in a quiet room (15–20 cm from the mic, no music/reverb, with **~0.5–1s of quiet tail at the end**):

> **Тёплым осенним вечером лёгкий ветер шуршал жёлтой листвой, а в тишине старого сада мерцали фонари, обещая спокойный и долгий рассказ.**

> **Why recordings must stay ≤ 12 seconds (and how to prevent clipped word endings):** F5-TTS automatically trims reference audio longer than **12 seconds** while keeping the full `ref_text`, skewing its speaking-rate estimate and causing clipped word endings. If endings sound cut off, check that: (1) your clip is **≤ 12s** with **~0.5–1s of silence at the end**, (2) `ref_text` matches verbatim, and (3) `server.py` uses `_pad(...)` (terminal punctuation + trailing space) and `remove_silence=False`.

1. **Prepare a reference clip:** record the script above (or trim a clean **8–12 second** narrator clip in `.wav`, `.mp3`, `.m4a`, `.flac`, `.ogg`, or `.aiff`).
2. Open **Settings → AI & Plugins → AUDIOBOOK NARRATION** (or **Export as Audiobook (.m4b)...**) and click **Clones...**.
3. Click **+ Add WAV/MP3...** and select your audio file — FBC GUI automatically converts it via `ffmpeg` to a clean **24 kHz mono WAV** stored in `tts_voices/clones/`.
4. Enter the exact spoken words with punctuation in **Exact transcript (`ref_text`)** (required for **F5-TTS** and **Qwen3-TTS Base**).
5. Click **Save Text**, then test before narrating a whole book:
   - **Play Sample** — plays your normalized reference recording.
   - **Test TTS (1 sentence)** — synthesizes a single test sentence via your running TTS server using the cloned voice and plays it immediately.
6. Click **Use Profile** (or **Disable Cloning** anytime to revert to standard server voices).

### Step 5. Fine-Tuning Speech Quality, Stress Marks & Resume Cache

Under **AUDIOBOOK NARRATION (TTS → M4B)** you can tune:

- **Text preparation mode (“Standard” / “Professional (LLM)”):**
  - **Standard** — fast baseline normalization and sentence splitting without LLM calls.
  - **Professional (LLM)** — multi-stage preparation pipeline powered by your configured LLM (Ollama, LM Studio, OpenAI, OpenRouter, or Gemini; cached in `ai_cache.sqlite`):
    1. Preserves FB2 structure (headings, epigraphs, poetry, dialogues, scene breaks).
    2. Runs targeted JSON LLM direction (never rewriting the author's prose, guarded by a strict text-preservation validator): spells out numbers/dates/units in grammatical context, disambiguates homographs, and assigns per-block emotion (`calm`, `tense`, `whisper`, `angry`, `sad`, `ironic`, `excited`), pacing, and pauses.
    3. Adapts prosody to your TTS engine: dynamic per-segment `instruct` for **Qwen3-TTS**, `exaggeration`/`cfg_weight` modulation for **Chatterbox**, `+` stress notation for **Silero**, variable structural pauses, and smooth chapter micro-fade.
    4. **Multi-Voice Dialogue Cast & Script Editor (“Script...”):** when Professional mode is enabled in the Audiobook dialog, click **Script...** to assign separate voices or voice clones for male (`male`) and female (`female`) dialogue lines, analyze any chapter via LLM up front, and manually tweak roles, emotions, pacing, pauses, or tricky stress marks before audio synthesis starts.
  - Toggle per book via **Professional mode (LLM)** in the Audiobook dialog (or pass `--pro` to `fbc_cli.py tts`).

- **Reading style (`Qwen3-TTS instruct`)** *(shown for Qwen3-TTS)*: natural-language style prompt, e.g. `Calm, steady audiobook narrator voice` or `Warm storytelling tone with gentle pacing`.
- **Emotion & pace (`Chatterbox`)** *(shown for Chatterbox)*:
  - **Emotion (`exaggeration`):** `0.35–0.50` for balanced book narration, `0.60–0.80` for more expressive delivery.
  - **CFG (`cfg_weight`):** `0.40–0.50` for natural pacing (lower to `0.30` if delivery feels too fast).
- **Russian text normalization** *(enabled by default)*: expands Russian abbreviations, converts Roman chapter numerals (`Глава XIV` → `Глава 14`), and strips decorative dividers (`* * *`).
- **RUAccent stress marks (optional):** for **F5-TTS Russian**, install `ruaccent` inside the TTS server `.venv` (`uv pip install --python .venv/bin/python ruaccent` — `server.py` applies it to both book text and `ref_text` and degrades gracefully if absent). For **Qwen3-TTS**, **Silero**, and **XTTS v2**, install `ruaccent` in FBC GUI's Python environment (`.venv/bin/pip install ruaccent`) and enable **RUAccent stress marks (if installed)** in Settings — FBC GUI automatically converts `+` marks to `U+0301` (`замо́к`) for `Qwen3-TTS`/`XTTS v2` and keeps `+` notation for `Silero`.
- **Loudness normalization (`loudnorm`)** *(enabled by default)*: normalizes the final `.m4b` to **EBU R128 (`-16 LUFS`)** with natural pauses between chunks.
- **Resumable narration (chapter cache)** *(enabled by default)*: caches each completed chapter WAV in `.fbc_tts_cache/`. If you stop a long novel midway or restart your TTS server, the next run skips already-completed chapters and resumes cleanly, then cleans up the cache upon completion.

### Step 6. Export an Audiobook in FBC GUI

1. Add a book to the **Converter** queue.
2. Right-click it → **Export as Audiobook (.m4b)...**.
3. Adjust **TTS engine**, **Voice** (or click **Voices...** / **Clones...**), **Speed** (`0.5×–2.0×`), and **Bitrate** (`64k` is optimal for speech).
4. Keep **Resume from last completed chapter** and **Generate a Cover Studio cover when the book has no cover** checked.
5. Select chapters (click **Clear All** and check Chapter 1 for a quick test).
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

# Narrate chapters 1–5 via local Qwen3-TTS in Professional mode (LLM text prep & prosody):
python3 fbc_cli.py tts book.fb2 \
  --out book.m4b \
  --engine qwen3_tts \
  --voice Ryan \
  --pro \
  --chapters 1-5

# Narrate an English book via native Ollama TTS (phonon / lfm3-audio):
python3 fbc_cli.py tts book.fb2 \
  --out book.m4b \
  --engine ollama_tts \
  --model phonon \
  --voice Zoey \
  --chapters 1-3

# Narrate via Chatterbox Multilingual or F5-TTS Russian:
python3 fbc_cli.py tts book.fb2 \
  --out book.m4b \
  --engine chatterbox \
  --chapters 1,2

# Narrate specific chapters via Edge-TTS:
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
| **Cannot connect to `http://localhost:...`** | Local server is not running, or local endpoints are disabled. | 1. Make sure Ollama / LM Studio / ComfyUI / TTS server is running.<br>2. Verify **Local AI endpoints** is enabled in **Settings → AI & Plugins**. |
| **Ollama connects, but reports `model not found`** | Model name typo or model hasn't been pulled yet. | Run `ollama list` in Terminal and paste the exact name (e.g., `qwen2.5:7b`) into **LLM model**. |
| **Automatic1111 / Forge fails test (404 / Connection refused)** | WebUI was launched without the API flag. | Restart Automatic1111 / Forge with `--api` (see Section 5). |
| **Cloud API returns `401 Unauthorized` or `403`** | Invalid API key or billing/quota limit reached. | Re-check the key in **API key** (no trailing spaces) and confirm active quota/billing on OpenAI / OpenRouter / Google AI Studio. |
| **`ffmpeg was not found on your system` when exporting `.m4b`** | `ffmpeg` is not installed or not in `PATH`. | Install via `brew install ffmpeg` (macOS), `winget install Gyan.FFmpeg` (Windows), or `sudo apt install ffmpeg` (Linux), then restart FBC GUI. |
| **Piper voice downloaded, but synthesis fails** | `piper` binary is not installed or `.onnx.json` is missing. | Run `pip install piper-tts` and download/apply the voice through **Voices & Servers Manager...** (downloads both files and sets the path automatically). |
| **Cloned voice in F5-TTS / Qwen3-TTS has artifacts** | Mismatched `ref_text` or noisy/long reference clip. | Use a clean **6–12s** recording with no music/reverb, verify the exact `ref_text` in **Clones...**, and check with **Test TTS (1 sentence)**. |
| **Qwen3-TTS ignores my voice clone and speaks with `Ryan`** | *TTS model* is set to a `CustomVoice` checkpoint instead of `Base`. | Switch *TTS model* to **`mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit`** (MLX) or **`Qwen/Qwen3-TTS-12Hz-1.7B-Base`** (CUDA Docker) for voice cloning. |
| **`Reference audio file not found` error in `mlx_audio.server`** | Older FBC GUI build sent base64 `ref_audio` instead of a local file path. | Update to **FBC GUI v2.18 build 304+** — FBC GUI now passes the local WAV path for MLX `Base` models and automatically skips clone profiles on `CustomVoice`. |
| **Incorrect Russian word stress** | Neural model mispronounces rare words or homographs. | Install `pip install ruaccent` and enable **RUAccent stress marks (if installed)** in TTS settings. |
| **Long audiobook narration stopped midway** | User cancellation or TTS server restart. | Re-run narration with **Resume from last completed chapter (chapter cache)** enabled — finished chapters are reused automatically. |
| **Cover Studio keeps showing a previous background** | Cached result in `ai_cache.sqlite` matched the same prompt & style. | Adjust the prompt/style or click **Clear Cache** in **Settings → AI & Plugins**. |
| **ComfyUI reports a missing checkpoint (`Value not in list`)** | Configured checkpoint is not installed or `models/checkpoints/` is empty. | Place a `.safetensors` checkpoint in `models/checkpoints/`, then click **Models...** in **Settings → AI & Plugins → Image Generation** to select it (or leave blank for auto-selection). |
| **ComfyUI timed out waiting for rendered image** | Cold-loading a large checkpoint and sampling took longer than the wait limit. | Increase **Render timeout (sec)** in **Settings → AI & Plugins → Image Generation** (default 600 s), or set `0` to disable the total cap and use an idle timeout that automatically extends as ComfyUI reports progress steps. |
