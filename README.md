<div align="center">

# 📚 FBC GUI

**Cross-platform desktop e-book studio: multi-format converter (`FB2`, `EPUB`, `MOBI/AZW3`, `DOCX`, `MD`, `TXT`), local INPX library browser, visual CSS & E Ink studio & native MTP/USB e-reader hub powered by [`fb2cng`](https://github.com/rupor-github/fb2cng)**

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

**FBC GUI** is a fast, native desktop studio (**macOS Apple Silicon & Intel**, **Windows x64 & ARM64**) built around the next-generation [`fb2cng`](https://github.com/rupor-github/fb2cng) converter. Instead of juggling separate INPX catalogers, raw YAML configs, hand-edited CSS, command-line flags, third-party sync utilities, or heavy library managers, FBC GUI brings together **built-in zero-dependency multi-format importers (`FB2`, `FB2.ZIP`, `EPUB 2/3`, `MOBI/PRC/AZW/AZW3`, `DOCX`, `Markdown`, `TXT`) with DRM detection, color-coded format badges & atomic metadata write-back**, an **opt-in local INPX Library browser (freeLib-style, 700k+ books with instant SQLite FTS5 search & one-click Send to Reader)**, a **dynamic Reader tab & built-in native MTP/USB delivery (Windows WPD COM & macOS `libmtp` with zero external sync binaries and `'On reader'` highlighting)**, a **visual typography editor with base font size (`8pt–24pt`), display-aware E Ink color palettes & two-page book-spread preview**, **E Ink image optimization**, **Cover Studio**, **multi-folder Watch Folder automation with System Tray / macOS Menu Bar**, **batch metadata, online lookup & FB2 Omnibus merging with full Undo/Redo**, **drag-and-drop filename & title template builders**, **8 one-click e-reader presets**, **Homebrew Cask & WinGet packaging**, and **SHA-256 verified in-app updates** — all in a single clean interface.

> [!TIP]
> **Official project website, screenshots & full visual guide (EN / RU):** **[https://pashka.eu/fbc_gui/](https://pashka.eu/fbc_gui/)**

---

## Screenshots

*All screenshots automatically adapt to your GitHub theme (Modern Dark / Modern Light).*

### Local INPX Library
*freeLib-style browser (700k+ books, alphabet bar, annotation & cover)*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-library-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-library-light-en.webp">
  <img alt="FBC GUI — Local INPX Library Browser" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-library-dark-en.webp" width="850">
</picture>

### Styles Studio
*Visual CSS editor, base font size & display-aware E Ink palettes*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-light-en.webp">
  <img alt="FBC GUI — Visual CSS & E Ink Styles Studio" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp" width="850">
</picture>

### Live Book Preview
*Two-page spread with full-bleed cover & E Ink simulation*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-light-en.webp">
  <img alt="FBC GUI — Live Two-Page Book Preview" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp" width="850">
</picture>

### Settings & Delivery
*10 output formats, visual template builders, Watch Folders & built-in USB/MTP sync*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-light-en.webp">
  <img alt="FBC GUI — Settings, Presets & Device Delivery" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp" width="850">
</picture>

*More interactive dark/light comparisons (including the **Golden** theme, dynamic **Reader** tab, and feature dialogs) are available on [pashka.eu/fbc_gui](https://pashka.eu/fbc_gui/).*

---

## Why FBC GUI? (Comparison with Similar & Adjacent Programs)

Most e-book preparation workflows force you to stitch together multiple tools across three separate niches:

- **INPX Catalogers ([freeLib](https://github.com/petrovvlad/freeLib), [MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib)):** great at browsing Flibusta/Lib.rus.ec dumps, but MyHomeLib is Windows-only, and neither offers native `fb2cng` KFX/KEPUB3 conversion, multi-format importers (`EPUB`, `MOBI/AZW3`, `DOCX`, `MD`, `TXT`), visual CSS/E Ink palettes, live 2-page previews, Cover Studio, or native MTP device management.
- **Heavy Library Managers ([Calibre](https://calibre-ebook.com/)):** powerful universal library manager with a huge plugin ecosystem, but duplicates books into its own database folder, uses a generic HTML conversion pipeline (KFX requires the KFX Output plugin + Amazon Kindle Previewer 3), lacks a native INPX browser, and has no live E Ink display palettes/simulation or visual drag-and-drop template builders.
- **CLI Engines, Web Wrappers & Format Specialists ([`fb2cng`](https://github.com/rupor-github/fb2cng) CLI, [`fb2cng-web`](https://github.com/asm0dey/fb2cng-web), [`freeLib-Web`](https://github.com/Kwull/freeLib-Web), [Sigil](https://sigil-ebook.com/), [Kepubify](https://pgaskin.net/kepubify/)):** raw `fb2cng` CLI produces best-in-class typography from FB2 but accepts FB2 only and requires hand-editing YAML, CSS, and Go templates; Docker web wrappers target LAN servers rather than a native desktop workflow with USB/MTP sideloading; [Sigil](https://sigil-ebook.com/) is a dedicated EPUB 2/3 code editor (no FB2/MOBI/KFX conversion, INPX, or e-reader sync); and [Kepubify](https://pgaskin.net/kepubify/) is a fast CLI utility focused strictly on EPUB → KEPUB for Kobo.

| Capability | **FBC GUI** | [freeLib](https://github.com/petrovvlad/freeLib) | [MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib) | [Calibre](https://calibre-ebook.com/) | Raw [`fb2cng`](https://github.com/rupor-github/fb2cng) CLI | [Sigil](https://sigil-ebook.com/) / [Kepubify](https://pgaskin.net/kepubify/) *(Adjacent)* |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Native cross-platform desktop** (macOS Silicon/Intel & Windows x64/ARM64) | ✅ macOS & Windows | ✅ Qt (Win/Mac/Linux) | ❌ Windows only | ✅ Win/Mac/Linux | ✅ CLI binary | ✅ Sigil (GUI) / CLI (Kepubify) |
| **Multi-format input** (`FB2`, `EPUB 2/3`, `MOBI/PRC/AZW/AZW3`, `DOCX`, `MD`, `TXT`) | ✅ All built-in (zero extra deps, DRM check) | ⚠️ FB2 / EPUB catalog | ⚠️ FB2 / INPX catalog | ✅ Broad format support | ❌ FB2 / FB2.ZIP only | ⚠️ EPUB only |
| **Local INPX Library browser** (700k+ books, Authors/Series/Genres/Search, alphabet bar, annotation & cover, zero-unpack) | ✅ Opt-in SQLite FTS5 (< 1 ms) | ✅ Built-in (+ OPDS/Web) | ✅ Built-in (+ metabib) | ❌ No native INPX browser | ❌ None | ❌ None |
| **Native `fb2cng` output** (`EPUB2/3`, `KEPUB/3`, `AZW3`, `KFX/AZW8`, `PDF`, `TXT`, `MD`) | ✅ All 10 formats | ⚠️ EPUB, AZW3, MOBI (no KFX/KEPUB) | ⚠️ External converter scripts | ⚠️ Generic pipeline; KFX needs plugin + Kindle Previewer 3 | ✅ CLI flags | ⚠️ EPUB (Sigil) / KEPUB only (Kepubify) |
| **Zero-config engine setup** (auto-detect, checksum verify & GitHub download) | ✅ Automatic (`fbc`) | ⚠️ Bundled/legacy tools | ❌ Manual external tools | ⚠️ Built-in + plugins | ❌ Manual | ✅ Standalone |
| **Visual CSS studio, base font size (`8pt–24pt`), display-aware E Ink palettes & live 2-page preview** | ✅ Live controls + WKWebView / WebView2 | ❌ Manual CSS / no live preview | ❌ None | ⚠️ Raw CSS box; preview after convert | ❌ Manual CSS | ⚠️ Code + live EPUB preview (Sigil only) |
| **E Ink image optimization & display simulation** (Carta, 16-gray, Kaleido 3, Gallery 3) | ✅ Built-in + live E Ink toggle | ❌ None | ❌ None | ❌ None | ⚠️ Basic resize / grayscale | ❌ None |
| **Visual drag-and-drop template builder** (`output_name` & `title_template`) | ✅ Pill timeline | ⚠️ String templates | ⚠️ String templates | ⚠️ Python templates | ❌ Hand-written Go | ❌ None |
| **Batch metadata, online lookup** (`FantLab`, `LitRes`, `Open Library`, `Google Books`, `OPDS`) **& atomic source write-back** | ✅ Inline + Undo/Redo + write-back (`.fb2`/`.zip`/`.epub`/`.docx`/`.md`) | ❌ Read-only catalog | ⚠️ DB-only edits | ✅ Lookup (writes to own DB copy) | ❌ External tools | ⚠️ EPUB metadata editor (Sigil) |
| **Book Structure Inspector, FB2 Auto-Repair, Cover Studio & Omnibus Merger** | ✅ All built-in | ❌ None | ❌ None | ⚠️ Via plugins (e.g. EpubMerge) | ❌ None | ⚠️ EPUB validation (Sigil) |
| **Device profiles + shareable Settings+CSS+Cover presets** (`.fbcpreset.json`) | ✅ 8 built-in + custom | ⚠️ Export profiles | ❌ None | ⚠️ Separate profiles | ❌ Manual YAML | ❌ None |
| **Multi-folder Watch Folder mode + System Tray / macOS Menu Bar** | ✅ Multi-folder, multi-format, loop-safe | ❌ None | ❌ None | ⚠️ Single auto-add folder into DB | ❌ External scripts | ❌ None |
| **Built-in native USB/MTP delivery, Dynamic Reader tab, `'On reader'` badges & SMTP** | ✅ Native WPD/`libmtp` (no external sync tool) + Reader tab + 20 MB SMTP | ⚠️ Folder export + email | ⚠️ Folder export | ✅ USB/MTP + SMTP | ❌ External tools | ❌ None |
| **Package managers & SHA-256 in-app auto-updates** | ✅ Homebrew Cask, WinGet & SHA-256 updater | ⚠️ Manual downloads | ⚠️ Manual downloads | ✅ Homebrew/WinGet | ✅ Manual / Go | ✅ Homebrew/WinGet (Sigil) |
| **100% local & private** (no forced library copy, no cloud uploads) | ✅ Local files (optional cache) | ✅ Local files | ✅ Local files | ⚠️ Own DB copy | ✅ Local files | ✅ Local files |

---

## Key Features

### 📥 Multi-Format Input, Format Badges & Atomic Write-Back
- **Zero-dependency built-in importers (9 input formats):** add `.fb2`, `.fb2.zip`/`.zip`, `.epub` (EPUB 2 & EPUB 3), `.mobi`, `.prc`, `.azw`, `.azw3` (including double extensions like `.mobi.prc`), `.docx`, `.md`, and `.txt` via Drag & Drop, **Add Files**, folder import, or Watch Folders — all strictly in-app without hijacking OS file associations.
- **EPUB 2 / EPUB 3 (`core/epub_importer.py`):** extracts OPF 2.0/3.0 metadata (title, authors, translators, language, publisher, ISBN, description, genres, `belongs-to-collection` & `calibre:series`), 4-level cover discovery, `nav.xhtml` / `toc.ncx` chapter titles, lists, tables, blockquotes, embedded images, and EPUB 3 footnotes (`noteref`/`footnote` → `<body name="notes">`), with DRM detection (`META-INF/rights.xml` & `META-INF/encryption.xml`, allowing standard font obfuscation) and **atomic OCF write-back** (`mimetype` first `ZIP_STORED` + `testzip()`).
- **MOBI / PRC / AZW / AZW3 (`core/mobi_importer.py`):** binary PalmDB (`BOOK`/`MOBI` & `TEXt`/`REAd`) parser supporting uncompressed, PalmDOC LZ77, and HUFF/CDIC streams, trailing-entry stripping (`extra_data_flags`), EXTH metadata, covers & embedded images (`recindex` / `kindle:embed:`), KF8 `FDST` flows, and automatic DRM detection (`encryption_type != 0`).
- **DOCX, Markdown & TXT (`core/doc_importer.py`):** parses Word `.docx` metadata (`docProps/core.xml`, `app.xml`), heading styles, formatting, lists, tables, images, and footnotes/endnotes with **atomic write-back to `docProps/core.xml`**; Markdown YAML frontmatter, headings, code blocks, tables, footnotes (`[^1]`), and path-traversal-guarded local images with **atomic YAML frontmatter write-back**; and TXT encoding auto-detection (`UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`) with chapter splitting.
- **Color-coded format badges & unified UI:** compact format badges (`FB2`, `FB2.ZIP`, `EPUB`, `EPUB3`, `MOBI`, `AZW3`, `DOCX`, `MD`, `TXT`) appear in the top-right corner of the **Source File** column; context menus and dialogs are format-neutral (**Book Inspector...**, **Save Metadata to Source File**, **Organize / Rename Source Files...**), while FB2 auto-repair is safely scoped to `.fb2`/`.zip`.

### 📖 Local INPX Library Browser (freeLib-Style), Reading Tracker & Custom Shelves
- **Opt-in Library tab:** enable **Library tab** at the top of Settings to add a dedicated **Library** view next to Converter, with an integrated `.inpx` connection bar (**Choose INPX...**, **Reindex**, and collection status).
- **Instant performance on 700,000+ book catalogs:** indexes standard Flibusta / Lib.rus.ec and custom `structure.info` `.inpx` archives into a local SQLite cache (`library_cache.sqlite`, schema v5 with `LIBID`) with **FTS5 full-text search**, precomputed author/series/genre/language summaries, covering indexes, and a warm memory-mapped read-only connection (`< 1 ms` tab switching).
- **Familiar two-pane navigation & alphabet bar:** browse by **Authors**, **Series**, **Genres** (with instant filtering and book counts), or **Search** (multi-field title/author/series/genre search), paired with a language filter, hide-deleted (`DEL=1`) toggle, and two-row `А–Я` / `* # A–Z` alphabet bar.
- **Hierarchical book tree, annotation & cover preview:** `Author → Series → Books` tree with high-contrast vector cascading checkboxes, ratings, sizes, dates, and genres; bottom pane displays clickable author/series/genre links, on-demand FB2 annotation, archive metadata, and book cover.
- **Reading tracker & custom shelves (`user_state.db`):** independent WAL-mode SQLite database isolated from `library_cache.sqlite` rebuilds, with deterministic `inpx:{libid}` keys and NFC/NFD `fp:{sha1_16}` fallback. Filter books by status (**All / Unread / Want to Read / Reading / Read / Dropped**) and custom shelves, track series completion with `[read / total]` badges, view theme-aware status markers alongside `✓ On reader`, rate books 1–5 stars, attach debounced personal notes, and use series context-menu actions (*Mark entire series as Read*, *Add unread series volumes to Converter*, *Clear series statuses*).
- **Syncable DB path, JSON backup & CSV export:** point `user_state.db` to an iCloud / Nextcloud / NAS folder in **Settings → Local Library**, export/import full JSON backups (**Merge** by `updated_at` or **Overwrite**), export reading lists to UTF-8 CSV (compatible with spreadsheets, Goodreads, and LiveLib), and manage custom shelves (name, color, delete).
- **Zero-unpack transfer & one-click Send to Reader:** send checked/selected books, an **entire series**, or **unread series volumes** directly to the Converter queue without unpacking ZIP archives, or convert and deliver straight to your e-reader in one click via the **Send to Reader** toolbar button or right-click menu.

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

### 🖥️ Native Desktop Experience, Auto-Updates & Security
- **Built-in GitHub Releases auto-updater (SHA-256 verified):** checks `releases/latest/download/version.json` via CDN (no API rate limits), detects OS & CPU architecture (`macos-arm64`, `macos-x64`, `windows-x64`, `windows-arm64`), verifies **SHA-256** checksums, and applies updates natively (`/SILENT /AUTORESTART=1` on Windows; auto-mounted `.dmg` in Finder on macOS).
- **2 theme families × 3 appearance modes & bilingual UI:** **Modern** and **Golden** external QSS themes with **Auto / Light / Dark** crossfade switching and instant **English / Russian** localization via `locales/*.json`.
- **Clean, verified `fb2cng` auto-setup & hardened security:** zero third-party binaries bundled; OS-native secret storage (macOS Keychain via `stdin`, Windows Credential Manager via `keyring`), atomic writes (`fsync` + `os.replace`) with `.bak` recovery, zip-bomb / decompression-bomb / path-traversal / XXE guards, `certifi`-backed TLS verification, and opt-in **Debug** diagnostic logging (`fbc_gui.log` + separate `fbc_gui_crash.log` via `faulthandler`).

---

## How It Works

```mermaid
flowchart LR
    A[Local INPX Library / FB2 / ZIP / EPUB / MOBI / AZW3 / DOCX / MD / TXT / Watch Folders] --> B[Background Import<br/>Built-in Zero-Dep Importers & Resilient XML Parser]
    B --> C[Metadata, Online Lookup & Omnibus Studio<br/>Inline Edit • Book Inspector • Undo/Redo • Atomic Write-Back]
    C --> D[Visual CSS, E Ink Optimizer & Template Studio<br/>Base Font Size • 2-Page Live Preview • 8 Device Presets]
    D --> E{fb2cng Auto-Manager<br/>PATH Search → MD5/SHA256 Verify<br/>→ GitHub Download if needed}
    E --> F[Parallel fb2cng Workers<br/>EPUB2/3 • KEPUB • AZW3 • KFX • PDF • TXT • MD]
    F --> G[Source / Custom Folder]
    F -. Optional .-> H[Built-in Native USB/MTP • Dynamic Reader Tab • 20 MB SMTP]
```

---

## Detailed Reference

<details>
<summary><strong>📥 Supported Input Formats (9 formats, zero extra dependencies)</strong></summary>

| Format | Extensions | Atomic Write-Back | Highlights |
| :--- | :--- | :---: | :--- |
| **FictionBook 2** | `.fb2`, `.fb2.zip`, `.zip` | ✅ `.fb2` / `.zip` | Resilient broken-XML recovery, multi-book ZIP archives, Book Inspector & Auto-Repair, Omnibus merger |
| **EPUB 2 / EPUB 3** | `.epub` | ✅ OPF + cover (OCF) | OPF 2.0/3.0 metadata, 4-level cover discovery, `nav.xhtml`/`toc.ncx` TOC, EPUB 3 footnotes, DRM detection |
| **MOBI / PRC / AZW / AZW3** | `.mobi`, `.prc`, `.azw`, `.azw3`, `.mobi.prc` | ❌ Read-only | PalmDB (`BOOK`/`MOBI`, `TEXt`/`REAd`), LZ77 & HUFF/CDIC, EXTH metadata, images, KF8 `FDST`, DRM detection |
| **Word Document** | `.docx` | ✅ `docProps/core.xml` | Heading styles, formatting, lists, tables, embedded images, footnotes/endnotes |
| **Markdown** | `.md` | ✅ YAML frontmatter | YAML frontmatter, headings, code blocks, tables, footnotes (`[^1]`), path-traversal-guarded local images |
| **Plain Text** | `.txt` | ❌ Read-only | Auto-detects `UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`, infers author/title from filename, chapter splitting |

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
│   ├── mtp_browser.py      # Backward-compatible facade re-exporting core/mtp/*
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
└── tests/                  # 541 unit tests across importers, cleaner, custom rules, structure editor, typography, MTP, Kobo DB, reMarkable, WebDAV/SFTP/KOReader, LAN/QR + OPDS server, Watch Folder, INPX, user_state, AI foundation, Cover AI, X-Ray/Word Wise, TTS -> M4B, Headless CLI, controllers, UI, and workers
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
- **fb2cng (`fbc`)** — external third-party converter ([rupor-github/fb2cng](https://github.com/rupor-github/fb2cng), GPL-3.0). Not bundled with FBC GUI; located on the user's system or downloaded on demand from GitHub.
