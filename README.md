<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/readme-header-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/readme-header-light.webp">
  <img alt="FBC GUI — AI-Powered E-Book & Audiobook Studio" src="https://pashka.eu/fbc_gui/assets/images/readme-header-dark.webp" width="900">
</picture>

<br>

**Cross-platform e-book & comic studio: multi-format converter (`FB2`, `FB3`, `EPUB`, `MOBI/AZW3`, `DOCX`, `MD`, `TXT`) & built-in Comic/Manga studio (`CBZ`/`CBR` → Fixed-Layout EPUB/KEPUB/PDF + Omnibus), Book Cleaner & Typography/TOC Editor, local INPX/folder & online libraries + reading tracker, Wi-Fi/QR & OPDS 1.2 server, native MTP/Kobo/reMarkable/WebDAV/KOReader hub, optional AI X-Ray/Cover Studio & local TTS → `.m4b` audiobooks powered by [`fb2cng`](https://github.com/rupor-github/fb2cng)**

<p>
  <a href="https://pashka.eu/fbc_gui/"><img src="https://img.shields.io/badge/Website-pashka.eu%2Ffbc__gui-0ea5e9?style=for-the-badge&logo=safari&logoColor=white" alt="Website"></a>
  <a href="https://github.com/PDykun/fbc-gui/releases"><img src="https://img.shields.io/github/v/release/PDykun/fbc-gui?style=for-the-badge&color=22c55e" alt="GitHub Release"></a>
  <a href="https://github.com/PDykun/fbc-gui/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/PDykun/fbc-gui/tests.yml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=Unit%20Tests" alt="Unit Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue?style=for-the-badge" alt="License: GPL v3"></a>
</p>

<p>
  <a href="https://github.com/PDykun/fbc-gui/releases"><img src="https://img.shields.io/badge/macOS-Apple%20Silicon%20%26%20Intel-111827?style=flat-square&logo=apple" alt="macOS"></a>
  <a href="https://github.com/PDykun/fbc-gui/releases"><img src="https://img.shields.io/badge/Windows-x64%20%26%20ARM64-0078D6?style=flat-square&logo=windows" alt="Windows"></a>
  <a href="#running-from-source"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python"></a>
  <a href="#detailed-reference"><img src="https://img.shields.io/badge/UI-PyQt6-41CD52?style=flat-square&logo=qt&logoColor=white" alt="PyQt6"></a>
</p>

[Official Website](https://pashka.eu/fbc_gui/) •
[Download Installers](https://github.com/PDykun/fbc-gui/releases) •
[User Guide (EN)](docs/USER_GUIDE_EN.md) •
[Руководство (RU)](docs/USER_GUIDE_RU.md) •
[AI Guide (EN)](docs/AI_GUIDE_EN.md) •
[AI-гид (RU)](docs/AI_GUIDE_RU.md) •
[Release Notes](docs/README.md) •
[Screenshots](#screenshots) •
[Why FBC GUI?](#why-fbc-gui) •
[Key Features](#key-features) •
[Comics (`CBZ`/`CBR`)](#-comic-books--manga-studio-cbz--cbr) •
[How It Works](#how-it-works) •
[Running from Source](#running-from-source) •
[License](#license--third-party-notices)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-light-en.webp">
  <img alt="FBC GUI — Converter & Metadata Studio" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-dark-en.webp" width="900">
</picture>

</div>

---

**FBC GUI** is a fast, native desktop studio (**macOS Apple Silicon & Intel**, **Windows x64 & ARM64**) plus a **Qt-free Linux Headless CLI (`fbc_cli.py`)** built around the next-generation [`fb2cng`](https://github.com/rupor-github/fb2cng) converter. Instead of juggling separate INPX catalogers, raw YAML configs, hand-edited CSS, command-line flags, third-party sync utilities, or heavy library managers, FBC GUI brings together **built-in zero-dependency multi-format importers (`FB2`, `FB2.ZIP`, `EPUB 2/3`, `MOBI/PRC/AZW/AZW3`, `DOCX`, `Markdown`, `TXT`) with DRM detection, color-coded format badges & atomic metadata write-back**, a **Book Spam Cleaner (with batch mode & custom regex rules), Text Typography Corrector (OCR & Russian yofication) & Interactive TOC Editor**, an **opt-in local INPX Library browser (700k+ books with instant SQLite FTS5 search, reading tracker & custom shelves)**, a **built-in Wi-Fi / QR Web Shelf & Mini-OPDS 1.2 + OpenSearch 1.1 server (runs in System Tray / Menu Bar, zero Docker)**, a **dynamic Reader tab & native ecosystem drivers (MTP/USB with zero external `s2k`, Kobo `KoboReader.sqlite`, reMarkable, WebDAV, SFTP, KOReader Wireless Push)**, a **visual CSS studio with live font previews, base font size (`8pt–24pt`), display-aware E Ink palettes & two-page book-spread preview**, **Cover Studio (6 templates, optional AI backgrounds & E Ink Contrast Guard)**, **optional spoiler-free AI X-Ray Glossary & Word Wise**, **local TTS → `.m4b` Audiobook Export (9 engines, voice cloning & Docker server wizard)**, **multi-folder Watch Folders with Auto-Clean / Auto-Typography / Auto-Enrich**, **redesigned 8-category Settings with live search**, **Homebrew Cask & WinGet packaging**, and **SHA-256 verified in-app updates** — all in a single clean interface.

> [!TIP]
> **Official project website, screenshots & full visual guide (EN / RU):** **[https://pashka.eu/fbc_gui/](https://pashka.eu/fbc_gui/)**

---

## Screenshots

*All screenshots reflect FBC GUI v2.19 (build 387 — Comic Books & Manga CBZ/CBR studio, Local Folder & Online Libraries, FB3 support, 9-provider Online Lookup) and automatically adapt to your GitHub theme (Modern Dark / Modern Light).*

### Unified Library: Local Folders (Books & Comics), INPX, LitRes, Author.Today & OPDS
*Collapsible source rail, books + comics filter, reading tracker, custom shelves, `'✓ On reader'` badges & OPDS / Wi-Fi button*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-local-libraries-v219-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-local-libraries-v219-light-en.webp">
  <img alt="FBC GUI v2.19 — Local Folders, INPX, LitRes, Author.Today & OPDS Library" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-local-libraries-v219-dark-en.webp" width="850">
</picture>

### Comic Books & Manga Studio (`CBZ` & `CBR`)
*Native `.cbz`/`.cbr` queue, Fixed-Layout EPUB/KEPUB & PDF conversion, E Ink optimization, Manga RTL, `ComicInfo.xml` write-back & Comic Omnibus*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-comics-v219-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-comics-v219-light-en.webp">
  <img alt="FBC GUI v2.19 — Comic Books & Manga Studio (CBZ / CBR)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-comics-v219-dark-en.webp" width="850">
</picture>

### Online Cover & Metadata Lookup (9 Providers: Books, Comics & Manga)
*FantLab, LitRes, Open Library, Google Books, OPDS + MangaDex, AniList, ComicVine & Metron with side-by-side comparison & cover gallery*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-online-lookup-v219-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-online-lookup-v219-light-en.webp">
  <img alt="FBC GUI v2.19 — Online Cover & Metadata Lookup (9 Providers)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-online-lookup-v219-dark-en.webp" width="850">
</picture>

### Built-in Wi-Fi / QR Web Shelf & Mini-OPDS 1.2 Server
*Zero-Docker wireless sharing to KOReader, PocketBook, KyBook, Moon+ Reader & mobile browsers*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Built-in Wi-Fi / QR & Mini-OPDS 1.2 Server" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-dark-en.webp" width="850">
</picture>

### Dynamic Reader Tab (MTP & USB)
*Automatic device tab on plug-in, storage usage bar, copy saving, sidecar-safe deletion & `'On reader'` highlighting*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-light-en.webp">
  <img alt="FBC GUI v2.18 — Dynamic Reader Tab (Kindle Scribe MTP)" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-dark-en.webp" width="850">
</picture>

### Book Inspector: Spam Cleaner, Typography Corrector & Interactive TOC Editor
*Remove ads and Author's notes, fix OCR line breaks & yofication, and edit chapter trees non-destructively*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Book Inspector, Cleaner, Typography & TOC Editor" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-dark-en.webp" width="850">
</picture>

### Local TTS → `.m4b` Audiobooks & Spoiler-Free X-Ray / Word Wise
*9 TTS engines with voice cloning & Docker wizard; spoiler-free chapter-by-chapter X-Ray & Kindle `.asc` export*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Local TTS Audiobook Export (.m4b)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-audiobook-tts-v218-dark-en.webp" width="850">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Spoiler-Free X-Ray Glossary & Word Wise" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-xray-wordwise-v218-dark-en.webp" width="850">
</picture>

### Cover Studio (6 Templates, AI Backgrounds & E Ink Contrast Guard)
*Offline typographic templates + optional AI background art (ComfyUI / Flux / A1111 / OpenAI) with live E Ink simulation*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-light-en.webp">
  <img alt="FBC GUI v2.18 — Cover Studio with AI Backgrounds & E Ink Simulation" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp" width="850">
</picture>

### Styles Studio (Split View) & Fullscreen Two-Page Book Preview
*Live CSS editor + preview Split View, base font size (`8pt–24pt`), display-aware E Ink palettes & fullscreen two-page spread with E Ink toggle*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-light-en.webp">
  <img alt="FBC GUI v2.18 — Visual CSS & E Ink Styles Studio" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp" width="850">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-light-en.webp">
  <img alt="FBC GUI v2.18 — Live Two-Page Book Preview" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp" width="850">
</picture>

### Redesigned Settings (8 Categories, Live Search & Modular `AI & Plugins`)
*10 output formats, visual template builders, Watch Folders, native delivery transports & independent per-service AI/TTS toggles*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-light-en.webp">
  <img alt="FBC GUI v2.18 — Redesigned 8-Category Settings" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp" width="850">
</picture>

*More interactive dark/light comparisons (including the **Golden** theme and all 19 feature cards) are available on [pashka.eu/fbc_gui](https://pashka.eu/fbc_gui/).*

---

## Why FBC GUI? (Comparison with Similar & Adjacent Programs)

Most e-book preparation workflows force you to stitch together multiple tools across three separate niches:

- **INPX Catalogers ([freeLib](https://github.com/petrovvlad/freeLib) / [freeLib-Web](https://github.com/Kwull/freeLib-Web), [MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib)):** great at browsing Flibusta/Lib.rus.ec dumps (`freeLib-Web` adds a Rust+Svelte Docker web UI and OPDS), but MyHomeLib is Windows-only, and neither offers native `fb2cng` KFX/AZW8/PDF/MD conversion, multi-format importers (`MOBI/AZW3`, `DOCX`, `MD`, `TXT`), Book Spam Cleaner / OCR Typography, visual CSS/E Ink palettes, Cover Studio, MTP/Kobo DB/reMarkable drivers, AI X-Ray, or TTS → `.m4b` audiobooks.
- **Heavy Library Managers ([Calibre](https://calibre-ebook.com/) v9.x):** powerful universal library manager with plugins, Content Server/OPDS, and HTML cleanup, but duplicates books into its own database folder, requires the KFX Output plugin + Amazon Kindle Previewer 3 for KFX, lacks a native INPX browser, and has no display-aware E Ink palettes/simulation, chapter-end spam cleaner or Russian yofication, spoiler-free LLM X-Ray, or local TTS → `.m4b` export.
- **CLI Engines, Format Editors & TTS Specialists ([`fb2cng`](https://github.com/rupor-github/fb2cng) CLI, [Sigil](https://sigil-ebook.com/), [Kepubify](https://pgaskin.net/kepubify/), [Audiblez](https://github.com/santinic/audiblez)):** raw `fb2cng` CLI produces best-in-class typography from FB2 only via hand-edited YAML, CSS, and Go templates; [Sigil](https://sigil-ebook.com/) edits EPUB 2/3 code only (no FB2/KFX/INPX/device sync); [Kepubify](https://pgaskin.net/kepubify/) is a focused EPUB → KEPUB CLI; and [Audiblez](https://github.com/santinic/audiblez) narrates EPUB only via Kokoro-82M (no Russian, voice cloning, or multi-engine TTS).

| Capability | **FBC GUI** | [freeLib](https://github.com/petrovvlad/freeLib) / [Web](https://github.com/Kwull/freeLib-Web) | [MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib) | [Calibre](https://calibre-ebook.com/) | Raw [`fb2cng`](https://github.com/rupor-github/fb2cng) CLI | [Sigil](https://sigil-ebook.com/) / [Kepubify](https://pgaskin.net/kepubify/) / [Audiblez](https://github.com/santinic/audiblez) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Native desktop + Headless CLI** (macOS Silicon/Intel, Windows x64/ARM64, Linux CLI) | ✅ macOS, Win + Linux CLI | ✅ Qt / Docker Web | ❌ Windows only | ✅ Win/Mac/Linux | ✅ CLI binary | ✅ GUI (Sigil) / CLI |
| **Multi-format input** (`FB2`, `FB3`, `EPUB 2/3`, `MOBI/AZW3`, `DOCX`, `MD`, `TXT`, `CBZ/CBR` + DRM check) | ✅ All 10+ formats | ⚠️ FB2 / EPUB catalog | ⚠️ FB2 / INPX catalog | ✅ Broad support | ❌ FB2 / ZIP only | ⚠️ EPUB only |
| **Comic Books & Manga (`CBZ` / `CBR`)** (Fixed-Layout EPUB/KEPUB/PDF, E Ink, RTL, Omnibus, MangaDex/AniList/ComicVine/Metron) | ✅ Built-in studio | ❌ None | ❌ None | ⚠️ Basic convert (no RTL/Omnibus) | ❌ None | ❌ None |
| **Local INPX Library, reading tracker & custom shelves** (700k+ books, FTS5, JSON/CSV) | ✅ SQLite FTS5 + `user_state.db` | ✅ Built-in (+ shelves) | ✅ Built-in (+ metabib) | ❌ No native INPX | ❌ None | ❌ None |
| **Native `fb2cng` output** (`EPUB2/3`, `KEPUB/3`, `AZW3`, `KFX/AZW8`, `PDF`, `TXT`, `MD`) | ✅ All 10 formats | ⚠️ EPUB/AZW3/KEPUB (no KFX) | ⚠️ External scripts | ⚠️ KFX needs plugin + Previewer 3 | ✅ CLI flags | ⚠️ EPUB / KEPUB |
| **Book Spam Cleaner, Typography Corrector (OCR/yofication) & Interactive TOC Editor** | ✅ Built-in + batch + rules | ❌ None | ❌ None | ⚠️ Manual editor / Polish | ❌ None | ⚠️ Manual code (Sigil) |
| **Visual CSS studio, live font previews, base size (`8pt–24pt`), E Ink palettes & 2-page preview** | ✅ WKWebView / WebView2 | ❌ Manual CSS | ❌ None | ⚠️ Raw CSS; post-convert | ❌ Manual CSS | ⚠️ Code + preview (Sigil) |
| **Cover Studio (6 templates, AI backgrounds, E Ink Contrast Guard) & E Ink simulation** | ✅ Offline + AI + simulation | ⚠️ Basic auto-cover | ❌ None | ⚠️ Generate Cover plugin | ⚠️ Basic resize/gray | ❌ None |
| **Visual drag-and-drop template builders** (`output_name` & `title_template`) | ✅ Pill timeline | ⚠️ String templates | ⚠️ String templates | ⚠️ Python templates | ❌ Hand-written Go | ❌ None |
| **Batch metadata, online lookup (`FantLab`, `LitRes`, `OPDS`) & atomic source write-back** | ✅ + Undo/Redo + write-back | ❌ Read-only catalog | ⚠️ DB-only edits | ✅ Writes to own DB copy | ❌ External tools | ⚠️ EPUB metadata (Sigil) |
| **Built-in Wi-Fi / QR Web Shelf & Mini-OPDS 1.2 + OpenSearch** (in tray, zero Docker) | ✅ Web Shelf + OPDS 1.2 + tray | ✅ OPDS / Web server | ❌ None | ✅ Content Server / OPDS | ❌ None | ❌ None |
| **Native delivery: MTP/USB (no `s2k`), Reader tab, Kobo DB, reMarkable, WebDAV, SFTP, KOReader, SMTP** | ✅ All 8 transports built-in | ⚠️ Folder / email | ⚠️ Folder export | ✅ USB/MTP + plugins + SMTP | ❌ External tools | ❌ None |
| **Local TTS → `.m4b` audiobooks** (chapters, 9 TTS engines, voice cloning, Docker wizard) | ✅ 9 engines + clones + M4B | ❌ None | ❌ None | ⚠️ Viewer Read Aloud (no M4B) | ❌ None | ⚠️ Audiblez (EPUB, Kokoro only) |
| **Spoiler-free AI X-Ray Glossary & Word Wise** (embed + native Kindle `XRAY.entities.*.asc`) | ✅ LLM / offline + Kindle `.asc` | ❌ None | ❌ None | ⚠️ Legacy plugins | ❌ None | ❌ None |
| **Watch Folders** (multi-folder, all 9 formats, Auto-Clean/Typography/Covers) + Tray / Menu Bar | ✅ Multi-folder + auto-prep | ❌ None | ❌ None | ⚠️ Single auto-add folder | ❌ External scripts | ❌ None |
| **Package managers (Homebrew Cask, WinGet) & SHA-256 in-app auto-updates** | ✅ Homebrew, WinGet, SHA-256 | ⚠️ Manual / Docker | ⚠️ Manual downloads | ✅ Homebrew / WinGet | ✅ Manual / Go | ✅ Homebrew / pip |
| **100% local & private** (no forced library copy; AI/TTS opt-in & offline-capable) | ✅ Local files | ✅ Local files | ✅ Local files | ⚠️ Own DB copy | ✅ Local files | ✅ Local files |

---

## Key Features

### 📥 Multi-Format Input, Format Badges & Atomic Write-Back
- **Zero-dependency built-in importers (10+ input formats):** add `.fb2`, `.fb2.zip`/`.zip`, `.fb3`, `.epub` (EPUB 2 & EPUB 3), `.mobi`, `.prc`, `.azw`, `.azw3` (including double extensions like `.mobi.prc`), `.docx`, `.md`, and `.txt` via Drag & Drop, **Add Files**, folder import, or Watch Folders — all strictly in-app without hijacking OS file associations.
- **EPUB 2 / EPUB 3 (`core/epub_importer.py`):** extracts OPF 2.0/3.0 metadata (title, authors, translators, language, publisher, ISBN, description, genres, `belongs-to-collection` & `calibre:series`), 4-level cover discovery, `nav.xhtml` / `toc.ncx` chapter titles, lists, tables, blockquotes, embedded images, and EPUB 3 footnotes (`noteref`/`footnote` → `<body name="notes">`), with DRM detection (`META-INF/rights.xml` & `META-INF/encryption.xml`, allowing standard font obfuscation) and **atomic OCF write-back** (`mimetype` first `ZIP_STORED` + `testzip()`).
- **MOBI / PRC / AZW / AZW3 (`core/mobi_importer.py`):** binary PalmDB (`BOOK`/`MOBI` & `TEXt`/`REAd`) parser supporting uncompressed, PalmDOC LZ77, and HUFF/CDIC streams, trailing-entry stripping (`extra_data_flags`), EXTH metadata, covers & embedded images (`recindex` / `kindle:embed:`), KF8 `FDST` flows, and automatic DRM detection (`encryption_type != 0`).
- **DOCX, Markdown & TXT (`core/doc_importer.py`):** parses Word `.docx` metadata (`docProps/core.xml`, `app.xml`), heading styles, formatting, lists, tables, images, and footnotes/endnotes with **atomic write-back to `docProps/core.xml`**; Markdown YAML frontmatter, headings, code blocks, tables, footnotes (`[^1]`), and path-traversal-guarded local images with **atomic YAML frontmatter write-back**; and TXT encoding auto-detection (`UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`) with chapter splitting.
- **Color-coded format badges & unified UI:** compact format badges (`FB2`, `FB2.ZIP`, `FB3`, `EPUB`, `EPUB3`, `MOBI`, `AZW3`, `DOCX`, `MD`, `TXT`, `CBZ`, `CBR`) appear in the top-right corner of the **Source File** column; context menus and dialogs are format-neutral (**Book Inspector...**, **Save Metadata to Source File**, **Organize / Rename Source Files...**), while FB2 auto-repair is safely scoped to `.fb2`/`.zip`.

### 💥 Comic Books & Manga Studio (`CBZ` & `CBR`)
- **Native `.cbz` & `.cbr` support without proprietary binaries:** add comic and manga archives via Drag & Drop, the Converter queue, **Local Folder Libraries**, **Local INPX Library** (with cover & summary preview), **Watch Folders**, and the **Headless CLI** (`fbc_cli.py`). `.cbr` archives are safely unpacked using system RAR utilities (`unrar` / `unar` / `bsdtar` / `7z`) with natural page sorting and ZIP/decompression-bomb protection.
- **Built-in Fixed-Layout Conversion (no `fb2cng` required):** convert `.cbz` and `.cbr` directly into **Fixed-Layout EPUB 2/3**, **KEPUB** (Kobo), and multi-page **PDF** with e-reader screen-size fitting, automatic margin cropping, **E Ink image optimization** (grayscale, dithering & contrast profiles), and **Manga RTL (Right-to-Left)** reading direction (`Auto` or forced).
- **Metadata, Cover Editing & One-Click `.cbr` → `.cbz` Repackaging:** read and edit `ComicInfo.xml` fields (title, authors, series, volume/issue number, year, genres, summary, Manga RTL flag) and covers (including **Cover Studio** generation) with **atomic write-back** directly into `.cbz`, or repackage `.cbr` files to `.cbz` in one click from the queue or Local Folder Library.
- **Dedicated Online Comic & Manga Lookup (`MangaDex`, `AniList`, `ComicVine`, `Metron`):** fetch localized RU/EN titles, synopses, series/volume metadata, automatic Manga RTL flags, and exact per-volume/issue covers (preserving original aspect ratio) via keyless **MangaDex** and **AniList** plus opt-in **ComicVine** (free API key) and **Metron** (free account stored in OS keychain), with automatic comic-provider selection for `.cbz`/`.cbr`.
- **Comic Omnibus Merger:** combine multiple issues or chapters into a single `.cbz`, `.epub`, `.kepub.epub`, or `.pdf` volume with an automatic per-issue Table of Contents.
- **Libraries, Online Catalogs & Direct E-Reader Delivery:** index and organize comic folders in **Local Folder Libraries** (filter by **Comics**, view page counts & `RTL` badges, track reading status & shelves), optionally browse and download comics in **LitRes** and **OPDS**, and deliver directly to **Kobo** (with `KoboReader.sqlite` series/shelves), **Kindle**, **PocketBook**, **ONYX BOOX**, **KOReader**, and the built-in **Wi-Fi / QR & OPDS 1.2** server.

### 📖 Local INPX / FLibrary 7z Library Browser (freeLib-Style), Reading Tracker & Custom Shelves
- **Opt-in Library tab & multiple named INPX libraries:** enable **Library tab** in Settings and connect one or multiple named **INPX (ZIP)** or compressed **FLibrary 7z (`.inpx` + `.7z` + `covers/` / `images/` + JPEG XL)** collections on demand — each with its own isolated SQLite FTS5 cache, custom name, and one-click sidebar switching, plus JSON **Export / Import** of all library configurations (without secrets).
- **Compressed FLibrary 7z collections:** reads `.7z` archives via system `7z`/`7zz` (configurable per source), decodes **JPEG XL (`.jxl`)** covers and illustrations out of the box (`pillow-jxl-plugin`), displays annotations and covers in the preview card, and automatically reconstructs complete `.fb2` files with embedded binaries when queuing to Converter or sending to an e-reader.
- **Instant performance on 700,000+ book catalogs:** indexes standard Flibusta / Lib.rus.ec and custom `structure.info` `.inpx` archives into a local SQLite cache (schema v5 with `LIBID`) with **FTS5 full-text search**, precomputed author/series/genre/language summaries, covering indexes, and a warm memory-mapped read-only connection (`< 1 ms` tab switching).
- **Familiar two-pane navigation & alphabet bar:** browse by **Authors**, **Series**, **Genres** (with instant filtering and book counts), or **Search** (multi-field title/author/series/genre search), paired with a language filter, hide-deleted (`DEL=1`) toggle, and two-row `А–Я` / `* # A–Z` alphabet bar.
- **Hierarchical book tree, annotation & cover preview:** `Author → Series → Books` tree with high-contrast vector cascading checkboxes, ratings, sizes, dates, and genres; bottom pane displays clickable author/series/genre links, on-demand FB2 annotation, archive metadata, and book cover.
- **Reading tracker & custom shelves (`user_state.db`):** independent WAL-mode SQLite database isolated from `library_cache.sqlite` rebuilds, with deterministic `inpx:{libid}` keys and NFC/NFD `fp:{sha1_16}` fallback. Filter books by status (**All / Unread / Want to Read / Reading / Read / Dropped**) and custom shelves, track series completion with `[read / total]` badges, view theme-aware status markers alongside `✓ On reader`, rate books 1–5 stars, attach debounced personal notes, and use series context-menu actions (*Mark entire series as Read*, *Add unread series volumes to Converter*, *Clear series statuses*).
- **Syncable DB path, JSON backup & CSV export:** point `user_state.db` to an iCloud / Nextcloud / NAS folder in **Settings → Local Library**, export/import full JSON backups (**Merge** by `updated_at` or **Overwrite**), export reading lists to UTF-8 CSV (compatible with spreadsheets, Goodreads, and LiveLib), and manage custom shelves (name, color, delete).
- **Zero-unpack transfer & one-click Send to Reader:** send checked/selected books, an **entire series**, or **unread series volumes** directly to the Converter queue without unpacking ZIP archives, or convert and deliver straight to your e-reader in one click via the **Send to Reader** toolbar button or right-click menu.
- **Local Folder & Online Libraries (`Local Folder`, `LitRes`, `Author.Today`, `OPDS`):** add local folders of books and comics (`FB2`, `FB3`, `EPUB`, `MOBI/AZW3`, `DOCX`, `TXT`, `MD`, `CBZ`, `CBR`) with fast incremental scanning, embedded metadata extraction, media-type filtering, and FTS5 search right alongside LitRes, Author.Today, and OPDS sources.

### 📱 Dynamic Reader Tab & Native Ecosystem Drivers (MTP, USB, Kobo DB, reMarkable, WebDAV, SFTP, KOReader)
- **Zero-idle hot-plug detection:** connecting a physical e-reader (Kindle Scribe / Paperwhite 12 / Colorsoft over MTP, or mounted USB Kobo / PocketBook / ONYX BOOX) automatically reveals the **Reader** tab between Library and Converter using native OS events (macOS IOKit + `/Volumes`, Windows `WM_DEVICECHANGE`) — zero background polling and automatic hiding on disconnect.
- **Built-in native MTP engine (`core/mtp/` & `core/device_sync.py`):** zero external sync binaries required (`sync2kindle` / `s2k` completely removed). Uses native **Windows Portable Devices (WPD) COM** on Windows (`x64` & `ARM64`) and system **`libmtp`** on macOS to browse, upload, create nested folders (`documents/books`), skip unchanged books, transfer `.apnx` sidecars, save copies back to disk, and delete books with companion `.sdr`/`.apnx` cleanup.
- **Native Kobo DB driver (`core/kobo_db.py`):** automatically backs up `KoboReader.sqlite`, writes series metadata on the **first plug-in** (eliminating Kobo's double-plug cable reconnect), and populates Kobo shelves/collections by series and/or genre.
- **Native reMarkable, Wireless/NAS transports & Built-in Wi-Fi / QR + Mini-OPDS 1.2 Server (`core/remarkable_driver.py`, `core/network_delivery.py`, `core/lan_server.py`, `core/opds_feed.py`, `core/qr_code.py`):** deliver converted books via **reMarkable** (USB Web `10.11.99.1`, SSH/SFTP `xochitl` bundle, or HTTPS Cloud API), **WebDAV** (Nextcloud / Synology NAS / PocketBook / Boox), **SFTP** (system OpenSSH), **KOReader Wireless Push** (Calibre Wireless Device TCP/UDP protocol + HTTP push), or a **Wi-Fi / QR + OPDS** local server (one-shot or background in System Tray / Menu Bar with optional autostart) featuring an e-ink-friendly web shelf and a full **OPDS 1.2 + OpenSearch 1.1** feed over your local INPX cache & reading tracker shelves (KOReader, PocketBook, KyBook, Moon+ Reader) — zero new pip dependencies and OS Keychain/`keyring` secret storage.
- **`✓ On reader` highlighting:** books already present on the connected device are highlighted in emerald directly inside both the Converter queue and the INPX Library tree (with Unicode NFC/NFD normalization and transliteration-aware matching).

### ⚡ Next-Gen Conversion Engine & Output Formats
- **10 output formats without Calibre or KindleGen:** `EPUB2`, `EPUB3`, `KEPUB`, `KEPUB3`, native `AZW3` (with optional `.apnx` page sidecars & HuffDic/Standard compression), `KFX` / `AZW8` (LZMA compression), `PDF`, `TXT`, and `Markdown`.
- **Parallel multi-threaded batch conversion:** configurable worker pool (`Auto` or `1–8` concurrent `fb2cng` processes) with per-book live status (`⏳ Running`, `✓ Done`, `✕ Error`, `⊘ Cancelled`), instant cancellation, and one-click **Retry Failed**.
- **One-click `--debug` diagnostic reports:** generate `*_fbc-report.zip` archives directly from the table context menu for troubleshooting malformed books.
- **Resilient broken-FB2 parser:** handles missing `xmlns:l`, unescaped `&`, UTF-8 BOM, control characters, legacy `windows-1251` / `KOI8-R` encodings, and multi-book `.zip` archives without crashing.

### 🗂️ Batch Queue & Metadata Studio
- **Compact, focused workspace:** dynamically centered theme switcher in the header, centered drag-and-drop empty-state overlay inside the queue table, active preset & device profile readout in the converter toolbar, unified context-aware **Convert** / **Convert (N)** button, and a compact status filter dropdown (**All / Pending / Done / Errors / ⚠ Warnings**).
- **Inline table editing, resizable columns & extended metadata studio:** resize **Source File**, **Series**, **Title**, and **File Name** columns freely with automatic hover tooltips; edit Author, Series, Series #, and Book Title directly in the table, or open the two-tab **Edit Book** / **Batch Edit** dialogs to manage **FB2 Genres** (searchable FictionBook 2.1 taxonomy + custom tags + Add/Replace/Remove batch modes), **Language**, **Translator**, **Publisher**, **ISBN** (ISBN-10/13 validation), and **Annotation** (preserving rich XML when untouched).
- **Online Cover & Metadata Lookup (`FantLab`, `LitRes`, `Open Library`, optional `Google Books` & custom `OPDS`):** fetch missing covers, series, genres, annotations, translators, publishers, and ISBNs with a **Current → Found** comparison table (**Empty Only / All Found / Cover Only**), SHA-256 deduplicated cover gallery, and full Undo/Redo.
- **Series auto-numbering, row ordering & Full Undo / Redo (`QUndoStack`):** auto-number selected books (`1, 2, 3…`), sort columns, reorder rows (`Alt+↑` / `Alt+↓`), and undo/redo every metadata edit, lookup, cover change, reorder, or removal (`Cmd/Ctrl+Z`, `Shift+Cmd+Z` / `Ctrl+Y`).
- **Pre-flight diagnostics, Book Structure Inspector, Interactive TOC Editor, Batch Spam Cleaner + Custom Rules Manager, Text Typography Corrector & Auto-Repair:** import checks flag XML defects, missing covers, or empty metadata with a `⚠` badge; **Book Inspector...** shows XML status, an interactive **Table of Contents (TOC) editor** (rename, merge, split at any paragraph/subtitle, indent/outdent hierarchy, reorder, delete sections with orphan image cleanup, and in-dialog undo), footnote counts, embedded images (`> 2 MB` / corrupted detection), a **Cleaner** tab with a **Rules...** manager (`user_rules.json`, ReDoS-safe custom regexes, live pattern tester, JSON import/export) plus a right-click **Clean → Review... / All / High Confidence** submenu for single and batch queue selections with a per-book tabbed review dialog, and a **Typography** tab (OCR broken-paragraph & hyphen-wrap merging, dialogue dash normalization, spaces/ellipses/guillemets cleanup, and homograph-free Russian yofication with Before/After preview) — all flowing into non-destructive session overlays (with single-step Undo/Redo & live OPDS sync), atomic `.fb2`/`.zip` write-back, or cleaned `.fb2` export, alongside one-click **Repair & Optimize FB2**.
- **Source File Organizer (without conversion) & FB2 Omnibus Merger:** copy or move source books into **Author / Series / File**, **Author / File**, or **Flat** layouts with a live **Before → After** preview table, or merge multiple books into a single valid **FB2 Omnibus** volume.
- **Queue deduplication, skip existing & Cover Studio (+ optional AI backgrounds):** flag logical duplicates with one-click **Remove duplicates**, toggle **Skip existing** (`↷ Skipped`), replace covers with `600×900 px` LANCZOS auto-fit, or generate typographic covers in **Cover Studio** (6 templates including **Art Poster**, 6 palettes + custom hex pickers, deterministic per-series colors, live E Ink simulation, optional AI background art via ComfyUI / Automatic1111 / OpenAI Images with automatic **E Ink Contrast Guard**, batch apply, and `.fbcpreset.json` persistence).

### 🎨 Visual CSS & Live Book Preview
- **Complete visual stylesheet builder (`ebook_styles.css`) & Base Font Size:** configure body/title/author/drop-cap fonts (or `None` to use e-reader system fonts), **Base font size** (`Default (reader)` or `8pt–24pt` with proportional heading/indent scaling and live page reflow), heading hierarchy (`H1–H5`), paragraph alignment & indents, drop caps, annotations (Justify by default), epigraphs, poems, footnotes (background & border), illustration widths, and PDF page frames.
- **Display-aware E Ink color palettes:** color pickers and shade lists automatically adapt to the selected device / Reader Display profile and Grayscale mode (16-level B&W E Ink Carta with paper contrast feedback, Kaleido 3, Gallery 3, plus monochrome footnote background filtering).
- **Built-in User Font Manager:** install custom `.ttf`, `.otf`, `.woff`, and `.woff2` fonts via **+ Add Font...** or Drag & Drop with magic-byte validation and instant picker/preview refresh.
- **Two-page book-spread live preview & E Ink simulation:** renders your selected book as a realistic spread — full-bleed cover with spine shadow on the left page and title, annotation, epigraph, and opening chapter on the right — inside a native web view (**WKWebView** on macOS, **Edge WebView2** on Windows) with live **Simulate E Ink Display** toggle (**Carta 1200/1300**, **16-level Dithered B&W**, **Kaleido 3**, **Gallery 3**).

### 📱 Device Presets, Template Builders & Watch Folders
- **8 built-in e-reader presets + custom shareable bundles (`.fbcpreset.json`):** switch conversion + CSS + Cover Studio configurations in one click or share presets safely (SMTP secrets and local paths are automatically stripped).
- **Visual drag-and-drop template builders:** build Go templates visually using draggable metadata pills (`Last Name`, `First Name`, `Series`, `Series Abbr`, `Series #`, `Title`, `Format`) for both **Output filenames** and **E-reader library titles** (`metainformation.title_template`).
- **Multi-Folder Watch Mode with Book Preparation, Loop Protection & System Tray / macOS Menu Bar:** monitor multiple folders simultaneously for `.fb2`, `.zip`, `.epub`, `.docx`, `.txt`, `.md`, `.mobi`, `.prc`, `.azw`, and `.azw3` — each with its own preset, delivery target (folder, native USB/MTP, or 20 MB batched SMTP), optional **Auto-Repair**, **Auto-Clean**, **Auto-Typography**, confidence-gated **Auto-Enrich**, and **Cover Studio fallback**, plus 3-layer loop protection (ignoring nested custom output dirs, `status="generated"` tracking in `watch_state.json`, and in-place overwrite guards).

### 🎙️ Optional AI Layer, Local TTS → `.m4b` Audiobooks, Spoiler-Free X-Ray & Headless CLI
- **Local TTS Audiobook Export (`.m4b` with chapters & voice cloning):** narrate any book in the queue locally using **9 TTS engines** (`Kokoro-FastAPI/OpenAI`, `Qwen3-TTS`, `F5-TTS Russian`, `Chatterbox Multilingual`, `XTTS v2`, `Piper ONNX`, `Silero`, `Edge-TTS`, and OS TTS) with chapter selection, a **Voice Cloning Profiles Manager** (`VoiceProfilesDialog`), **Piper ONNX Voice Manager**, **Local TTS Server Wizard** (`docker-compose.yml` generator), and automatic Cover Studio artwork.
- **Spoiler-Free X-Ray Glossary & Word Wise:** sequential chapter-by-chapter analysis via local (`Ollama` / `LM Studio`) or cloud LLMs (`OpenAI`, `OpenRouter`, `Google Gemini`) or fast offline mode, cached in `ai_cache.sqlite`, embedded into EPUB/KEPUB/AZW3/KFX/PDF, and exported to native Kindle `XRAY.entities.<ASIN>.asc`.
- **Opt-in `AI & Plugins` category & Qt-free Linux Headless CLI (`fbc_cli.py`):** all AI features are disabled by default and store API keys in OS Keychain / `keyring` with SSRF protection (see [AI Guide (EN)](docs/AI_GUIDE_EN.md) / [AI-гид (RU)](docs/AI_GUIDE_RU.md)); `fbc_cli.py` (`convert`, `watch`, `serve`, `ai-check`, `xray`, `tts`) runs on Linux servers, Docker, and NAS with minimal `requirements-headless.txt`.

### 🖥️ Native Desktop Experience, Auto-Updates & Security
- **Built-in GitHub Releases auto-updater (SHA-256 verified):** checks `releases/latest/download/version.json` via CDN (no API rate limits), detects OS & CPU architecture (`macos-arm64`, `macos-x64`, `windows-x64`, `windows-arm64`), verifies **SHA-256** checksums, and applies updates natively (`/SILENT /AUTORESTART=1` on Windows; auto-mounted `.dmg` in Finder on macOS).
- **2 theme families × 3 appearance modes & bilingual UI:** **Modern** and **Golden** external QSS themes with **Auto / Light / Dark** crossfade switching and instant **English / Russian** localization via `locales/*.json`.
- **Clean, verified `fb2cng` auto-setup & hardened security:** zero third-party binaries bundled; OS-native secret storage (macOS Keychain via `stdin`, Windows Credential Manager via `keyring`), atomic writes (`fsync` + `os.replace`) with `.bak` recovery, zip-bomb / decompression-bomb / path-traversal / XXE guards, `certifi`-backed TLS verification, and opt-in **Debug** diagnostic logging (`fbc_gui.log` + separate `fbc_gui_crash.log` via `faulthandler`).

---

## How It Works

```mermaid
flowchart LR
    A[Local INPX & Folder Libraries / FB2 / FB3 / EPUB / MOBI / AZW3 / DOCX / MD / TXT / CBZ / CBR / Watch Folders] --> B[Background Import<br/>Built-in Importers & Resilient XML/Comic Parser]
    B --> C[Metadata, Online Lookup & Omnibus Studio<br/>Books & Comics • Book Inspector • Undo/Redo • Atomic Write-Back]
    C --> D[Visual CSS, E Ink Optimizer & Template Studio<br/>Base Font Size • 2-Page Live Preview • 8 Device Presets]
    D --> E{Conversion Engine<br/>fb2cng Auto-Manager + Built-in CBZ/CBR Converter}
    E --> F[Parallel Workers<br/>EPUB2/3 • KEPUB • AZW3 • KFX • Fixed-Layout EPUB/PDF • TXT • MD]
    F --> G[Source / Custom Folder]
    F -. Optional .-> H[Built-in Native USB/MTP • Kobo/reMarkable • Wi-Fi/OPDS • SMTP]
```

---

## Detailed Reference

<details>
<summary><strong>📥 Supported Input Formats (10 formats, zero extra dependencies)</strong></summary>

| Format | Extensions | Atomic Write-Back | Highlights |
| :--- | :--- | :---: | :--- |
| **FictionBook 2** | `.fb2`, `.fb2.zip`, `.zip` | ✅ `.fb2` / `.zip` | Resilient broken-XML recovery, multi-book ZIP archives, Book Inspector & Auto-Repair, Omnibus merger |
| **FictionBook 3** | `.fb3`, `.fb3.zip` | ✅ `.fb3` (metadata + cover) / ❌ `.fb3.zip` read-only | Built-in OPC/ZIP importer (`description.xml`, `body.xml`, notes, images, cover, DRM detection, fast INPX/OPDS preview & cover extraction) |
| **EPUB 2 / EPUB 3** | `.epub` | ✅ OPF + cover (OCF) | OPF 2.0/3.0 metadata, 4-level cover discovery, `nav.xhtml`/`toc.ncx` TOC, EPUB 3 footnotes, DRM detection |
| **MOBI / PRC / AZW / AZW3** | `.mobi`, `.prc`, `.azw`, `.azw3`, `.mobi.prc` | ❌ Read-only | PalmDB (`BOOK`/`MOBI`, `TEXt`/`REAd`), LZ77 & HUFF/CDIC, EXTH metadata, images, KF8 `FDST`, DRM detection |
| **Word Document** | `.docx` | ✅ `docProps/core.xml` | Heading styles, formatting, lists, tables, embedded images, footnotes/endnotes |
| **Markdown** | `.md` | ✅ YAML frontmatter | YAML frontmatter, headings, code blocks, tables, footnotes (`[^1]`), path-traversal-guarded local images |
| **Plain Text** | `.txt` | ❌ Read-only | Auto-detects `UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`, infers author/title from filename, chapter splitting |
| **Comic Book ZIP / RAR** | `.cbz`, `.cbr` | ✅ `.cbz` (`ComicInfo.xml` + cover) / ❌ `.cbr` read-only | Natural page sorting, one-click `.cbr` → `.cbz`, **Comic Omnibus** (`.cbz`/`.epub`/`.kepub.epub`/`.pdf` with per-issue TOC), local INPX & Cover Studio support, direct reader/Kobo DB/KOReader/LAN/OPDS delivery, Watch Folder & CLI support, opt-in LitRes/OPDS comics, and Fixed-Layout EPUB/KEPUB & PDF conversion with E Ink optimization, margin trimming, and Manga RTL |

</details>

<details>
<summary><strong>📄 Supported Output Formats (10 formats)</strong></summary>

| Format | Extension | Highlights |
| :--- | :--- | :--- |
| **EPUB 2 / EPUB 3** | `.epub` | Standard & modern EPUB with popup footnotes, embedded fonts, and title class patching |
| **KEPUB / KEPUB 3** | `.kepub.epub` | Kobo-enhanced EPUB with Kobo sentence spans and native popup footnotes |
| **AZW3** | `.azw3` | Native Kindle AZW3 (no KindleGen), `None / Standard / HuffDic` compression, optional `.apnx` page numbers |
| **KFX / AZW8** | `.kfx` / `.azw8` | Modern Kindle Enhanced Typesetting format with optional `LZMA` compression and vector SVG support |
| **PDF** | `.pdf` | Page-sized PDF output using configured screen dimensions, DPI, and optional page margin frame |
| **TXT / Markdown** | `.txt` / `.md` | Clean plain-text or Markdown export with `Placeholder / External / Embedded` image modes |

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
| `Cmd+O` / `Ctrl+O` | Add book files (`.fb2`, `.zip`, `.epub`, `.mobi`, `.azw3`, `.docx`, `.md`, `.txt`) |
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
fbc-gui/
├── fbc_gui.py              # Thin MainWindow coordinator, menu actions, QFileOpenEvent & app entry point
├── fbc_cli.py              # Qt-free Headless CLI for Linux / Docker / NAS (convert, watch, serve, ai-check, xray, tts)
├── requirements-headless.txt # Minimal runtime dependencies without PyQt6
├── pyproject.toml          # Unified ruff lint configuration (E9, F, I, B, UP)
├── core/
│   ├── version.py          # Single source of truth for app version, build number & metadata
│   ├── ai/                 # Optional intelligent layer (SSRF-safe HTTP, ai_cache.sqlite, LLM/Image adapters, X-Ray/Word Wise, TTS -> M4B)
│   ├── fb2/                # Domain FB2 package (common, xml_io, templates, metadata, diagnostics, cleaner, cleaner_rules, structure_editor, typography, converter, organizer, omnibus)
│   ├── fb2_processor.py    # Backward-compatible facade re-exporting core/fb2/*
│   ├── epub_importer.py    # Zero-dep EPUB 2/3 -> FB2 2.1 importer, DRM check & atomic OCF OPF/cover write-back
│   ├── doc_importer.py     # Zero-dep DOCX / Markdown / TXT -> FB2 2.1 importer & atomic DOCX/MD write-back
│   ├── mobi_importer.py    # Zero-dep MOBI / PRC / AZW / AZW3 PalmDB/LZ77/HUFF-CDIC/KF8 importer & DRM check
│   ├── mtp/                # Native MTP engine package (models, macos_libmtp, windows_wpd, session)
│   ├── device_sync.py      # Built-in native MTP/USB book delivery, mounted-folder sync & USB reader detection
│   ├── kobo_db.py          # Native KoboReader.sqlite driver (first-plug series metadata & auto-shelves)
│   ├── remarkable_driver.py# Native reMarkable delivery (USB Web 10.11.99.1, SSH/SFTP xochitl, HTTPS Cloud API)
│   ├── network_delivery.py # Zero-dep WebDAV, OpenSSH SFTP, and KOReader Wireless Push (TCP/UDP + HTTP) drivers
│   ├── lan_server.py       # Built-in one-shot Wi-Fi / LAN HTTP + OPDS 1.2 server (e-ink web shelf, Range/HEAD, LRU cache)
│   ├── opds_feed.py        # Zero-dependency OPDS 1.2 (Atom 1.0 XML) & OpenSearch 1.1 generator over INPX & user_state
│   ├── qr_code.py          # Zero-dependency ISO/IEC 18004 QR code generator (Byte mode, ECC-M, versions 1-10)
│   ├── reader_monitor.py   # Hot-plug USB/MTP e-reader monitor (macOS IOKit / Windows WM_DEVICECHANGE)
│   ├── cover_studio.py     # Offline typographic cover generator (6 templates, series palettes, E Ink profiles)
│   ├── cover_ai.py         # Optional AI cover background generator (ComfyUI/A1111/OpenAI) & E Ink Contrast Guard
│   ├── image_optimizer.py  # Extensible E Ink image optimization profiles & preview display simulation
│   ├── watch_folder.py     # Isolated multi-folder, multi-format Watch Folder with loop protection & book prep
│   ├── notifier.py         # Native macOS & Windows batch notifications
│   ├── autostart.py        # Cross-platform login autostart (LaunchAgents / Windows HKCU Run)
│   ├── fbc_manager.py      # OS PATH discovery, --version & MD5/SHA256 check, GitHub auto-download
│   ├── metadata_lookup.py  # Online cover & metadata lookup (FantLab, LitRes, Open Library, Google Books, OPDS)
│   ├── fb2_genres.py       # Canonical FictionBook 2.1 genre groups, normalization & i18n lookup
│   ├── workers.py          # Background workers (Import, Convert, TestEmail, DeviceSync, MetadataLookup, CoverFetch)
│   ├── config.py           # Atomic settings.json/config.yaml sync, device profiles, Keychain/keyring
│   ├── css_preview.py      # ebook_styles.css parser/generator & modular 2-page book-spread HTML preview
│   ├── presets.py          # User & bundled *.fbcpreset.json manager (includes cover_studio_spec, strips secrets)
│   ├── email_sender.py     # certifi-verified SMTP SSL/STARTTLS sender with 20 MB batching
│   ├── undo_commands.py    # QUndoStack commands for metadata, covers, removals & reordering
│   ├── updater.py          # GitHub Releases auto-updater, semver, host allowlist, SHA-256 verify & OS installers
│   ├── inpx_library.py     # Local INPX catalog parser, SQLite FTS5 cache & zero-unpack archive resolver
│   ├── user_state.py       # Independent WAL SQLite user_state.db (reading tracker, shelves, JSON/CSV export)
│   ├── i18n.py             # External JSON localization loader
│   └── logger.py           # Application logger & Debug crash/thread-dump diagnostics
├── ui/
│   ├── controllers/        # MainWindow controllers (library, reader, settings, presets, preview, queue, conversion, tray, updates)
│   ├── dialogs/            # Modular themed dialogs (common, progress, book_edit, cleaner_rules, cover_studio, metadata_lookup, inspector, organizer, watch_folder, setup_update)
│   ├── theme.py            # External QSS theme registry, PillSelector, ColorPicker, TemplateBuilder
│   ├── widgets.py          # Custom widgets (RoundedRowDelegate with format badges, ThemeToggleWidget, SegmentedTabBar)
│   ├── native_webview.py   # Isolated WKWebView (macOS) / Edge WebView2 (Windows) / fallback renderer
│   └── pages/              # Library, Reader, Converter, Styles, Preview, Settings (sectioned), About views
├── icons/                  # System Tray (Windows) & Menu Bar template icons (macOS)
├── themes/                 # modern_{dark,light}.qss & golden_{dark,light}.qss
├── locales/                # en.json & ru.json
├── presets_defaults/       # 8 built-in device presets
├── cleaner_rules_defaults/ # Built-in RU/EN ad/spam & watermark cleaner rules
├── docs/                   # Bilingual User Guides (EN/RU) & Release Notes
├── fonts/                  # PT Astra Serif & Pomorsky Unicode + OFL-1.1.txt
├── vignettes/              # 20 E Ink-ready monochrome CC0 SVG book vignettes + LICENSE.txt
└── tests/                  # 550 CI unit tests across importers, cleaner, custom rules, structure editor, typography, MTP, Kobo DB, reMarkable, WebDAV/SFTP/KOReader, LAN/QR + OPDS server, Watch Folder, INPX, user_state, AI foundation, Cover AI, X-Ray/Word Wise, TTS -> M4B, Headless CLI, controllers, UI, and workers
```

</details>

---

## Download & Installation

Native prebuilt installers for all **4 supported platforms** are built automatically via GitHub Actions matrix builds with `SHA256SUMS.txt` and `version.json` integrity manifests:

| Platform | Architecture | Installer |
| :--- | :--- | :--- |
| **macOS** | Apple Silicon (`ARM64`) | `FBC_GUI_v*_macos_arm64.dmg` |
| **macOS** | Intel (`x64`) | `FBC_GUI_v*_macos_x64.dmg` |
| **Windows** | Intel / AMD (`x64`) | `FBC_GUI_Setup_v*_win_x64.exe` |
| **Windows** | ARM (`ARM64`) | `FBC_GUI_Setup_v*_win_arm64.exe` |

- 🌐 **Official Website & Guides:** **[https://pashka.eu/fbc_gui/](https://pashka.eu/fbc_gui/)**
- 📦 **Direct Installer Downloads:** **[GitHub Releases](https://github.com/PDykun/fbc-gui/releases)**
- 🔄 **In-App Updates:** once installed, FBC GUI checks GitHub Releases automatically (or via **Help → Check for Updates...**), verifies the **SHA-256** checksum, and installs the matching build for your OS and architecture.

### Package Managers (Homebrew & WinGet)
- **macOS (Homebrew Cask — automatically installs `libmtp` for MTP readers):**
  ```bash
  brew tap pdykun/tap
  brew install --cask pdykun/tap/fbc-gui
  ```
- **Windows (WinGet — x64 & ARM64):**
  ```powershell
  winget install PDykun.FBCGUI
  ```

> [!NOTE]
> **No third-party binaries bundled:** `fb2cng` (`fbc` / `fbc.exe`) is intentionally excluded from this repository and from all installers. On first launch, FBC GUI automatically locates it in your system `PATH` or downloads and verifies the matching release from [rupor-github/fb2cng](https://github.com/rupor-github/fb2cng). MTP/USB reader delivery is built directly into FBC GUI (on macOS, MTP mode uses the `libmtp` system library via `brew install libmtp`).

---

## Running from Source

### Prerequisites
- **Python 3.11+** (tested on Python 3.12 on macOS and Windows)
- **Optional:** `lxml` (`pip install lxml`) speeds up recovery of severely malformed FB2 files; without it, FBC GUI falls back cleanly to Python's built-in `xml.etree.ElementTree`.

### Setup & Launch
```bash
git clone https://github.com/PDykun/fbc-gui.git
cd fbc-gui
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

- **FBC GUI** source code is licensed under the **[GNU General Public License v3.0](LICENSE)**.
- **Bundled Fonts** (distributed as separate unmodified assets under their own open font license, not relicensed under GPLv3 — full license text in **[fonts/OFL-1.1.txt](fonts/OFL-1.1.txt)**):
  - **PT Astra Serif** (`fonts/PT-Astra-Serif_*.ttf`) — Copyright © 2016 JSC «RPA RusBITech» (designed by A. Korolkova & I. Chaeva, ParaType Ltd), licensed under the **SIL Open Font License 1.1 (OFL-1.1)** with Reserved Font Name `PT Astra Serif`.
  - **Pomorsky Unicode** (`fonts/PomorskyUnicode.otf`) — Copyright 1999–2000 Nikita Simmons; Copyright 2015 Aleksandr Andreev and Nikita Simmons (Church Slavonic Initiative / Ponomar Project), licensed under the **SIL Open Font License 1.1 (OFL-1.1)**.
- **Bundled Book Vignettes** (`vignettes/*.svg`) — original monochrome vector book ornaments dedicated to the public domain under **CC0 1.0 Universal** (see **[vignettes/LICENSE.txt](vignettes/LICENSE.txt)**).
- **fb2cng (`fbc`)** — external third-party converter ([rupor-github/fb2cng](https://github.com/rupor-github/fb2cng), GPL-3.0). Not bundled with FBC GUI; located on the user's system or downloaded on demand from GitHub.
