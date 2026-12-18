<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/readme-header-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/readme-header-light.webp">
  <img alt="Versto (formerly FBC GUI) — Craft e-books built for E-Ink" src="https://pashka.eu/fbc_gui/assets/images/readme-header-dark.webp" width="900">
</picture>

<br>

**Versto (formerly FBC GUI) — Craft e-books built for E-Ink.**  
*Lightweight Calibre alternative without library duplication — cross-platform E-Book, Comic/Manga, E-Reader & Offline Audiobook Studio for macOS, Windows & Linux CLI*

*Native **Kobo DB**, **Kindle MTP/USB**, **reMarkable (USB/SSH/Cloud)** & **KOReader (KOSync + OPDS 1.2)** hub with **two-way progress/highlights sync & Obsidian export** • **Comic & Manga Studio** (`CBZ`/`CBR`/`PDF` → Fixed-Layout EPUB/KEPUB/PDF, Live Preview, Spreads, Webtoon & Kaleido 3) • **Multi-format converter** (`EPUB`, `PDF`, `AZW3/MOBI`, `DOCX`, `MD`, `TXT`, `FB2/FB3` → 10 formats via [`fb2cng`](https://github.com/rupor-github/fb2cng)) • **Web-to-Ebook article & digest clipper** • **Local TTS → `.m4b` audiobooks (9 engines)** & optional spoiler-free AI X-Ray / Cover Studio*

<p>
  <a href="https://versto.pashka.eu"><img src="https://img.shields.io/badge/Website-versto.pashka.eu-0ea5e9?style=for-the-badge&logo=safari&logoColor=white" alt="Website"></a>
  <a href="https://github.com/PDykun/versto/releases"><img src="https://img.shields.io/github/v/release/PDykun/versto?style=for-the-badge&color=22c55e" alt="GitHub Release"></a>
  <a href="https://github.com/PDykun/versto/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/PDykun/versto/tests.yml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=Unit%20Tests" alt="Unit Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue?style=for-the-badge" alt="License: GPL v3"></a>
</p>

<p>
  <a href="https://github.com/PDykun/versto/releases"><img src="https://img.shields.io/badge/macOS-Apple%20Silicon%20%26%20Intel-111827?style=flat-square&logo=apple" alt="macOS"></a>
  <a href="https://github.com/PDykun/versto/releases"><img src="https://img.shields.io/badge/Windows-x64%20%26%20ARM64-0078D6?style=flat-square&logo=windows" alt="Windows"></a>
  <a href="#running-from-source"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python"></a>
  <a href="#detailed-reference"><img src="https://img.shields.io/badge/UI-PyQt6-41CD52?style=flat-square&logo=qt&logoColor=white" alt="PyQt6"></a>
</p>

[Official Website](https://versto.pashka.eu) •
[Download Installers](https://github.com/PDykun/versto/releases) •
[User Guide (EN)](docs/USER_GUIDE_EN.md) •
[Руководство (RU)](docs/USER_GUIDE_RU.md) •
[AI Guide (EN)](docs/AI_GUIDE_EN.md) •
[AI-гид (RU)](docs/AI_GUIDE_RU.md) •
[Release Notes](docs/README.md) •
[Screenshots](#screenshots) •
[Why Versto?](#why-versto) •
[Key Features](#key-features) •
[Comics (`CBZ`/`CBR`/`PDF`)](#-comic-books--manga-studio-cbz-cbr--pdf) •
[How It Works](#how-it-works) •
[Running from Source](#running-from-source) •
[License](#license--third-party-notices)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-light-en.webp">
  <img alt="Versto — Converter & Metadata Studio" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-dark-en.webp" width="900">
</picture>

</div>

---

**Versto** *(formerly **FBC GUI**)* started as a visual studio for [`fb2cng`](https://github.com/rupor-github/fb2cng) and has grown into a fast, native desktop suite (**macOS Apple Silicon & Intel**, **Windows x64 & ARM64**) plus a **Qt-free Linux Headless CLI (`fbc_cli.py`)** for managing e-books, comics, manga, web articles, audiobooks, and e-readers — **without duplicating your library into a proprietary database folder**.

- **Zero Library Duplication & Two UI Modes:** Point Versto at your existing folders of `EPUB`, `CBZ`/`CBR`, `PDF`, `AZW3`/`MOBI`, `DOCX`, `Markdown`, `TXT`, or `FB2`/`FB3` files — or connect `OPDS` / `INPX` catalogs. A **3-step First-Run Setup Wizard** gets you started in seconds, with a clean **Basic** mode for everyday reading and a full **Studio** mode for power workflows.
- **Native Kobo, Kindle MTP, reMarkable & KOReader Hub:** Plug in a reader and the **Reader** tab appears automatically. Native **Kindle MTP** (Windows WPD / macOS `libmtp`, no external `s2k`), **Kobo `KoboReader.sqlite`** series & shelves on the *first* plug-in, **reMarkable** (USB Web / SSH / Cloud), **WebDAV / SFTP**, built-in **Wi-Fi / QR + OPDS 1.2 + KOReader KOSync** server, **Pull Progress & Highlights** two-way sync, and **Obsidian / Markdown** quotes export.
- **Offline Comic/Manga, Web-to-Ebook & `.m4b` Audiobook Studio:** Built-in **Comic Preview Studio** (Before/After E Ink preview, double-spread splitting/merging, smart vertical webtoon slicing, Kaleido 3 color anti-moiré, Manga RTL, Omnibus merger), **Web-to-Ebook** single-article and multi-URL digest clipper, **Visual CSS & Cover Studio**, and **local TTS → `.m4b` audiobooks** across 9 engines with voice cloning.

> [!TIP]
> **Official project website, screenshots & full visual guide (EN / RU):** **[https://versto.pashka.eu](https://versto.pashka.eu)**

---

## Screenshots

*Screenshots showcase Versto's Modern Dark / Modern Light themes and automatically adapt to your GitHub color scheme.*

### Unified Library: Local Folders (Books & Comics), OPDS, INPX, LitRes & Author.Today
*Collapsible source rail, books + comics filter, reading tracker, custom shelves, `'✓ On reader'` badges & OPDS / Wi-Fi button*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-local-libraries-v219-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-local-libraries-v219-light-en.webp">
  <img alt="Versto — Local Folders, OPDS, INPX, LitRes & Author.Today Library" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-local-libraries-v219-dark-en.webp" width="850">
</picture>

### Comic Books & Manga Studio (`CBZ`, `CBR` & `PDF`)
*Native `.cbz`/`.cbr`/`.pdf` queue, Fixed-Layout EPUB/KEPUB & PDF conversion, Live Comic Preview, E Ink & Kaleido 3 optimization, Manga RTL, `ComicInfo.xml` write-back & Comic Omnibus*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-comics-v219-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-comics-v219-light-en.webp">
  <img alt="Versto — Comic Books & Manga Studio (CBZ / CBR / PDF)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-comics-v219-dark-en.webp" width="850">
</picture>

### Online Cover & Metadata Lookup (9 Providers: Books, Comics & Manga)
*Open Library, Google Books, OPDS, MangaDex, AniList, ComicVine, Metron (+ FantLab & LitRes) with side-by-side comparison & cover gallery*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-online-lookup-v219-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-online-lookup-v219-light-en.webp">
  <img alt="Versto — Online Cover & Metadata Lookup (9 Providers)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-online-lookup-v219-dark-en.webp" width="850">
</picture>

### Built-in Wi-Fi / QR Web Shelf, Mini-OPDS 1.2 & KOReader KOSync Server
*Zero-Docker wireless sharing & two-way KOReader progress sync for PocketBook, KyBook, Moon+ Reader & mobile browsers*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-light-en.webp">
  <img alt="Versto — Built-in Wi-Fi / QR & Mini-OPDS 1.2 Server" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-dark-en.webp" width="850">
</picture>

### Dynamic Reader Tab (MTP, USB & reMarkable SSH)
*Automatic device tab on plug-in, storage usage bar, Pull Progress & Highlights sync, copy saving, sidecar-safe deletion & `'On reader'` highlighting*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-light-en.webp">
  <img alt="Versto — Dynamic Reader Tab (Kindle Scribe MTP)" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-dark-en.webp" width="850">
</picture>

### Book Inspector: Spam Cleaner, Typography Corrector & Interactive TOC Editor
*Remove ads and author notes, fix OCR line breaks & typography, and edit chapter trees non-destructively*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-light-en.webp">
  <img alt="Versto — Book Inspector, Cleaner, Typography & TOC Editor" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-dark-en.webp" width="850">
</picture>

### Local TTS → `.m4b` Audiobooks & Spoiler-Free X-Ray / Word Wise
*9 TTS engines with voice cloning & Docker wizard; spoiler-free chapter-by-chapter X-Ray & Kindle `.asc` export*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-light-en.webp">
  <img alt="Versto — Local TTS Audiobook Export (.m4b)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-dark-en.webp" width="850">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-light-en.webp">
  <img alt="Versto — Spoiler-Free X-Ray Glossary & Word Wise" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-light-en.webp" width="850">
</picture>

### Cover Studio (6 Templates, AI Backgrounds & E Ink Contrast Guard)
*Offline typographic templates + optional AI background art (ComfyUI live WebSocket progress / Flux / A1111 / OpenAI) with live E Ink simulation*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-light-en.webp">
  <img alt="Versto — Cover Studio with AI Backgrounds & E Ink Simulation" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp" width="850">
</picture>

### Styles Studio (Split View) & Fullscreen Two-Page Book Preview
*Live CSS editor + preview Split View, base font size (`8pt–24pt`), display-aware E Ink palettes & fullscreen two-page spread with E Ink toggle*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-light-en.webp">
  <img alt="Versto — Visual CSS & E Ink Styles Studio" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp" width="850">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-light-en.webp">
  <img alt="Versto — Live Two-Page Book Preview" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp" width="850">
</picture>

### Redesigned Settings (8 Categories, Live Search & Modular `AI & Plugins`)
*10 output formats, visual template builders, Watch Folders, native delivery transports & independent per-service AI/TTS toggles*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-light-en.webp">
  <img alt="Versto — Redesigned 8-Category Settings" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp" width="850">
</picture>

*More interactive dark/light comparisons (including the **Golden** theme and all feature cards) are available on [versto.pashka.eu](https://versto.pashka.eu).*

---

## Why Versto?

Most e-reader owners end up stitching together 4–5 separate tools: **Calibre** (which copies every book into its own folder structure), **KCC** for manga, **Kepubify** for Kobo, **Readwise / manual scripts** for highlights, **Audiblez** for audiobooks, and separate utilities for Kindle MTP or reMarkable SSH. Versto replaces that entire toolchain with one fast native app that leaves your folder structure intact:

- **vs. [Calibre](https://calibre-ebook.com/):** Calibre is a great universal database, but it duplicates every book into its own managed folder, requires plugins + Amazon Kindle Previewer 3 for KFX, and lacks a live Before/After Comic Preview Studio (spreads, webtoon slicing, Kaleido 3 anti-moiré), built-in KOSync server, Obsidian highlights export, display-aware E Ink palettes, spoiler-free LLM X-Ray, or local TTS → `.m4b` audiobook export.
- **vs. Single-Purpose Tools ([KCC](https://github.com/ciromattia/kcc), [Kepubify](https://pgaskin.net/kepubify/), [Sigil](https://sigil-ebook.com/), [Audiblez](https://github.com/santinic/audiblez)):** Each solves one slice of the workflow (comics, EPUB→KEPUB, EPUB code editing, or Kokoro-only TTS) without a unified reader hub, library tracker, web article clipper, or multi-format pipeline.
- **vs. INPX Catalogers ([freeLib](https://github.com/petrovvlad/freeLib) / [freeLib-Web](https://github.com/Kwull/freeLib-Web), [MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib)):** Great for browsing INPX archives, but they don't provide a modern comic/manga studio, PDF input, native Kindle MTP / Kobo DB / reMarkable SSH / KOSync / Obsidian sync, visual CSS/E Ink studio, Cover Studio, AI X-Ray, or `.m4b` audiobooks.

| Capability | **Versto** | [Calibre](https://calibre-ebook.com/) | [KCC](https://github.com/ciromattia/kcc) / [Kepubify](https://pgaskin.net/kepubify/) / [Audiblez](https://github.com/santinic/audiblez) | [freeLib](https://github.com/petrovvlad/freeLib) / [MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib) |
| :--- | :---: | :---: | :---: | :---: |
| **Works directly on your folders** (no forced library duplication) | ✅ Native local folders | ❌ Copies into own DB | ✅ Files/CLI | ✅ INPX only |
| **Multi-format input** (`EPUB`, `CBZ/CBR`, `PDF` comics & text, `AZW3/MOBI`, `DOCX`, `MD`, `TXT`, `FB2/FB3`) | ✅ All 11+ formats | ✅ Broad support | ⚠️ Single format each | ⚠️ FB2 / EPUB catalog |
| **Comic & Manga Studio** (Live Preview, spreads, webtoon slicing, Kaleido 3 anti-moiré, RTL, Omnibus, 4 comic APIs) | ✅ Built-in studio | ⚠️ Basic convert | ✅ KCC (no preview/metadata/sync) | ❌ None |
| **Native e-reader delivery** (Kindle MTP, Kobo DB 1st-plug series/shelves, reMarkable USB/SSH/Cloud, WebDAV, SFTP, KOReader) | ✅ All 8 transports | ✅ USB/MTP + plugins | ❌ None | ⚠️ Folder / email |
| **Two-way progress & highlights pull** (Kobo, Kindle MTP/USB, KOReader KOSync, reMarkable SSH) + **Obsidian export** | ✅ Built-in + KOSync | ⚠️ Plugins only | ❌ None | ❌ None |
| **Web-to-Ebook clipper** (single articles & multi-URL digests with collage covers & URL Library) | ✅ Built-in | ⚠️ News recipes | ❌ None | ❌ None |
| **Local TTS → `.m4b` audiobooks** (chapters, 9 engines, voice cloning, Docker wizard) | ✅ 9 engines + M4B | ❌ Read Aloud only | ⚠️ Audiblez (EPUB, Kokoro only) | ❌ None |
| **Visual CSS studio, E Ink palettes, 2-page live preview & Cover Studio (6 templates + AI)** | ✅ WKWebView / WebView2 | ⚠️ Raw CSS / plugins | ❌ None | ❌ None |
| **Book Spam Cleaner, OCR Typography Corrector & Interactive TOC Editor** | ✅ Built-in + batch | ⚠️ Manual editor | ❌ None | ❌ None |
| **Built-in Wi-Fi / QR Web Shelf, Mini-OPDS 1.2 + OpenSearch & KOSync** (runs in tray, zero Docker) | ✅ All-in-one | ✅ Content Server | ❌ None | ⚠️ OPDS (freeLib) |
| **Native KFX/AZW8, KEPUB, AZW3, EPUB3, PDF** (no Kindle Previewer 3) | ✅ 10 output formats | ⚠️ KFX needs Previewer 3 | ⚠️ KEPUB / MOBI | ⚠️ No KFX |
| **Spoiler-free AI X-Ray Glossary & Word Wise** (+ native Kindle `.asc`) | ✅ LLM / offline | ⚠️ Legacy plugins | ❌ None | ❌ None |
| **Basic / Studio UI modes, 3-step Wizard & Qt-free Linux Headless CLI** | ✅ GUI + CLI | ⚠️ Full UI + CLI | ⚠️ CLI / simple GUI | ⚠️ GUI / Docker |

---

## Key Features

### 📱 Native E-Reader Hub, Two-Way Progress Sync & Obsidian Export
- **Zero-idle hot-plug Reader tab:** plug in a **Kindle** (Scribe / Paperwhite 12 / Colorsoft over MTP), **Kobo**, **PocketBook**, **ONYX BOOX**, or **reMarkable** and the **Reader** tab appears automatically via native OS events (macOS IOKit + `/Volumes`, Windows `WM_DEVICECHANGE`) — zero background polling.
- **Native Kindle MTP & USB engine (`core/mtp/`, `core/device_sync.py`):** uses native **Windows Portable Devices (WPD) COM** (`x64` & `ARM64`) and macOS **`libmtp`** with zero external sync binaries (`s2k` not needed) to browse, upload, skip unchanged files, transfer `.apnx` sidecars, save copies back to disk, and delete books with `.sdr`/`.apnx` cleanup.
- **Native Kobo DB driver (`core/kobo_db.py`):** automatically backs up `KoboReader.sqlite`, writes series metadata on the **first plug-in** (no Kobo double-plug reconnect), and creates Kobo shelves/collections by series and/or genre.
- **reMarkable, WebDAV, SFTP, KOReader & Wi-Fi / QR + OPDS 1.2 + KOSync Server:** send books over **reMarkable** (USB Web `10.11.99.1`, SSH/SFTP `xochitl`, or HTTPS Cloud API), **WebDAV** (Nextcloud / Synology NAS / Boox / PocketBook), **SFTP**, **KOReader Wireless Push**, or the built-in **Wi-Fi / QR Web Shelf, Mini-OPDS 1.2 & KOSync** server (runs in System Tray / Menu Bar, zero Docker).
- **Two-way Pull Progress, Quotes & Notes + Obsidian / Markdown Export:** click **Pull Progress** on the Reader tab to read reading progress, statuses, highlights, and notes (read-only) from **Kobo**, **Kindle (USB & MTP)**, **KOReader (USB & Wi-Fi KOSync)**, and **reMarkable (SSH)** with preview and selective apply. View per-book **Quotes & Notes** in the Library and export individual books or your entire collection to **Obsidian / Markdown** with YAML frontmatter, chapter headings, and non-destructive re-export that preserves your personal notes.
- **`✓ On reader` highlighting:** books already on your connected device are highlighted across both the Converter queue and your Libraries.

### 💥 Comic Books & Manga Studio (`CBZ`, `CBR` & `PDF`)
- **Native `.cbz`, `.cbr` & scanned `.pdf` pipeline (no `fb2cng` required):** convert directly to **Fixed-Layout EPUB 2/3**, **KEPUB** (Kobo), **PDF** (with source-overwrite protection & preserved TOC bookmarks), or **CBZ**, with e-reader screen fitting, margin trimming, **E Ink optimization**, and **Manga RTL** (`Auto` or forced).
- **Live Comic Preview Studio:** inspect any `.cbz`/`.cbr`/`.pdf` page in **Before / After** or **Result Only** mode through the real layout and E Ink pipeline before converting — with display simulation, size/dimension metrics, split-part switcher, **Find Spread** jump button, and live async re-rendering.
- **Double-spread handling, vertical webtoon slicing & Kaleido 3 anti-moiré:** split double-page spreads with RTL/LTR gutter detection, rotate 90°, keep + split, or merge portrait pages for wide screens; slice vertical webtoon strips cleanly along panel gutters with automatic chapter bookmark remapping; and suppress color moiré («rainbow effect») on **Kaleido 3** displays while keeping monochrome manga pages pure grayscale.
- **Metadata, Cover Editing, `.cbr` → `.cbz` & Comic Omnibus:** edit `ComicInfo.xml` and covers with **atomic write-back** to `.cbz`, repackage `.cbr` → `.cbz` in one click, merge multiple issues into a single **Comic Omnibus** with automatic TOC, and fetch metadata & per-volume covers from **MangaDex**, **AniList**, **ComicVine**, and **Metron**.

### 📥 Multi-Format Input (`EPUB`, `PDF`, `AZW3/MOBI`, `DOCX`, `MD`, `TXT`, `FB2/FB3`) & Web-to-Ebook Clipper
- **Built-in importers (11+ formats) with DRM detection & atomic write-back:**
  - **EPUB 2 / EPUB 3:** OPF 2.0/3.0 metadata, 4-level cover discovery, `nav.xhtml`/`toc.ncx` TOC, EPUB 3 footnotes, malformed XML recovery, DRM check, and **atomic OCF write-back**.
  - **PDF (Comics & Text Books via `pypdfium2`):** automatically classifies scanned/comic PDFs vs. text PDFs (with global override in Settings and on-the-fly queue re-import). Text PDFs strip running headers/footers and page numbers, dehyphenate paragraphs, split chapters from PDF TOC/headings, and generate a first-page cover preview.
  - **MOBI / PRC / AZW / AZW3:** binary PalmDB, LZ77 & HUFF/CDIC streams, EXTH metadata, images, KF8 `FDST`, and DRM detection.
  - **DOCX, Markdown & TXT:** headings, lists, tables, images, footnotes, **atomic write-back** to `docProps/core.xml` and YAML frontmatter, plus automatic TXT encoding detection.
  - **FB2 / FB2.ZIP / FB3:** resilient broken-XML recovery, multi-book ZIP archives, Book Inspector, Auto-Repair, and Omnibus merger.
- **Web-to-Ebook / Read-it-Later Clipper & Digest Builder:** click **By URL** (`Ctrl+Shift+U` / `Cmd+Shift+U`) or drag browser links / `.webloc` / `.url` shortcuts into the window. Save a **Single article** or assemble a **Digest / omnibus (multiple URLs)** with ad-free extraction, parallel image downloads, optional footnotes for links, collage cover with TOC, and automatic saving into a dedicated **URL Library**.

### 🎙️ Local TTS → `.m4b` Audiobooks & Optional Spoiler-Free AI Layer
- **Offline TTS Audiobook Export (`.m4b` with chapters & voice cloning):** narrate any text book locally with **9 TTS engines** (`Kokoro-FastAPI/OpenAI`, `Qwen3-TTS`, `F5-TTS Russian`, `Chatterbox Multilingual`, `XTTS v2`, `Piper ONNX`, `Silero`, `Edge-TTS`, OS TTS), chapter selection, **Voice Cloning Profiles**, **Piper ONNX Voice Manager**, **Local TTS Server Wizard** (`docker-compose.yml`), and Cover Studio artwork.
- **Spoiler-Free X-Ray Glossary & Word Wise:** chapter-by-chapter analysis via local (`Ollama` / `LM Studio`) or cloud LLMs (`OpenAI`, `OpenRouter`, `Google Gemini`) or fast offline mode, cached in `ai_cache.sqlite`, embedded into EPUB/KEPUB/AZW3/KFX/PDF, and exported to native Kindle `XRAY.entities.<ASIN>.asc`.
- **100% opt-in AI & Qt-free Linux Headless CLI (`fbc_cli.py`):** all AI features are disabled by default with OS Keychain secret storage and SSRF protection (see [AI Guide (EN)](docs/AI_GUIDE_EN.md) / [AI-гид (RU)](docs/AI_GUIDE_RU.md)); `fbc_cli.py` (`convert`, `watch`, `serve`, `ai-check`, `xray`, `tts`) runs on Linux servers, Docker, and NAS.

### 📖 Unified Library: Local Folders, OPDS, INPX & Reading Tracker
- **Local Folder Libraries (Zero Duplication):** connect any folder of books and comics with fast incremental scanning, embedded metadata/cover previews, **Books / Comics / On reader** filters, FTS5 search, in-place organization, **Keep original filename (root folder)** mode, and safe **Delete from Disk** (strictly confined to library root).
- **Online & Archive Catalogs (`OPDS`, `INPX`, `FLibrary 7z`, `LitRes`, `Author.Today`):** connect OPDS catalogs or massive 700k+ book `.inpx` / `.7z` archives (with JPEG XL decoding and zero-unpack transfer to Converter/Reader) in one collapsible source rail.
- **Reading Tracker, Custom Shelves & Backups (`user_state.db`):** track statuses (**Want / Reading / Read / Dropped**), 1–5 star ratings, personal notes, custom shelves, and **Quotes & Notes** in an independent WAL SQLite DB you can point to iCloud / Nextcloud / NAS, with JSON backup/restore and UTF-8 CSV export.

### 🎨 Visual CSS, Cover Studio & Live Two-Page E Ink Preview
- **Visual stylesheet builder (`ebook_styles.css`):** configure fonts (with built-in custom font manager), **Base font size** (`8pt–24pt`), heading hierarchy, drop caps, indents, footnotes, and **display-aware E Ink palettes** (16-level B&W Carta, Kaleido 3, Gallery 3).
- **Two-page book-spread live preview:** native **WKWebView** (macOS) / **Edge WebView2** (Windows) spread preview with live **Simulate E Ink Display** toggle.
- **Cover Studio (6 templates + optional AI backgrounds):** generate clean typographic covers offline or render AI backgrounds (ComfyUI with live WebSocket progress & automatic checkpoint picker, Flux, Automatic1111, OpenAI) with automatic **E Ink Contrast Guard**.

### ⚡ Conversion Engine, Book Cleaner, Device Presets & Watch Folders
- **10 output formats without Calibre or KindleGen:** `EPUB2`, `EPUB3`, `KEPUB`, `KEPUB3`, native `AZW3` (with `.apnx`), `KFX` / `AZW8` (LZMA), `PDF`, `TXT`, and `Markdown` with parallel batch workers, **Keep original** filename mode, and visual drag-and-drop filename/title template builders.
- **Book Inspector, Spam Cleaner, OCR Typography & Interactive TOC Editor:** inspect XML/images/footnotes, edit chapter trees non-destructively, strip ads/watermarks with custom ReDoS-safe regex rules, fix OCR line breaks, and undo/redo every edit (`QUndoStack`).
- **8 built-in device presets & Multi-Folder Watch Mode:** Kindle, Kobo, PocketBook, ONYX BOOX, and reMarkable presets (`.fbcpreset.json`), plus multi-folder Watch Folders with Auto-Clean / Auto-Typography / Auto-Enrich and System Tray / macOS Menu Bar background mode.
- **3-Step First-Run Wizard & Basic / Studio UI Modes:** new installs start cleanly in **Basic** mode; switch to full **Studio** mode anytime without losing settings.

### 🖥️ Native Desktop Experience, Auto-Updates & Security
- **SHA-256 verified GitHub Releases auto-updater** (macOS ARM64/x64 `.dmg`, Windows x64/ARM64 installer) + **Homebrew Cask** & **WinGet** packages.
- **2 theme families (`Modern`, `Golden`) × 3 modes (`Auto / Light / Dark`)** & instant **English / Russian** localization.
- **Hardened security:** zero third-party binaries bundled; OS Keychain / Credential Manager secret storage, atomic writes (`fsync` + `os.replace`), zip-bomb / decompression-bomb / path-traversal / XXE guards, and `certifi`-backed TLS verification.

---

## How It Works

```mermaid
flowchart LR
    A[Local Folders / OPDS / INPX / EPUB / CBZ / CBR / PDF / AZW3 / MOBI / DOCX / MD / TXT / FB2 / Web URLs] --> B[Background Import<br/>Built-in Importers, PDF Classifier & Comic Parser]
    B --> C[Metadata, Online Lookup, Cleaner & Comic Preview Studio<br/>9 Providers • Book Inspector • Undo/Redo • Atomic Write-Back]
    C --> D[Visual CSS, Cover Studio & Template Builder<br/>Base Font Size • 2-Page E Ink Preview • 8 Device Presets]
    D --> E{Conversion & Media Engine<br/>fb2cng + Built-in Comic/PDF Engine + Local TTS}
    E --> F[Output<br/>EPUB2/3 • KEPUB • AZW3 • KFX • Fixed-Layout EPUB/PDF • M4B Audiobooks]
    F --> G[Source / Custom Folder]
    F -. Two-Way Sync .-> H[Kindle MTP • Kobo DB • reMarkable SSH/USB • KOReader KOSync • Wi-Fi/OPDS • Obsidian]
```

---

## Detailed Reference

<details>
<summary><strong>📥 Supported Input Formats (11+ formats)</strong></summary>

| Format | Extensions | Atomic Write-Back | Highlights |
| :--- | :--- | :---: | :--- |
| **EPUB 2 / EPUB 3** | `.epub` | ✅ OPF + cover (OCF) | OPF 2.0/3.0 metadata, 4-level cover discovery, `nav.xhtml`/`toc.ncx` TOC, EPUB 3 footnotes, malformed XML recovery, DRM detection |
| **Comic Book ZIP / RAR** | `.cbz`, `.cbr` | ✅ `.cbz` (`ComicInfo.xml` + cover) / ❌ `.cbr` read-only | Live Comic Preview Studio, double-spread splitting/merging, vertical webtoon slicing, Kaleido 3 anti-moiré, Manga RTL, one-click `.cbr` → `.cbz`, **Comic Omnibus**, 4 comic metadata APIs, Fixed-Layout EPUB/KEPUB/PDF |
| **PDF (Comics & Text)** | `.pdf` | ❌ Read-only | Auto-classifies comic/scan vs. text PDF (`pypdfium2`) with manual override; comic PDFs support full spread/webtoon/Kaleido 3 pipeline & TOC preservation; text PDFs strip headers/footers, dehyphenate, split chapters, and generate covers |
| **MOBI / PRC / AZW / AZW3** | `.mobi`, `.prc`, `.azw`, `.azw3`, `.mobi.prc` | ❌ Read-only | PalmDB (`BOOK`/`MOBI`, `TEXt`/`REAd`), LZ77 & HUFF/CDIC, EXTH metadata, images, KF8 `FDST`, malformed HTML recovery, DRM detection |
| **Word Document** | `.docx` | ✅ `docProps/core.xml` | Heading styles, formatting, lists, tables, embedded images, footnotes/endnotes |
| **Markdown** | `.md` | ✅ YAML frontmatter | YAML frontmatter, headings, code blocks, tables, footnotes (`[^1]`), path-traversal-guarded local images |
| **Plain Text** | `.txt` | ❌ Read-only | Auto-detects `UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`, infers author/title from filename, chapter splitting |
| **Web Articles & Digests** | URL / `.webloc` / `.url` | ✅ Saved to URL Library | Single article or multi-URL digest/omnibus with ad-free extraction, parallel images, footnotes, and collage cover |
| **FictionBook 2** | `.fb2`, `.fb2.zip`, `.zip` | ✅ `.fb2` / `.zip` | Resilient broken-XML recovery with pinpoint error diagnostics, multi-book ZIP archives, Book Inspector & Auto-Repair, Omnibus merger |
| **FictionBook 3** | `.fb3`, `.fb3.zip` | ✅ `.fb3` (metadata + cover) / ❌ `.fb3.zip` read-only | Built-in OPC/ZIP importer (`description.xml`, `body.xml`, notes, images, cover, DRM detection) |

</details>

<details>
<summary><strong>📄 Supported Output Formats (10 formats + `.m4b` Audiobooks)</strong></summary>

| Format | Extension | Highlights |
| :--- | :--- | :--- |
| **EPUB 2 / EPUB 3** | `.epub` | Standard & Fixed-Layout EPUB with popup footnotes, embedded fonts, and title class patching |
| **KEPUB / KEPUB 3** | `.kepub.epub` | Kobo-enhanced EPUB with Kobo sentence spans, popup footnotes, and Fixed-Layout comic support |
| **KFX / AZW8** | `.kfx` / `.azw8` | Modern Kindle Enhanced Typesetting format (no Kindle Previewer 3) with optional `LZMA` compression |
| **AZW3** | `.azw3` | Native Kindle AZW3 (no KindleGen), `None / Standard / HuffDic` compression, optional `.apnx` page numbers |
| **PDF** | `.pdf` | Page-sized PDF output for text books and comics using configured screen dimensions, DPI, and TOC bookmarks |
| **CBZ** | `.cbz` | Optimized E Ink comic archives & multi-issue Comic Omnibus volumes with `ComicInfo.xml` |
| **TXT / Markdown** | `.txt` / `.md` | Clean plain-text or Markdown export with `Placeholder / External / Embedded` image modes |
| **Audiobook (M4B)** | `.m4b` | Chapterized audiobooks with embedded cover art via 9 local/cloud TTS engines & voice cloning |

</details>

<details>
<summary><strong>📱 Built-in Device Presets (presets_defaults/)</strong></summary>

- **Kindle:** Paperwhite (2024), Scribe (2022/2024), Scribe (2025), Scribe Colorsoft (2025)
- **Kobo:** Libra Colour (2024)
- **PocketBook:** InkPad 4 (2023)
- **ONYX BOOX:** Go 10.3 (2024)
- **reMarkable:** Paper Pro (2024)
- **PDF:** A5 device profile in Settings

</details>

<details>
<summary><strong>⌨️ Keyboard Shortcuts</strong></summary>

| Shortcut | Action |
| :--- | :--- |
| `Cmd+O` / `Ctrl+O` | Add book & comic files (`.epub`, `.cbz`, `.cbr`, `.pdf`, `.azw3`, `.mobi`, `.fb2`, `.docx`, `.md`, `.txt`) |
| `Cmd+Shift+U` / `Ctrl+Shift+U` | Add web article or multi-URL digest |
| `Cmd+F` / `Ctrl+F` | Focus queue search bar (`Esc` resets search & status filter) |
| `Cmd+Z` / `Ctrl+Z` | Undo last queue / metadata / cover action |
| `Shift+Cmd+Z` / `Ctrl+Y` | Redo |
| `Alt+↑` / `Alt+↓` | Move selected rows up / down |
| `Delete` / `Backspace` | Remove selected books from queue |
| `Cmd+Enter` / `Ctrl+Enter` | Convert all books |
| `Shift+Cmd+Enter` / `Ctrl+Shift+Enter` | Convert selected books only |

</details>

<details>
<summary><strong>🏗️ Modular Architecture</strong></summary>

```text
versto/
├── fbc_gui.py              # Thin MainWindow coordinator, menu actions, QFileOpenEvent & app entry point
├── fbc_cli.py              # Qt-free Headless CLI for Linux / Docker / NAS (convert, watch, serve, ai-check, xray, tts)
├── requirements-headless.txt # Minimal runtime dependencies without PyQt6
├── pyproject.toml          # Unified ruff lint configuration (E9, F, I, B, UP)
├── core/
│   ├── app_identity.py     # Brand identity constants & legacy FBC GUI data-directory/keychain metadata
│   ├── legacy_rebrand_migration.py # Non-destructive first-run migration from FBC GUI v2.x to Versto
│   ├── version.py          # Single source of truth for app version, build number & metadata
│   ├── ai/                 # Optional intelligent layer (SSRF-safe HTTP, ai_cache.sqlite, LLM/Image adapters, X-Ray/Word Wise, TTS -> M4B)
│   ├── fb2/                # Domain FB2 package (common, xml_io, templates, metadata, diagnostics, cleaner, cleaner_rules, structure_editor, typography, converter, organizer, omnibus)
│   ├── epub_importer.py    # Zero-dep EPUB 2/3 importer, DRM check & atomic OCF OPF/cover write-back
│   ├── pdf_importer.py     # PDF classifier & text-book / comic PDF importer (pypdfium2)
│   ├── comic_converter.py  # CBZ/CBR/PDF -> Fixed-Layout EPUB/KEPUB/PDF/CBZ, spreads, webtoon slicing & Kaleido 3 anti-moiré
│   ├── web_article_importer.py # Web-to-Ebook single-article & multi-URL digest clipper
│   ├── doc_importer.py     # Zero-dep DOCX / Markdown / TXT importer & atomic DOCX/MD write-back
│   ├── mobi_importer.py    # Zero-dep MOBI / PRC / AZW / AZW3 PalmDB/LZ77/HUFF-CDIC/KF8 importer & DRM check
│   ├── mtp/                # Native MTP engine package (models, macos_libmtp, windows_wpd, session)
│   ├── device_sync.py      # Built-in native MTP/USB book delivery, mounted-folder sync & USB reader detection
│   ├── kobo_db.py          # Native KoboReader.sqlite driver (first-plug series metadata, auto-shelves & progress/highlights)
│   ├── remarkable_driver.py# Native reMarkable delivery & SSH progress/highlights sync
│   ├── reader_sync_pull.py # Two-way Pull Progress & Highlights aggregator (Kobo, Kindle, KOReader, reMarkable)
│   ├── obsidian_export.py  # Non-destructive Obsidian / Markdown highlights & notes exporter
│   ├── network_delivery.py # Zero-dep WebDAV, OpenSSH SFTP, and KOReader Wireless Push drivers
│   ├── lan_server.py       # Built-in Wi-Fi / LAN HTTP + OPDS 1.2 + KOReader KOSync server
│   ├── opds_feed.py        # Zero-dependency OPDS 1.2 (Atom 1.0 XML) & OpenSearch 1.1 generator
│   ├── online_libraries/   # Local Folder, OPDS, LitRes, Author.Today & INPX/FLibrary 7z providers + FTS5 cache
│   ├── cover_studio.py     # Offline typographic cover generator & E Ink simulation
│   ├── cover_ai.py         # Optional AI cover background generator (ComfyUI WS progress / Flux / A1111 / OpenAI)
│   ├── image_optimizer.py  # Extensible E Ink image optimization profiles & display simulation
│   ├── watch_folder.py     # Isolated multi-folder, multi-format Watch Folder with loop protection & book prep
│   ├── fbc_manager.py      # OS PATH discovery, --version & checksum check, GitHub auto-download
│   ├── metadata_lookup.py  # 9-provider online cover & metadata lookup (books, comics & manga)
│   ├── user_state.py       # Independent WAL SQLite user_state.db (reading tracker, shelves, quotes, JSON/CSV export)
│   ├── config.py           # Atomic settings.json/config.yaml sync, device profiles, Keychain/keyring
│   ├── updater.py          # GitHub Releases auto-updater, SHA-256 verify & OS installers
│   └── i18n.py             # External JSON localization loader
├── ui/
│   ├── controllers/        # MainWindow controllers (library, reader, settings, presets, preview, queue, conversion, tray, updates)
│   ├── dialogs/            # Modular themed dialogs (first_run_wizard, comic_preview, web_article, pull_sync, quotes, book_edit, cover_studio, metadata_lookup, inspector, organizer, watch_folder, ...)
│   ├── theme.py            # External QSS theme registry, PillSelector, ColorPicker, TemplateBuilder
│   ├── widgets.py          # Custom widgets (RoundedRowDelegate with format badges, ThemeToggleWidget, SegmentedTabBar)
│   ├── native_webview.py   # Isolated WKWebView (macOS) / Edge WebView2 (Windows) / fallback renderer
│   └── pages/              # Library, Reader, Converter, Styles, Preview, Settings (sectioned), About views
├── themes/                 # modern_{dark,light}.qss & golden_{dark,light}.qss
├── locales/                # en.json & ru.json
├── presets_defaults/       # 8 built-in device presets
├── cleaner_rules_defaults/ # Built-in RU/EN ad/spam & watermark cleaner rules
├── docs/                   # Bilingual User Guides (EN/RU) & Release Notes
├── fonts/                  # PT Astra Serif & Pomorsky Unicode + OFL-1.1.txt
├── vignettes/              # 20 E Ink-ready monochrome CC0 SVG book vignettes + LICENSE.txt
└── tests/                  # 1,200+ CI unit tests across importers, comics, PDF, web clipper, MTP, Kobo DB, reMarkable, KOSync, Obsidian export, LAN/OPDS server, Watch Folder, libraries, AI/TTS, Headless CLI, controllers & UI
```

</details>

---

## Download & Installation

Native prebuilt installers for all **4 supported platforms** are built automatically via GitHub Actions matrix builds with `SHA256SUMS.txt` and `version.json` integrity manifests:

| Platform | Architecture | Installer |
| :--- | :--- | :--- |
| **macOS** | Apple Silicon (`ARM64`) | `Versto_v*_macos_arm64.dmg` |
| **macOS** | Intel (`x64`) | `Versto_v*_macos_x64.dmg` |
| **Windows** | Intel / AMD (`x64`) | `Versto_Setup_v*_win_x64.exe` |
| **Windows** | ARM (`ARM64`) | `Versto_Setup_v*_win_arm64.exe` |

- 🌐 **Official Website & Guides:** **[https://versto.pashka.eu](https://versto.pashka.eu)**
- 📦 **Direct Installer Downloads:** **[GitHub Releases](https://github.com/PDykun/versto/releases)**
- 🔄 **In-App Updates:** once installed, Versto checks GitHub Releases automatically (or via **Help → Check for Updates...**), verifies the **SHA-256** checksum, and installs the matching build for your OS and architecture.

### Package Managers (Homebrew & WinGet)
- **macOS (Homebrew Cask — automatically installs `libmtp` for MTP readers):**
  ```bash
  brew tap pdykun/tap
  brew install --cask pdykun/tap/versto
  ```
- **Windows (WinGet — x64 & ARM64):**
  ```powershell
  winget install PDykun.Versto
  ```

> [!TIP]
> **Upgrading from FBC GUI v2.x:** Versto installs alongside legacy FBC GUI and automatically copies your settings, device presets, CSS styles, fonts, local databases, cleaner rules, keychain secrets, and autostart entry on first launch — leaving your original FBC GUI data untouched.

> [!NOTE]
> **No third-party binaries bundled:** `fb2cng` (`fbc` / `fbc.exe`) is intentionally excluded from this repository and from all installers. On first launch, Versto automatically locates it in your system `PATH` or downloads and verifies the matching release from [rupor-github/fb2cng](https://github.com/rupor-github/fb2cng) — and you can skip it if you only use reader management, comics (`CBZ`/`CBR`/`PDF`), or TTS audiobooks. MTP/USB reader delivery is built directly into Versto (on macOS, MTP mode uses the `libmtp` system library via `brew install libmtp`).

---

## Running from Source

### Prerequisites
- **Python 3.11+** (tested on Python 3.12 on macOS and Windows)
- **Optional:** `lxml` (`pip install lxml`) speeds up web article extraction and malformed XML/HTML recovery; without it, Versto falls back cleanly to Python's built-in `xml.etree.ElementTree`.

### Setup & Launch
```bash
git clone https://github.com/PDykun/versto.git
cd versto
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python3 fbc_gui.py
```

### Running Unit Tests & Linter
```bash
./test.sh
# or directly (CI suite, zero skipped tests):
python3 -m unittest discover -s tests -v
# or with pytest:
pytest -m "not local_release"

# Local-only checks for gitignored release scripts (update_version_json.py, installer.iss):
python3 -m unittest tests/local_release_checks.py -v
# or with pytest:
pytest -m local_release
```

---

## License & Third-Party Notices

- **Versto** (formerly FBC GUI) source code is licensed under the **[GNU General Public License v3.0](LICENSE)**.
- **Bundled Fonts** (distributed as separate unmodified assets under their own open font license, not relicensed under GPLv3 — full license text in **[fonts/OFL-1.1.txt](fonts/OFL-1.1.txt)**):
  - **PT Astra Serif** (`fonts/PT-Astra-Serif_*.ttf`) — Copyright © 2016 JSC «RPA RusBITech» (designed by A. Korolkova & I. Chaeva, ParaType Ltd), licensed under the **SIL Open Font License 1.1 (OFL-1.1)** with Reserved Font Name `PT Astra Serif`.
  - **Pomorsky Unicode** (`fonts/PomorskyUnicode.otf`) — Copyright 1999–2000 Nikita Simmons; Copyright 2015 Aleksandr Andreev and Nikita Simmons (Church Slavonic Initiative / Ponomar Project), licensed under the **SIL Open Font License 1.1 (OFL-1.1)**.
- **Bundled Book Vignettes** (`vignettes/*.svg`) — original monochrome vector book ornaments dedicated to the public domain under **CC0 1.0 Universal** (see **[vignettes/LICENSE.txt](vignettes/LICENSE.txt)**).
- **fb2cng (`fbc`)** — external third-party converter ([rupor-github/fb2cng](https://github.com/rupor-github/fb2cng), GPL-3.0). Not bundled with Versto; located on the user's system or downloaded on demand from GitHub.
