<div align="center">

# 📚 FBC GUI

**Cross-platform desktop FB2 library browser, converter, styling studio & e-reader delivery hub powered by [`fb2cng`](https://github.com/rupor-github/fb2cng)**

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

**FBC GUI** is a fast, native desktop studio (**macOS Apple Silicon & Intel**, **Windows x64 & ARM64**) built around the next-generation [`fb2cng`](https://github.com/rupor-github/fb2cng) converter. Instead of juggling separate INPX catalogers, raw YAML configs, hand-edited CSS, command-line flags, or heavy library managers, FBC GUI brings together an **opt-in local INPX Library browser (freeLib-style, 700k+ books with instant SQLite FTS5 search & one-click Send to Reader)**, a **dynamic Reader tab for browsing, downloading & deleting books on connected MTP/USB devices**, a **visual typography editor with base font size, display-aware E Ink color palettes & two-page book-spread preview**, **E Ink image optimization**, **Cover Studio**, **multi-folder Watch Folder automation with System Tray / macOS Menu Bar**, **batch metadata, online lookup & FB2 Omnibus merging with full Undo/Redo**, **drag-and-drop filename & title template builders**, **8 one-click e-reader presets**, **built-in native USB/MTP & Send-to-Kindle / SMTP delivery**, and **SHA-256 verified in-app updates** — all in a single clean interface.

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
*10 formats, visual template builders, Watch Folders & USB/MTP sync*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-light-en.webp">
  <img alt="FBC GUI — Settings, Presets & Device Delivery" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp" width="850">
</picture>

*More interactive dark/light comparisons (including the **Golden** theme and feature dialogs) are available on [pashka.eu/fbc_gui](https://pashka.eu/fbc_gui/).*

---

## Why FBC GUI?

Most FB2 workflows force you to stitch together multiple tools: desktop INPX catalogers like **[freeLib](https://github.com/petrovvlad/freeLib)** and **[MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib)** (Windows-only) excel at browsing Flibusta/Lib.rus.ec dumps but lack native `fb2cng` KFX/KEPUB3 conversion, visual CSS/E Ink styling, live 2-page book previews, and modern USB/MTP sideloading; **[Calibre](https://calibre-ebook.com/)** is a heavy library manager that duplicates books into its own database with a generic HTML pipeline (and requires the KFX Output plugin + Amazon Kindle Previewer 3 for KFX); **raw [`fb2cng`](https://github.com/rupor-github/fb2cng) CLI** produces great books but demands manual YAML/CSS/Go-template editing and a separate CLI for device sync; and self-hosted Docker wrappers like **[`fb2cng-web`](https://github.com/asm0dey/fb2cng-web)** or **[`freeLib-Web`](https://github.com/Kwull/freeLib-Web)** target LAN web servers rather than a native desktop workflow with USB/MTP delivery and visual typography editing.

| Capability | **FBC GUI** | [freeLib](https://github.com/petrovvlad/freeLib) | [MyHomeLib](https://github.com/OleksiyPenkov/MyHomeLib) | [Calibre](https://calibre-ebook.com/) | Raw [`fb2cng`](https://github.com/rupor-github/fb2cng) CLI |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Cross-platform native desktop** (macOS Silicon/Intel & Windows x64/ARM64) | ✅ macOS & Windows | ✅ Qt (Win/Mac/Linux) | ❌ Windows only | ✅ Win/Mac/Linux | ✅ CLI binary |
| **Local INPX Library browser** (700k+ books, Authors/Series/Genres/Search, alphabet bar, annotation & cover, zero-unpack) | ✅ Opt-in SQLite FTS5 (< 1 ms) | ✅ Built-in (+ OPDS/Web) | ✅ Built-in (+ metabib) | ❌ No native INPX browser | ❌ None |
| **Native `fb2cng` engine** (EPUB2/3, KEPUB, AZW3, KFX/AZW8, PDF, TXT, MD) | ✅ All 10 formats | ⚠️ EPUB, AZW3, MOBI (no KFX/KEPUB) | ⚠️ External converter scripts | ⚠️ Generic pipeline; KFX needs plugin + Kindle Previewer 3 | ✅ CLI flags |
| **Zero-config engine setup** (auto-detect, checksum verify & GitHub download) | ✅ Automatic (`fbc`) | ⚠️ Bundled/legacy tools | ❌ Manual external tools | ⚠️ Built-in + plugins | ❌ Manual |
| **Visual CSS studio, base font size, display-aware E Ink palettes & live 2-page FB2 preview** | ✅ Live controls + WKWebView / WebView2 | ❌ Manual CSS / no live preview | ❌ None | ⚠️ Raw CSS box; preview after convert | ❌ Manual CSS |
| **E Ink image optimization & display simulation** (Carta, 16-gray, Kaleido 3, Gallery 3) | ✅ Built-in + live E Ink toggle | ❌ None | ❌ None | ❌ None | ⚠️ Basic resize / grayscale |
| **Visual drag-and-drop template builder** (`output_name` & `title_template`) | ✅ Pill timeline | ⚠️ String templates | ⚠️ String templates | ⚠️ Python templates | ❌ Hand-written Go |
| **Batch metadata, online lookup** (`FantLab`, `LitRes`, `Open Library`, `Google Books`, `OPDS`) **& source save-back** | ✅ Inline + Undo/Redo + atomic save-back | ❌ Read-only catalog | ⚠️ DB-only edits | ✅ Lookup (writes to own DB copy) | ❌ External tools |
| **FB2 Structure Inspector, Auto-Repair, Cover Studio & Omnibus Merger** | ✅ All built-in | ❌ None | ❌ None | ⚠️ Via plugins (e.g. EpubMerge) | ❌ None |
| **Device profiles + shareable Settings+CSS presets** (`.fbcpreset.json`) | ✅ 8 built-in + custom | ⚠️ Export profiles | ❌ None | ⚠️ Separate profiles | ❌ Manual YAML |
| **Multi-folder Watch Folder mode + System Tray / macOS Menu Bar** | ✅ Multi-folder, per-folder presets & delivery | ❌ None | ❌ None | ⚠️ Single auto-add folder into DB | ❌ External scripts |
| **Direct built-in USB/MTP delivery, Reader tab, auto-detect & SMTP** | ✅ Native USB/MTP + Reader tab + 20 MB SMTP | ⚠️ Folder export + email | ⚠️ Folder export | ✅ USB/MTP + SMTP | ❌ External tools |
| **100% local & private** (no forced library copy, no cloud uploads) | ✅ Local files (optional cache) | ✅ Local files | ✅ Local files | ⚠️ Own DB copy | ✅ Local files |

---

## Key Features

### 📖 Local INPX Library Browser (freeLib-Style)
- **Opt-in Library tab:** enable **Library tab** at the top of Settings to add a dedicated **Library** view next to Converter, with an integrated `.inpx` connection bar (**Choose INPX...**, **Reindex**, and collection status).
- **Instant performance on 700,000+ book catalogs:** indexes standard Flibusta / Lib.rus.ec and custom `structure.info` `.inpx` archives into a local SQLite cache (`library_cache.sqlite`, schema v4) with **FTS5 full-text search**, precomputed author/series/genre/language summaries, covering indexes, and a warm memory-mapped read-only connection (`< 1 ms` tab switching).
- **Familiar two-pane navigation & alphabet bar:** browse by **Authors**, **Series**, **Genres** (with instant filtering and book counts), or **Search** (multi-field title/author/series/genre search), paired with a language filter, hide-deleted (`DEL=1`) toggle, and two-row `А–Я` / `* # A–Z` alphabet bar.
- **Hierarchical book tree, annotation & cover preview:** `Author → Series → Books` tree with high-contrast vector cascading checkboxes, ratings, sizes, dates, and genres; bottom pane displays clickable author/series/genre links, on-demand FB2 annotation, archive metadata, and book cover.
- **Zero-unpack transfer & one-click Send to Reader:** send checked/selected books or an **entire series** directly to the Converter queue without unpacking ZIP archives, or convert and deliver straight to your e-reader in one click via the **Send to Reader** toolbar button or right-click menu.

### ⚡ Next-Gen Conversion Engine & Formats
- **10 output formats without Calibre or KindleGen:** `EPUB2`, `EPUB3`, `KEPUB`, `KEPUB3`, native `AZW3` (with optional `.apnx` page sidecars & HuffDic/Standard compression), `KFX` / `AZW8` (LZMA compression), `PDF`, `TXT`, and `Markdown`.
- **Parallel multi-threaded batch conversion:** configurable worker pool (`Auto` or `1–8` concurrent `fb2cng` processes) with per-book live status (`⏳ Running`, `✓ Done`, `✕ Error`, `⊘ Cancelled`).
- **Instant cancellation & Retry Failed:** cancelling terminates active `fbc` subprocesses immediately; failed books can be retried in one click from the summary dialog.
- **One-click `--debug` diagnostic reports:** generate `*_fbc-report.zip` archives directly from the table context menu for troubleshooting malformed books.
- **Resilient broken-FB2 parser:** handles missing `xmlns:l`, unescaped `&`, UTF-8 BOM, control characters, legacy `windows-1251` / `KOI8-R` encodings, and multi-book `.zip` archives without crashing.

### 🗂️ Batch Queue & Metadata Studio
- **Non-blocking background import:** drag-and-drop folders, `.fb2`, or multi-book `.zip` archives with lazy on-demand XML loading to keep RAM usage low on large libraries.
- **Inline table editing, resizable columns & extended metadata studio:** resize **Source File**, **Series**, **Title**, and **File Name** columns freely with automatic hover tooltips for truncated cells; edit Author (Last / First / Middle), Series, Series #, and Book Title directly in the table, or open the two-tab **Edit Book** / **Batch Edit** dialogs to manage **FB2 Genres** (searchable FictionBook 2.1 taxonomy + custom tags + Add/Replace/Remove batch modes), **Language**, **Translator** (preserving co-translators), **Publisher**, **ISBN** (with ISBN-10/13 validation), and **Annotation** (with rich-XML preservation when untouched).
- **Online Cover & Metadata Lookup (`FantLab`, `LitRes`, `Open Library`, optional `Google Books` & custom `OPDS`):** fetch missing covers, series, genres, annotations, translators, publishers, and ISBNs directly from the cover panel (**Fetch Online**), context menu, or **Edit Book** dialog. Supports any standard **OPDS (Atom XML / OpenSearch)** catalog (Calibre-Web, Kavita, self-hosted archives, or public OPDS libraries) with optional Basic Auth, a **Current → Found** comparison table (**Empty Only / All Found / Cover Only**), a deduplicated cover gallery, and full Undo/Redo.
- **Series auto-numbering & row ordering:** automatically number selected books (`1, 2, 3…`), sort by any column, or reorder rows via `Alt+↑` / `Alt+↓`.
- **Full Undo / Redo (`QUndoStack`):** undo/redo every metadata edit, online lookup, batch update, cover replacement, row reorder, removal, or list clear (`Cmd/Ctrl+Z`, `Shift+Cmd+Z` / `Ctrl+Y`).
- **Pre-flight diagnostics, FB2 Structure Inspector & Auto-Repair:** lightweight import checks flag XML defects, missing covers, or empty metadata with a `⚠` badge and **⚠ Warnings** filter pill; open **FB2 Inspector...** from the context menu to inspect XML status, chapter TOC tree, footnote counts, and embedded images (`> 2 MB` / corrupted detection), run **Repair & Optimize FB2** (clean UTF-8 XML, strip broken binaries, downsize oversized images), or launch diagnostic report conversion in one click.
- **Source FB2 Organizer (without conversion) & Omnibus Merger:** copy or move selected `.fb2` / `.fb2.zip` files into **Author / Series / File**, **Author / File**, or **Flat** folder layouts with a live **Before → After** preview table, or combine multiple books into a single valid **FB2 Omnibus** volume with isolated IDs, footnotes, and images.
- **Queue deduplication & skip existing:** automatically flags logical duplicates (by author, series, number, and title) with a one-click **Remove duplicates** action (Undo/Redo supported), and lets you toggle **Skip existing** to bypass already up-to-date output files (`↷ Skipped`).
- **Real-time search & status filters:** instant filter (`Cmd/Ctrl+F`, `Esc` to reset) across filenames, authors, series, titles, genres, language, publisher, ISBN, and output names, paired with status pills (**All / Pending / Done / Errors / ⚠ Warnings**).
- **Cover Studio & cover manager:** preview covers, replace with automatic `600×900 px` LANCZOS resizing, restore originals, or generate crisp offline typographic covers with **Cover Studio** (5 templates, 6 palettes + custom hex pickers, deterministic per-series colors, live E Ink simulation, batch apply for all or missing covers only, Undo/Redo, and `.fbcpreset.json` preset persistence), and atomically write edited metadata & covers back into the original `.fb2` or `.zip` file.

### 🎨 Visual CSS & Live Book Preview
- **Complete visual stylesheet builder (`ebook_styles.css`) & Base Font Size:** configure body/title/author/drop-cap fonts (or `None` to use e-reader system fonts), **Base font size** (`Default (reader)` or `8pt–24pt` with proportional heading/indent scaling and live page reflow), heading hierarchy (`H1–H5`), paragraph alignment & indents, drop caps, annotations, epigraphs, poems, footnotes (background & border), illustration widths, and PDF page frames.
- **Display-aware E Ink color palettes:** color pickers and shade lists automatically adapt to the selected device / Reader Display profile and Grayscale mode (16-level B&W E Ink Carta, Kaleido 3, Gallery 3, plus monochrome footnote background filtering).
- **Built-in User Font Manager:** install custom `.ttf`, `.otf`, `.woff`, and `.woff2` fonts via the **+ Add Font...** button or direct Drag & Drop with magic-byte validation and instant picker/preview refresh.
- **Two-page book-spread live preview:** renders your currently selected FB2 book as a realistic spread — full-bleed cover with spine shadow on the left page and title, annotation, epigraph, and opening chapter on the right — or a comprehensive style sample inside a native web view (**WKWebView** on macOS, **Edge WebView2** on Windows) or your system browser.
- **E Ink image optimization & display simulation:** optimize covers and illustrations for **Carta 1200/1300**, **16-level Dithered B&W**, **Kaleido 3 (4096 colors)**, or **Gallery 3 / Canvas Color** displays (synced with built-in device presets), and toggle **Simulate E Ink Display** in Preview to inspect physical e-ink rendering.
- **Automatic font embedding & weight isolation:** selected fonts from `fonts/` (including bundled open-source **PT Astra Serif** and **Pomorsky Unicode**) are automatically resolved with properly isolated Regular / Bold / Italic `@font-face` rules and embedded during conversion.

### 📱 Device Presets, Typography & Template Builders
- **8 built-in e-reader presets + custom shareable bundles (`.fbcpreset.json`):** switch entire conversion + CSS configurations in one click, restore defaults, or export/import presets with friends (private SMTP credentials and local paths are automatically stripped).
- **Visual drag-and-drop template builders:** build Go templates visually using draggable metadata pills (`Last Name`, `First Name`, `Series`, `Series Abbr`, `Series #`, `Title`, `Format`) and custom separators for both:
  - **Output filenames** (`output_name_template`) with live preview (with & without series);
  - **E-reader library titles** (`metainformation.title_template`).
- **Full `fb2cng` typography, navigation & image controls:** soft hyphenation, drop caps toggle, direct speech / dash / dialogue `text_transformations`, separate annotation page & annotation-in-TOC, visible TOC placement (`None / Before / After`), TOC type (`Normal / Old Kindle / Flat`), untitled chapters in TOC, EPUB `page_map` (with Adobe DE mode), `fix_zip`, image `scale_factor` (`0.5–2.0`), open-from-cover, auto-generated fallback covers, `--no-cover`, Baseline JPEG compatibility, SVG vector vs. raster toggle, transparency removal, grayscale, screen resolution & DPI.

### ✉️ Watch Folder Mode, Direct Device Delivery (USB / MTP) & Send-to-Kindle (SMTP)
- **Multi-Folder Watch Mode with Book Preparation, System Tray / macOS Menu Bar & Autostart:** assign multiple watched folders simultaneously (each with its own preset, delivery method, post-action, optional **Auto-Repair**, confidence-gated **Auto-Enrich**, and **Cover Studio fallback** without altering source files by default) for isolated background conversion with partial-download protection, native OS notifications with preparation counters, tray/Menu Bar controls, optional macOS Dock hiding, and opt-in login autostart.
- **Built-in Native USB / MTP & Mounted Folder Delivery + Auto-Detection:** deliver converted books straight to modern MTP Kindles (Scribe, PW12, Colorsoft) using the built-in MTP engine (**Windows Portable Devices (WPD) COM** on Windows and **`libmtp`** on macOS — no external sync binaries needed), to legacy USB Kindles, or to auto-detected mounted Kobo / PocketBook / ONYX BOOX / Kobo cloud folders with **Dry Run** preview and automatic `.apnx` sidecar transfer.
- **Automatic SMTP delivery:** optionally email converted books straight to your Kindle / PocketBook / personal inbox right after conversion finishes, with automatic **20 MB batch splitting**, `certifi`-verified SSL / STARTTLS support, and a built-in **Send Test Email** check.
- **Hardened OS-native secret storage:** SMTP passwords and optional Google Books API keys are stored securely in **macOS Keychain** (passed via `stdin`, never exposed in process arguments) or **Windows Credential Manager** via `keyring`, and are never exported in presets.

### 🖥️ Native Desktop Experience, Auto-Updates & Security
- **Built-in GitHub Releases auto-updater (SHA-256 verified):** checks `releases/latest/download/version.json` via CDN (no API rate limits) automatically after launch or on demand via **Help → Check for Updates...** and the **About** page. Uses semantic versioning (`packaging.version`), detects your exact OS and CPU architecture (`macos-arm64`, `macos-x64`, `windows-x64`, `windows-arm64`), downloads in-app with MB progress and cancellation, verifies **SHA-256** checksums before launch, and applies updates natively (silent Inno Setup upgrade with auto-relaunch on Windows; auto-mounted `.dmg` in Finder on macOS).
- **Single-instance & OS file integration:** open `.fb2` / `.zip` files via macOS Finder *"Open With"* / Dock drag-and-drop or the optional Windows Explorer context menu — files automatically route into the running window.
- **2 theme families × 3 appearance modes & refined controls:** **Modern** and **Golden** external QSS themes with **Auto (system) / Light / Dark** smooth crossfade switching, high-contrast segmented-pill tabs in modal dialogs (**FB2 Inspector** and **Edit Book**), and smooth drag-and-drop template pills with a vertical insertion indicator.
- **Bilingual UI:** instant switching between **English** and **Russian** via external `locales/*.json` files.
- **Clean, verified `fb2cng` auto-setup:** no third-party binaries are bundled in the repo or installers. On startup, FBC GUI scans your OS `PATH` and standard install paths, verifies binary identity (`--version`), version compatibility (`>= 2.1.1`), and MD5/SHA256 checksums against [rupor-github/fb2cng](https://github.com/rupor-github/fb2cng).
- **Security, diagnostics & reliability hardening:** atomic writes (`fsync` + `os.replace`) for configs, CSS, and presets (with automatic `.bak` recovery on corrupted settings), zip-bomb & `realpath` path-traversal guards for INPX archives, XXE-hardened `lxml` parsing, `http`/`https` URL validation, `certifi`-backed TLS verification, and an opt-in **Debug** diagnostic logging checkbox on the **About** page (`DEBUG` level with PID/TID & call sites, OS/Python/Qt/SQLite summary, Qt message capture, all-thread stack dumps on unhandled exceptions, and `faulthandler` native crash traces).

---

## How It Works

```mermaid
flowchart LR
    A[Local INPX Library / FB2 / Multi-book ZIP / Folders / Watch Folders] --> B[Background Import & Resilient XML Parser]
    B --> C[Metadata, Online Lookup & Omnibus Studio<br/>Inline Edit • Inspector/Repair • Undo/Redo • Save-Back]
    C --> D[Visual CSS, E Ink Optimizer & Template Studio<br/>2-Page Live Preview • E Ink Simulation • 8 Device Presets]
    D --> E{fb2cng Auto-Manager<br/>PATH Search → MD5/SHA256 Verify<br/>→ GitHub Download if needed}
    E --> F[Parallel fb2cng Workers<br/>EPUB2/3 • KEPUB • AZW3 • KFX • PDF • TXT • MD]
    F --> G[Source / Custom Folder]
    F -. Optional .-> H[Built-in USB/MTP • Mounted Reader • 20 MB SMTP]
```

---

## Detailed Reference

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
| `Cmd+O` / `Ctrl+O` | Add FB2 / ZIP files |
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
├── core/
│   ├── version.py          # Single source of truth for app version, build number & metadata
│   ├── fb2/                # Domain FB2 package (common, xml_io, templates, metadata, diagnostics, converter, organizer, omnibus)
│   ├── fb2_processor.py    # Backward-compatible facade re-exporting core/fb2/*
│   ├── cover_studio.py     # Offline typographic cover generator (5 templates, series palettes, E Ink profiles)
│   ├── image_optimizer.py  # Extensible E Ink image optimization profiles & preview display simulation
│   ├── watch_folder.py     # Isolated multi-folder Watch Folder with Auto-Repair, Auto-Enrich & Cover fallback
│   ├── notifier.py         # Native macOS & Windows batch notifications
│   ├── autostart.py        # Cross-platform login autostart (LaunchAgents / Windows HKCU Run)
│   ├── fbc_manager.py      # OS PATH discovery, --version & MD5/SHA256 check, GitHub auto-download
│   ├── device_sync.py      # Built-in native MTP/USB book delivery, mounted-folder sync & USB reader detection
│   ├── mtp_browser.py      # Native MTP engine (libmtp on macOS, Windows WPD COM on Windows): list, upload, download, delete
│   ├── reader_monitor.py   # Hot-plug USB/MTP e-reader monitor (macOS IOKit / Windows WM_DEVICECHANGE)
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
│   ├── i18n.py             # External JSON localization loader
│   └── logger.py           # Application logger & Debug crash/thread-dump diagnostics
├── ui/
│   ├── controllers/        # MainWindow controllers (library, settings, presets, preview, queue, conversion, tray, updates)
│   ├── dialogs/            # Modular themed dialogs (common, progress, book_edit, cover_studio, metadata_lookup, inspector, organizer, watch_folder, setup_update)
│   ├── theme.py            # External QSS theme registry, PillSelector, ColorPicker, TemplateBuilder
│   ├── native_webview.py   # Isolated WKWebView (macOS) / Edge WebView2 (Windows) / fallback renderer
│   └── pages/              # Library, Converter, Styles, Preview, Settings (sectioned), About views
├── icons/                  # System Tray (Windows) & Menu Bar template icons (macOS)
├── themes/                 # modern_{dark,light}.qss & golden_{dark,light}.qss
├── locales/                # en.json & ru.json
├── presets_defaults/       # 8 built-in device presets
├── docs/                   # Bilingual User Guides (EN/RU) & Release Notes
├── fonts/                  # PT Astra Serif & Pomorsky Unicode + OFL-1.1.txt
└── tests/                  # 265+ unit tests across core, controllers, UI, and worker modules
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

### Running Unit Tests
```bash
python3 -m unittest discover -s tests -v
```

---

## License & Third-Party Notices

- **FBC GUI** source code is licensed under the **[GNU General Public License v3.0](LICENSE)**.
- **Bundled Fonts** (distributed as separate unmodified assets under their own open font license, not relicensed under GPLv3 — full license text in **[fonts/OFL-1.1.txt](fonts/OFL-1.1.txt)**):
  - **PT Astra Serif** (`fonts/PT-Astra-Serif_*.ttf`) — Copyright © 2016 JSC «RPA RusBITech» (designed by A. Korolkova & I. Chaeva, ParaType Ltd), licensed under the **SIL Open Font License 1.1 (OFL-1.1)** with Reserved Font Name `PT Astra Serif`.
  - **Pomorsky Unicode** (`fonts/PomorskyUnicode.otf`) — Copyright 1999–2000 Nikita Simmons; Copyright 2015 Aleksandr Andreev and Nikita Simmons (Church Slavonic Initiative / Ponomar Project), licensed under the **SIL Open Font License 1.1 (OFL-1.1)**.
- **fb2cng (`fbc`)** — external third-party converter ([rupor-github/fb2cng](https://github.com/rupor-github/fb2cng), GPL-3.0). Not bundled with FBC GUI; located on the user's system or downloaded on demand from GitHub.