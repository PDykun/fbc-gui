# 📚 Versto (formerly FBC GUI) User Guide

**Русская версия:** [Руководство пользователя (RU)](USER_GUIDE_RU.md) • **✨ AI Guide:** [AI_GUIDE_EN.md](AI_GUIDE_EN.md) • **Release History:** [docs/README.md](README.md)

**Versto** *(formerly **FBC GUI**)* is a cross-platform desktop studio for macOS (Apple Silicon & Intel) and Windows (x64 & ARM64) designed for batch converting, editing metadata, visually styling, and delivering **FB2**, **FB2.ZIP**, **FB3**, **EPUB / EPUB 3**, **MOBI / PRC / AZW / AZW3**, **DOCX**, **TXT**, **Markdown** e-books, and **CBZ / CBR** comics using the `fb2cng` engine.

## Table of Contents

1. [Installation & First Launch](#1-installation--first-launch)
2. [Converter Tab: Queue, Metadata & Covers](#2-converter-tab-queue-metadata--covers)
3. [FB2 Structure Inspector & `--debug` Reports](#3-fb2-structure-inspector----debug-reports)
4. [Styles Tab: Visual CSS & Font Manager](#4-styles-tab-visual-css--font-manager)
5. [Preview Tab: Live Book Spread](#5-preview-tab-live-book-spread)
6. [Settings Tab: Device Profiles, Presets & Template Builders](#6-settings-tab-device-profiles-presets--template-builders)
7. [Device Delivery (USB / MTP) & Email Delivery (SMTP)](#7-device-delivery-usb--mtp--email-delivery-smtp)
8. [Library Tab (INPX), Reading Tracker & Custom Shelves](#8-library-tab-inpx-reading-tracker--custom-shelves)
9. [Auto-Updates, Themes & Keyboard Shortcuts](#9-auto-updates-themes--keyboard-shortcuts)
10. [Troubleshooting & Diagnostics](#10-troubleshooting--diagnostics)

## 1. Installation & First Launch

### Downloading an Installer
Download the native installer for your platform from the GitHub Releases page (linked in [README](../README.md)):
- **macOS (Apple Silicon M1–M4):** `Versto_v*_macos_arm64.dmg` — open the image and drag **Versto** into **Applications**.
- **macOS (Intel):** `Versto_v*_macos_x64.dmg`.
- **Windows (x64 / ARM64):** `Versto_Setup_v*_win_x64.exe` or `Versto_Setup_v*_win_arm64.exe` — optionally enable the **"Open with Versto"** Explorer context menu for `.fb2` and `.zip` files during setup.

### Installing via Package Managers
- **macOS (Homebrew Cask — automatically installs `libmtp` for MTP readers):**
  ```bash
  brew tap pdykun/tap
  brew install --cask pdykun/tap/versto
  ```
- **Windows (WinGet — x64 & ARM64):**
  ```powershell
  winget install PDykun.Versto
  ```

### Automatic `fb2cng` Setup
The third-party `fb2cng` (`fbc` / `fbc.exe`) converter is not bundled with installers. On first launch, Versto:
1. Scans your system `PATH` and standard install directories for a compatible `fb2cng` (`>= 2.1.1`).
2. If not found, offers to download the official GitHub release automatically with **SHA-256 / MD5** checksum verification.

### User Data Directory
Application settings and user assets are stored in the `Versto` folder inside your OS application data directory (when upgrading from **FBC GUI v2.x**, settings, presets, CSS styles, fonts, local databases, keychain secrets, and autostart are automatically and non-destructively copied from the legacy `FBC_GUI` folder on first launch) (`settings.json`, `config.yaml`, `ebook_styles.css`, the reading tracker database `user_state.db` which can be relocated to a cloud folder in Settings, the INPX cache `library_cache.sqlite`, `fonts/`, `presets/`, `themes/`, `locales/`, and `fbc_gui.log`).

## 2. Converter Tab: Queue, Metadata & Covers

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-light-en.webp">
  <img alt="Versto — Converter Tab" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-converter-dark-en.webp" width="850">
</picture>

### Adding Books
- Drag and drop `.fb2` files, DRM-free `.fb3` files, `.zip` archives (including multi-book archives), DRM-free `.epub` (EPUB 2 / EPUB 3), `.mobi`, `.prc`, `.azw`, `.azw3` books, `.docx`, `.txt`, `.md` documents, `.cbz` and `.cbr` comics, font files, or entire folders onto the window — a full-window **Drag-and-drop overlay** highlights the drop target and distinguishes books from fonts.
- Click **Add Files** (`Cmd+O` / `Ctrl+O`).
- Use OS **"Open With Versto"** (macOS Finder / Dock or Windows Explorer context menu) for `.fb2` / `.zip` — books are routed directly into the running window (other input formats are opened inside Versto without registering OS-level file associations).

Importing runs in a background thread with lazy on-demand XML loading so large libraries keep RAM usage low. The **Converter (N)** tab displays a live queue count badge, and the **Reader ●** tab shows a live connection indicator whenever an e-reader is connected.

### Editing Metadata & Genres
- **Contextual selection action bar:** selecting one or more rows reveals a compact action bar below the table with quick access to **Edit / Batch Edit (N)**, **Inspector / Clean (N)**, **AI ▾** (X-Ray & `.m4b` audiobook), **Omnibus (N)** for 2+ books, **More ▾**, and quick removal. Routine success operations (cleanup, saving to source, organizing, X-Ray, omnibus merge) show non-blocking **Toast notifications** in the bottom-right corner with a one-click **Undo** action where applicable.
- **Inline table editing:** double-click any editable cell (Last Name, First Name, Middle Name, Series, #, Title).
- **Edit Book dialog:** right-click a row → **Edit**.
  - **Basic tab:** author, series, number, title, live output filename preview, and cover management.
  - **Extended tab:** visual **FB2 Genres** editor (removable chips, live search across FictionBook 2.1 taxonomy, plus custom tags such as `litrpg`), **Language**, **Translator** (co-translators in the file are preserved), **Publisher**, **ISBN** (with ISBN-10/13 validation), and **Annotation**.
- **Online Cover & Metadata Lookup:** click **Fetch Online** right below **Restore Original** on the right cover panel (or inside the Edit Book dialog), or right-click a book → **Find Cover & Metadata Online...**. Searches **FantLab**, **LitRes** (ideal for Russian editions), **Open Library** (no key required), **MangaDex** and **AniList** (for comics and manga, keyless, preserving cover aspect ratios and auto-detecting manga RTL), optional **ComicVine** (free API key) and **Metron** (free account for Western comics), optional **Google Books** (using your own API key), and a universal **OPDS** catalog provider. Review the **Current → Found** comparison table, pick fields via checkboxes or presets (**Empty Only**, **All Found**, **Cover Only**), and select a cover from the deduplicated gallery — all backed by Undo/Redo.
- **Batch editing:** select multiple books → right-click → **Batch Edit...** to update author, series, language, or **Add / Replace / Remove genres** in one step.
- **Series auto-numbering:** select books in order → right-click → **Auto-number Series** (`1, 2, 3…`). Reorder rows anytime with `Alt+↑` / `Alt+↓`.
- **Save back to source file (FB2 / FB3 / ZIP / EPUB / DOCX / MD / CBZ):** check the option in the Edit dialog or choose **Save Metadata to Source File** from the context menu. FB2/ZIP writes are atomic in FictionBook 2.1 XSD order, `.fb3` atomically updates `description.xml` and cover (`.fb3.zip` archives remain read-only), `.epub` updates OPF and cover (OCF-compliant), `.docx` updates `docProps/core.xml`, `.md` updates YAML frontmatter, and `.cbz` updates `ComicInfo.xml` and cover.
- **Source FB2 Organizer (without conversion):** select one or more books → right-click → **Organize / Rename Source FB2...**. Pick a destination folder, layout (**Author / Series / File**, **Author / File**, or **Flat**), and action (**Copy** or **Move**), review the **Before → After** preview table, and click **Run**.
- **Merge into Omnibus:** select 2 or more books in the desired order → right-click → **Merge into Omnibus (N)...** — for text books, combines them into a single valid `.fb2` volume with a unified table of contents, volume list annotation, and isolated internal IDs, footnotes, and images; for `.cbz` / `.cbr` comics, merges issues into a single `.cbz`, `.epub`, `.kepub.epub`, or `.pdf` volume with an automatic per-issue table of contents.
- **Spoiler-Free X-Ray Glossary & Word Wise:** right-click a book → **X-Ray Glossary & Word Wise...** to analyze chapters via your configured LLM (or offline heuristic) and build a spoiler-free glossary of characters, locations, and terms plus rare-word **Word Wise** reading hints. Embed results idempotently as reference chapters in the queue overlay (Undo/Redo supported across EPUB/KEPUB/AZW3/KFX/PDF) or export a Kindle `XRAY.entities.<ASIN>.asc` sidecar.
- **Audiobook Narration (TTS → `.m4b`):** right-click a book → **Export as Audiobook (.m4b)...** to narrate selected chapters into a chaptered `.m4b` audiobook (`FFMETADATA1`) with embedded cover art (or automatic Cover Studio fallback), voice cloning (**Clones...**), loudness normalization (`loudnorm`), and resumable chapter caching via **Qwen3-TTS**, **F5-TTS Russian**, **Chatterbox Multilingual**, **XTTS v2**, **Kokoro**, **Piper ONNX**, **Silero**, **Edge-TTS**, or OS System TTS (requires `ffmpeg`).

### Undo / Redo
Every metadata edit, online lookup, batch update, cover replacement, row reorder, removal, or list clear supports multi-level **Undo / Redo** (`Cmd+Z` / `Ctrl+Z`, `Shift+Cmd+Z` / `Ctrl+Y`, or the **↩ / ↪** buttons).

### Search, Filters, Deduplication & Skip Existing
- **Instant search (`Cmd+F` / `Ctrl+F`, `Esc` to reset):** matches filenames, authors, series, titles, genres, language, publisher, ISBN, and output names.
- **Status filter pills:** **All / Pending / Done / Errors / ⚠ Warnings**.
- **Queue deduplication:** books sharing normalized author, series, number, and title are flagged **≈ Duplicate**. Click **Remove Duplicates (N)** to clean the queue in one step (Undo supported).
- **Skip existing:** when enabled, books whose target output file already exists, is at least as new as the source, and have no unsaved metadata/cover edits are marked **↷ Skipped** instead of re-converting.

### Covers & Cover Studio

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-light-en.webp">
  <img alt="Versto — Cover Studio" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-cover-studio-v218-dark-en.webp" width="820">
</picture>
Select a book to inspect its cover and dimensions in the right panel:
- **Replace Cover...** — automatically fits the selected image to `600×900 px` (LANCZOS).
- **Restore Original** — reverts to the embedded cover.
- **Fetch Online** — opens the online cover & metadata lookup dialog.
- **Create Cover... (Cover Studio)** — built-in offline typographic cover generator (also available in the queue context menu for single or batch selection, and inside the **Edit Book** dialog). Features 6 templates (*Classic Binding*, *E Ink Minimal*, *Series Edition*, *Modern Poster*, *Chronicle*, *Art Poster*), 6 primary palettes, custom background/accent hex pickers, **Consistent color for all books in the same series**, bundled/user font selection from `fonts/`, live E Ink display simulation (*Color / Carta / Kaleido 3 / Gallery 3*), optional **AI background illustration generation** from book annotations (via ComfyUI, Automatic1111/Forge, or OpenAI Images with `ai_cache.sqlite` caching and automatic **E Ink Contrast Guard**), and batch modes (**Apply to All** or **Missing Covers Only**) with full Undo/Redo. The last used style is persisted in settings and exported/imported inside user presets (`.fbcpreset.json`).

### Running Conversion
- Choose the target format from the toolbar dropdown (`EPUB2`, `EPUB3`, `KEPUB`, `KEPUB3`, `AZW3`, `KFX`, `AZW8`, `PDF`, `TXT`, `MD`). For `.cbz` and `.cbr` comics, built-in conversion outputs Fixed-Layout `EPUB2` / `EPUB3` / `KEPUB` / `KEPUB3` and multi-page `PDF` (with E Ink optimization, margin trimming, and Manga RTL) without requiring `fb2cng`, and `.cbr` archives can be repackaged to `.cbz` directly from the queue context menu.
- Click **Convert** (`Cmd+Enter` / `Ctrl+Enter` for all, or `Shift+Cmd+Enter` / `Ctrl+Shift+Enter` for selected): when rows are checked or selected, only those books are processed (shown on the button's badge); otherwise the entire queue is processed. **Send to Reader** follows the same selection priority and displays a matching count badge.
- Clicking **Cancel** terminates active `fbc` processes immediately. If any books fail, click **Retry Failed** in the summary dialog.

## 3. FB2 Structure Inspector & `--debug` Reports

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-light-en.webp">
  <img alt="Versto — Book Inspector & Cleaner" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-inspector-cleaner-v218-dark-en.webp" width="820">
</picture>

During import, each book runs a lightweight pre-flight check: XML defects, missing covers, or empty title/author are flagged with **`⚠ N`** in the Status column.

Right-click any book and select **FB2 Inspector...** for a full audit:
- **Summary & Checks:** declared encoding, XML size, strict/recovered XML status, chapter/paragraph/footnote counts, and diagnostic warnings.
- **Table of Contents (TOC) & Chapter Structure Editor:** interactive nested chapter tree paired with a block/paragraph preview of the selected chapter. Rename chapters (via button or double-click), merge a chapter with the previous one (**Merge ↑**), split a chapter at any selected paragraph or subtitle (**Split**), adjust nesting depth (**← Outdent** / **→ Indent**), reorder chapters (**↑** / **↓**), delete unwanted sections (with automatic orphan image cleanup), and undo edits inside the dialog. Edits can be applied non-destructively to the queue overlay (with Undo/Redo and live OPDS/Wi-Fi sync), written back atomically to `.fb2` / `.fb2.zip`, or exported as a clean `.fb2`.
- **Images:** table of embedded `<binary>` items with pixel dimensions, file size, and badges (`cover`, `> 2 MB`, `Corrupted`).
- **Cleaner (N), Custom Rules & Batch Cleanup:** detects promotional sample stubs (“Thank you for downloading this free sample”, LitRes / MyBook / Author.Today promos), chapter-end “From the Author” notes, online library watermarks, and annotation spam with surrounding context preview and false-positive size/position guards. Click **Rules...** to open the Rules Manager (`user_rules.json`), where you can toggle or adjust confidence on built-in rules, create custom ReDoS-safe regex rules with a live pattern tester, and import/export rule sets as JSON. The queue context menu (for single or multi-book selection) provides a **Clean → Review... / All / High Confidence** submenu: **Review...** opens the Batch Book Cleaner dialog with a dedicated tab per book, while **All** and **High Confidence** clean the selected books immediately in the background with progress tracking and single-step Undo/Redo. Supports **Apply** (non-destructive session overlay with `✦ Cleaned` badge and live OPDS/Wi-Fi sync), **Save Source** (for `.fb2` / `.fb2.zip`), **Export FB2...** (for FB3/EPUB/DOCX/TXT/MD/MOBI), and optional removal of unused images referenced only by deleted promo blocks.
- **Typography (Text Corrector):** merges broken OCR paragraphs (including hyphenated line-wraps while preserving compound words and inline XML markup, without touching poems, dialogues, headings, or footnotes), normalizes dialogue dashes (`—\u00a0` and direct-speech attribution dashes), fixes stray spaces, ellipses (`…`), spaced dashes, and Russian guillemets (`«…»`, `„…“`) while protecting URLs, and offers optional homograph-free Russian yofication (`е → ё`). Includes a chapter-aware Before/After preview and combines seamlessly with the TOC Editor and Cleaner when applying to the queue (with Undo/Redo & live OPDS/Wi-Fi sync), saving to source `.fb2`/`.fb2.zip`, or exporting `.fb2`.
- **Repair & Optimize FB2:** when broken XML, corrupted `<binary>` entries, or `> 2 MB` images are detected, click **Repair & Optimize FB2** to repair XML to clean UTF-8, remove empty/corrupted attachments, downsize oversized images, and atomically write back to the source file.
- **Convert with `--debug`:** runs conversion with `--debug` to produce a `*_fbc-report.zip` diagnostic archive next to the output file.

## 4. Styles Tab: Visual CSS & Font Manager

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-light-en.webp">
  <img alt="Versto — Styles Tab (Split View with Live Preview)" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-styles-dark-en.webp" width="850">
</picture>

Every setting auto-saves to `ebook_styles.css` and updates the live preview immediately:
- **1. Fonts & Page:** choose fonts for body text, drop caps, book title, and author name, plus the optional PDF page frame and customizable **Page margins** (top, bottom, left, right). Selecting **None** omits `@font-face` rules so your e-reader's built-in fonts are used. Each dropdown entry (both here and in **Cover Studio**) is rendered in its **own typeface** (including exact weight and italic style), with an “Аа” / “Aa” glyph preview on the right and a family/style tooltip on hover.
  - On the right, the **Font Drop Zone** accepts `.ttf`, `.otf`, `.woff`, and `.woff2` files via Drag & Drop (or click the zone / **Add Fonts...**). Versto validates each font header, copies it to `fonts/`, and refreshes all pickers and preview instantly.
- **2. Title Page & Headings:** size, color, alignment, and font style for book title, author, and `H2–H5`.
- **3. Body Text & Drop Cap:** paragraph alignment, first-line indent, **Paragraph margins** (top, bottom, left, right — including negative values such as `-10pt` or `-15pt`), scene subtitles, drop cap color and size.
- **4. Annotation, Epigraphs, Poems & Footnotes:** typography, background fill, and border styling.
- **5. Illustrations & SVG:** alignment, max width, captions, **Reader Display** optimization profile (`Off`, `B&W E Ink Carta 1200/1300`, `B&W 16 Gray Levels Dithered`, `Color E Ink Kaleido 3`, `Color E Ink Gallery 3 / Canvas Color`), **Grayscale (Luma)**, fit-to-screen, and cover resize mode.
- **Book Vignettes & Ornaments:** the **Book Vignettes & Ornaments** section lets you decorate book titles, chapter/section headings, and endings for EPUB, KEPUB, AZW3, KFX, and PDF output. Choose between built-in `fb2cng` ornaments, 4 curated monochrome E Ink-ready CC0 vector themes (Classic, Minimal, Vintage, Geometric — 20 SVG elements), or expand **Per-slot configuration** with thumbnail previews in each dropdown. Use **Import Files...** to safely add your own SVG, PNG, JPEG, or WebP ornaments; all vignette settings update the live preview immediately and are preserved in style presets.
- **Collapsible CSS code, Custom CSS, Copy & Quick Preview:** the **Generated CSS Code** section starts collapsed to keep controls clean, expands on click, includes a **Custom CSS** editor for arbitrary CSS rules (saved and restored with user presets), and offers a **Copy CSS** button with toast confirmation. Click **Preview →** in the top bar to jump straight to the book preview.

## 5. Preview Tab: Live Book Spread

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-light-en.webp">
  <img alt="Versto — Fullscreen Two-Page Book-Spread Preview" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-preview-dark-en.webp" width="850">
</picture>

Preview renders either your **currently selected book** (full-bleed cover with spine shadow on the left page, title/annotation/epigraph/opening chapter on the right) or a **comprehensive style sample**.
- When 2 or more books are in the queue, a quick book switcher appears in the top bar in **Selected Book** mode so you can step through queued books without leaving Preview.
- Uses native **WebKit (WKWebView)** on macOS and **Edge WebView2** on Windows.
- Toggle **Simulate E Ink Display** to preview how covers and pages will render on the selected physical e-ink display type (synced with Styles and device presets).
- Click **Open in Browser** to export and inspect the preview in your default browser.

## 6. Settings Tab: Device Profiles, Presets & Template Builders

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-light-en.webp">
  <img alt="Versto — Settings Tab (8 Categories & AI & Plugins)" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-settings-dark-en.webp" width="850">
</picture>

The Settings tab is organized into an **8-category sidebar** with an **instant cross-category search bar** matching titles, descriptions, and section headers (during search, sidebar categories display counter chips with the number of matching settings):
- **General:** interface appearance (theme and language), user presets, and output file saving.
- **Profile & Format:** device profile, target format, screen/DPI dimensions, filename template builder, filename transliteration, format-specific options (`AZW3`, `KFX`, `MD`), conversion threads, and legacy ZIP compatibility.
- **Text & Structure:** three focused cards — *Typography & Footnotes*, *Table of Contents & Annotation*, and *Book Title & Page Map*.
- **Images & Covers:** raster format, SVG rasterization, transparency removal, image optimization & JPEG quality, illustration scale factor, baseline JPEG, cover generation/omission, and CBZ comic conversion options (fit pages to reader screen, auto-trim margins, and Manga RTL reading direction).
- **Delivery:** direct and network device delivery (`MTP`, `USB`, `Folder + Kobo DB`, `reMarkable`, `WebDAV`, `SFTP`, `KOReader Wi-Fi`), built-in Wi-Fi / LAN + OPDS server, and email delivery (`SMTP`).
- **Auto-Convert & Lookup:** watch folders, system tray / Menu Bar icon, and online metadata & cover lookup.
- **Library:** Library tab toggle, metadata policy on export from Library (Library priority / Fill missing / File only), Library output folder, `user_state.db` location, JSON/CSV backup & export, and custom shelf management.
- **AI & Plugins:** optional intelligent layer — configure local servers (**Ollama** with a configurable `Auto / 2048 / 4096 / 8192` context window for X-Ray, Word Wise, and Cover Studio prompts, **LM Studio**, **ComfyUI / Flux**, **Automatic1111 / Forge**), cloud APIs (**OpenAI**, **OpenRouter**, **Google Gemini**), and 9 **TTS → `.m4b`** audiobook engines (**Qwen3-TTS**, **F5-TTS Russian**, **Chatterbox**, **XTTS v2**, **Kokoro**, **Piper ONNX**, **Silero**, **Edge-TTS**, OS System TTS), built-in **Voices & Servers Manager...** (1-click Piper voice downloader + Docker/MLX wizard), **Reference Voices Manager** for voice cloning, Russian text normalization / `RUAccent`, connection tests, and `ai_cache.sqlite` cache. For step-by-step setup instructions, see **[AI_GUIDE_EN.md](AI_GUIDE_EN.md)**.

For **Linux / Docker / NAS** headless servers, **`fbc_cli.py`** (`requirements-headless.txt`, zero `PyQt6` dependency) provides `convert`, `watch`, `serve` (LAN/OPDS), `ai-check`, `xray`, and `tts` subcommands.

Irrelevant controls are **hidden automatically** (`AZW3`/`KFX`/`MD` options appear only when that format is selected, Google Books API key and OPDS fields appear only when those providers are checked, the custom output folder appears only in Custom folder mode, and tray / Library sub-options appear only when enabled).

- **User Presets (Settings + CSS):** save complete conversion + CSS bundles as `.fbcpreset.json`, switch with **Apply**, or update with **Save...**. Secondary actions (**Delete**, **Restore Default**, **Export...**, **Import...**) are grouped in a compact **`⋯`** menu button (SMTP credentials and local paths are automatically stripped).
- **Device Profiles:** 8 built-in e-reader profiles (**Kindle Paperwhite 2024**, **Kindle Scribe 2022/2024/2025/Colorsoft**, **Kobo Libra Colour**, **PocketBook InkPad 4**, **ONYX BOOX Go 10.3**, **reMarkable Paper Pro**) + **PDF A5**.
- **Visual Template Builders:** drag and drop metadata pills (`Last Name`, `First Name`, `Series`, `Series Abbr`, `Series #`, `Title`, `Format`) and separators for both:
  - **Output filename template** (`output_name_template` — under *Profile & Format*; supports *Default*, *Custom*, and *Keep original* to preserve the source filename);
  - **E-reader library title template** (`metainformation.title_template` — under *Text & Structure*).
- **Typography & Navigation (`fb2cng`):** footnotes mode (linked / popup / renumbered), soft hyphenation, drop caps, direct speech/dash/dialogue typography, separate annotation page & annotation-in-TOC, visible TOC placement (`None / Before / After`), TOC hierarchy (`Normal / Old Kindle / Flat`), untitled chapters in TOC, **EPUB Page Map** with Adobe DE compatibility, legacy ZIP compatibility, and illustration scale factor (`0.5–2.0`).
- **Conversion Threads:** `Auto`, `1`, `2`, or `4` parallel `fb2cng` workers.
- **Online Metadata & Cover Lookup:** choose active catalogs (**FantLab**, **LitRes**, **Open Library**, **MangaDex**, **AniList**, **ComicVine**, **Metron**, **Google Books**, **OPDS**), optionally enter your Google Books and ComicVine API keys, Metron account credentials, and a custom OPDS catalog (secrets are stored securely in system Keychain / `keyring`).

### Connecting a Custom OPDS Catalog (Flibusta Example)
The universal OPDS provider works with any standard **OPDS (Atom XML + OpenSearch)** catalog — both self-hosted servers (**Calibre-Web**, **Kavita**, or a local `archiveopds` instance on a NAS over `http://` or `https://`) and public OPDS libraries.

Example setup for **Flibusta**:
1. Open **Settings → Auto-Convert & Lookup → Online Metadata & Cover Lookup**.
2. Enable **OPDS** under **Search providers** (the OPDS configuration fields will appear).
3. In **Custom OPDS catalog URL**, enter the root OPDS catalog address:
   - `https://flibusta.is/opds` (Versto automatically discovers the OpenSearch template),
   - or enter a direct search URL template: `https://flibusta.site/opds/search?searchTerm={searchTerms}&searchType=books`.
4. Leave **Username** and **Password** blank for public search (fill them in only for Basic Auth protected catalogs such as private Calibre-Web / Kavita servers).
5. Click **Fetch Online** on the cover panel — **OPDS** will appear alongside the other active catalogs.

> **Note:** if direct access to a domain is restricted in your region, use an accessible mirror, VPN, or a self-hosted OPDS server on your local network (e.g., `http://192.168.x.x:8083/opds`).

## 7. Device Delivery (USB / MTP) & Email Delivery (SMTP)

### Email Delivery (SMTP)
In **Settings → Delivery → Email Delivery**:
1. Enable **Auto-send converted files**.
2. Enter your SMTP host, port (`465` for SSL or `587` for STARTTLS), encryption, username, app password, and recipient address (e.g. your `@kindle.com` address).
3. Click **Send Test Email** to verify connectivity.

Passwords are stored in your OS secret vault (**macOS Keychain** or **Windows Credential Manager**). Large batches are automatically split into **20 MB** email chunks.

### Direct & Network Device Delivery (MTP / USB / Kobo DB / reMarkable / WebDAV / SFTP / KOReader)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-light-en.webp">
  <img alt="Versto — Dynamic Reader Tab (Kindle Scribe MTP)" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-reader-dark-en.webp" width="850">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-light-en.webp">
  <img alt="Versto — Built-in Wi-Fi / QR & Mini-OPDS 1.2 Server" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-wifi-opds-v218-dark-en.webp" width="780">
</picture>
In **Settings → Delivery → Device Delivery** (as well as via **Send to Reader** in Converter/Library and **Watch Folder** rules):
- **MTP (Kindle)** uses Versto's built-in MTP engine (**Windows Portable Devices (WPD)** on Windows and system **`libmtp`** on macOS — no external delivery binaries required) for modern Kindles (Scribe, Paperwhite 12, Colorsoft), and **USB (Kindle)** for legacy USB mass-storage Kindles.
- **Reader Folder + Native Kobo DB Driver (`KoboReader.sqlite`):** copies converted e-books and comics (`.epub`, `.azw3`, `.kfx`, `.azw8`, `.pdf`, `.mobi`, `.cbz`) and `.apnx` sidecars to a mounted Kobo / PocketBook / ONYX BOOX folder. When `.kobo/KoboReader.sqlite` is detected, Versto automatically creates a backup (`KoboReader.sqlite.fbc.bak`), writes series metadata on the **very first plug-in** (no double-plug cable reconnection required), and creates/updates Kobo collections/shelves by **Series**, **Genre**, or **Series & Genre**.
- **reMarkable (USB Web / SSH / Cloud API):** sends optimized `PDF` and `EPUB` files directly via the built-in USB Web Interface (`10.11.99.1`), over SSH/SFTP (native `xochitl` document bundle with custom SSH port, target folder display/reset, and optional automatic UI reload after upload), or via HTTPS Cloud API (compatible with `rmfakecloud`; device token stored in system Keychain / `keyring`).
- **Dynamic Reader Tab with Folder Tree:** whenever a physical e-reader is connected via USB, MTP, or reMarkable (USB Web / SSH), the **Reader ●** tab appears automatically with free/total storage info (including reMarkable over SSH), active preset/profile switcher (plus mismatch banners), a resizable **Folders on Reader** tree panel on the left (showing all folders including empty ones, `+`/`−` subfolder indicators, book counts, an **Include subfolders** toggle, creating/renaming/moving/deleting folders, direct upload into the selected folder, and right-click target upload folder assignment), live search scoped to the selected folder, **On reader** highlighting across Converter and Library, saving copies to disk, direct book upload (**Upload…**), moving books between folders (including drag-and-drop onto folders in the tree), renaming books (for USB drives and reMarkable over SSH), and book deletion (for USB/MTP and reMarkable over SSH, including **Trash**, restore, **Empty Trash**, and **Reload UI**).
- **WebDAV (Nextcloud / Synology NAS / PocketBook / Boox):** uploads books with automatic directory creation (`MKCOL`) and size-based skip (`HEAD`); passwords are stored in the OS secret vault.
- **SFTP (OpenSSH):** batch transfers books to a home NAS or server using system `sftp` with SSH key or `ssh-agent` authentication.
- **KOReader Wireless Push:** sends books with metadata over Wi-Fi using the native **Calibre Wireless Device** TCP/UDP protocol (port `9090`, optional password challenge) or direct HTTP multipart push.
- **Built-in Wi-Fi / LAN Server & Mini-OPDS 1.2 (“Wi-Fi / QR” & “OPDS / Wi-Fi”):** click **Wi-Fi / QR** on the Converter toolbar or **OPDS / Wi-Fi** on the **Library** tab to start a local HTTP + OPDS 1.2 / OpenSearch 1.1 server with a QR code and a **Web Shelf (Queue) / OPDS Catalog** mode toggle. In e-ink browsers (Kindle, Kobo, PocketBook, Boox, iPad), download converted books, source files, or convert on the fly; at `/opds`, **KOReader, PocketBook, KyBook, and Moon+ Reader** connect directly to your local INPX cache (FTS5 search, Authors, Series, Genres, `user_state.db` shelves & statuses, lazy covers, native FB2/FB3 streaming from INPX/ZIP, and on-the-fly conversion) with zero Docker setup. Supports **background mode** (keep running after closing the QR dialog with live queue sync, System Tray / macOS Menu Bar controls, and optional autostart on launch), with all options (port, OPDS toggle, background mode, autostart, one-time link token or Basic Auth stored in Keychain / `keyring`, and “Local network only” filter) configurable under **Settings → Delivery → Built-in Wi-Fi / LAN & OPDS Server**.
- Use **Test Connection** and **Dry Run** to verify connectivity and preview changes without writing to the target.

### Watch Folder Mode & System Tray / macOS Menu Bar

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-watch-folder-v218-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/crops/crop-watch-folder-v218-light-en.webp">
  <img alt="Versto — Watch Folder Rule (Book Preparation)" src="https://pashka.eu/fbc_gui/assets/images/crops/crop-watch-folder-v218-dark-en.webp" width="760">
</picture>
In **Settings → Auto-Convert & Lookup → Auto-Conversion (Watch Folders) & Tray**:
- Add **multiple watched folders simultaneously** (e.g., `ToKindle` and `ToKobo`), linking each on the **General** tab to its own conversion preset, delivery method (**Folder**, **Email**, or **Reader**), and source post-action (**Move to Processed folder**, **Keep in place**, or **Move to Trash**).
- On the **Book Preparation** tab, each rule can independently enable:
  - **Auto-Repair** — repairs malformed FB2 XML, removes corrupted `<binary>` entries, and optimizes oversized images before conversion.
  - **Auto-Clean** — automatically removes promotional blocks and watermarks (*Off*, *High-confidence rules only*, or *All matched rules*, respecting custom `user_rules.json`).
  - **Auto-Typography** — automatically merges broken OCR paragraphs, normalizes dialogues and punctuation, and optionally applies homograph-free Russian yofication before conversion.
  - **Online Auto-Lookup (Auto-Enrich)** — *Off*, *Missing cover only*, or *Empty fields & cover*, with selectable match accuracy (**Strict** `0.92`, **Balanced** `0.88`, **Relaxed** `0.80`), provider selection, and per-batch session caching.
  - **Cover Studio Fallback** — automatically generates a typographic cover with the selected template (and optional series color consistency) if no cover was found.
  - **Write repairs and cover back to the source file** — disabled by default so source files remain untouched (all changes apply to a temporary copy).
- Incoming `.fb2`, `.fb3`, `.zip`, `.epub`, `.mobi`, `.prc`, `.azw`, `.azw3`, `.docx`, `.txt`, and `.md` files are converted in an isolated background environment (without modifying the main window's active settings or queue), with partial-download protection (`.crdownload`, `.part`, `.tmp`) and multi-layer `EPUB → EPUB` / `MD → MD` / `TXT → TXT` loop protection (ignoring nested custom output directories, tracking generated outputs in `watch_state.json`, and guarding in-place overwrites). Coalesced OS notifications include non-zero preparation counters (e.g., `To Kindle: 3 book(s) ready (Folder) • repaired: 1, enriched: 2, covers created: 1`).
- Enable **System tray / Menu Bar icon** for background status, pause/resume, folder shortcuts, and recent history; macOS includes an optional **Hide Dock icon when minimized** toggle, and both macOS and Windows support opt-in **Launch at system login** (disabled by default).

#### Watch Folder JSON Schema (`watch_folders` in `settings.json`)
Watch Folder rules are stored in the `watch_folders` array inside `settings.json`. Example rule object:

```json
{
  "id": "a1b2c3d4e5f6",
  "enabled": true,
  "name": "To Kindle",
  "folder": "/Users/name/Downloads/ToKindle",
  "recursive": false,
  "preset_name": "Kindle Paperwhite (2024)",
  "delivery_mode": "folder",
  "output_dir": "",
  "email_to": "",
  "device_sync_mode": "",
  "device_sync_target": "",
  "post_action": "move_processed",
  "auto_repair": true,
  "auto_enrich_mode": "empty_only",
  "enrich_min_confidence": 0.88,
  "enrich_providers": ["fantlab", "litres", "openlibrary"],
  "enrich_timeout_sec": 10.0,
  "fallback_cover_enabled": true,
  "fallback_cover_template": "eink_minimal",
  "fallback_cover_series_color": true,
  "write_back_source": false
}
```

| Field | Type / Values | Description |
| :--- | :--- | :--- |
| `id` | `string` | Unique rule identifier (auto-generated). |
| `enabled` | `bool` | Whether watching is active for this folder. |
| `name` | `string` | Display name shown in the table, tray menu, and notifications. |
| `folder` | `string` | Absolute path to the watched directory. |
| `recursive` | `bool` | Watch nested subdirectories (`Processed/`, `Failed/`, `Converted/` are always excluded). |
| `preset_name` | `string` | Preset name or `"__current__"` to use current app settings. |
| `delivery_mode` | `"folder"` \| `"email"` \| `"device_sync"` | Delivery target for converted books. |
| `output_dir` | `string` | Destination folder when `delivery_mode` is `"folder"` (empty defaults to `Converted/` inside `folder`). |
| `email_to` | `string` | Recipient override when `delivery_mode` is `"email"` (empty uses global email recipient). |
| `device_sync_mode` | `""` \| `"mtp"` \| `"usb"` \| `"folder"` \| `"remarkable"` \| `"webdav"` \| `"sftp"` \| `"koreader"` | Reader sync mode override (`""` uses global setting). |
| `device_sync_target` | `string` | Target path on the reader (empty uses global setting). |
| `post_action` | `"move_processed"` \| `"keep"` \| `"trash"` | Action taken on source files after successful conversion (failed files move to `Failed/`). |
| `auto_repair` | `bool` | Enable automatic FB2 XML repair and image optimization before conversion. |
| `auto_enrich_mode` | `"off"` \| `"cover_only"` \| `"empty_only"` | Online metadata & cover auto-lookup mode. |
| `enrich_min_confidence` | `float` (`0.50`–`0.99`) | Minimum match confidence (`0.92` strict, `0.88` balanced, `0.80` relaxed). |
| `enrich_providers` | `string[]` | Active lookup providers: `fantlab`, `litres`, `openlibrary`, `googlebooks`, `opds`. |
| `enrich_timeout_sec` | `float` (`3.0`–`30.0`) | Per-request network timeout in seconds. |
| `fallback_cover_enabled` | `bool` | Generate a Cover Studio cover when the book still has no cover. |
| `fallback_cover_template` | `string` | Cover Studio template: `classic_serif`, `eink_minimal`, `series_edition`, `modern_band`, `chronicle`. |
| `fallback_cover_series_color` | `bool` | Use deterministic per-series cover colors (`auto_series`). |
| `write_back_source` | `bool` | Atomically write repairs, enriched metadata, and generated covers back to the source FB2/ZIP (and metadata/cover back to `.fb3`, `.epub`, `.docx`, `.md`, `.cbz`). |

#### Cover Studio JSON Schema (`cover_studio_spec` in `settings.json` & `.fbcpreset.json`)
Cover Studio preferences are stored under `cover_studio_spec` in `settings.json` and automatically preserved in `settings.cover_studio_spec` inside `.fbcpreset.json` user presets:

```json
{
  "template_id": "eink_minimal",
  "palette_id": "auto_series",
  "custom_bg": "",
  "custom_fg": "",
  "custom_accent": "",
  "title_font": "PT Astra Serif",
  "meta_font": "PT Astra Serif",
  "show_author": true,
  "show_series": true,
  "show_series_number": true,
  "show_genre_badge": false,
  "custom_subtitle": "",
  "eink_profile": "none",
  "output_size": [600, 900],
  "output_format": "JPEG",
  "jpeg_quality": 90
}
```

## 8. Library Tab (INPX), Reading Tracker & Custom Shelves

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-library-dark-en.webp">
  <source media="(prefers-color-scheme: light)" srcset="https://pashka.eu/fbc_gui/assets/images/themes/modern-library-light-en.webp">
  <img alt="Versto — Local INPX Library, Reading Tracker & Custom Shelves" src="https://pashka.eu/fbc_gui/assets/images/themes/modern-library-dark-en.webp" width="850">
</picture>

### Connecting Local INPX & Compressed FLibrary 7z Libraries
1. Open **Settings → Library → Local Library** and turn on **Library tab**.
2. Switch to the **Library** tab, click **+ Add** on the left source rail (or the add button on the empty state screen), and pick the source type:
   - **INPX Library (ZIP)** — classic Flibusta / Lib.rus.ec collections (`.inpx` + `.zip` or custom `.inpx` with `structure.info`);
   - **FLibrary 7z Collection (`.inpx` + `.7z`)** — compressed collections with `.7z` archives and detached covers/illustrations (`covers/*.zip`, `images/*.zip`, including **JPEG XL**). Uses the system `7z` / `7zz` executable (auto-detected or configurable per source) and automatically reconstructs complete `.fb2` files with embedded covers and illustrations when queuing to Converter or sending to an e-reader.
3. Give the library a **custom name** and choose its `.inpx` file. You can connect **multiple INPX libraries** simultaneously — each maintains its own isolated SQLite FTS5 cache for instant browsing across 700,000+ books and switches in one click from the sidebar.
4. Navigate via the left panel (**Authors / Series / Genres / Search**), the two-row alphabet bar, the language selector, and **Hide deleted**. Checked or selected books can be queued in Converter or sent directly via **Send to Reader** (when books are checked, a one-click **Clear (N)** button appears and checked books are preserved across status/shelf filter changes).

### Reading Tracker & Custom Shelves (`user_state.db`)
All personal reading data is stored in an independent SQLite database **`user_state.db`** (WAL mode) completely isolated from library caches — reindexing or updating your `.inpx` catalog never overwrites statuses, ratings, notes, or shelves.
- **Filter bar above the tree:** filter books by reading status (**All / Unread / Want to Read / Reading / Read / Dropped**) and by custom shelf, combining seamlessly with search, alphabet bar, language, and deleted-book filters.
- **Status markers & series progress:** the book tree displays theme-aware markers (`✔` with subtle text dimming for *Read*, blue `◉` + `%` for *Reading*, amber `★` for *Want to Read*, gray `⊘` for *Dropped*) without conflicting with emerald `✓ On reader` highlights. Series nodes display a **`[read / total]`** progress badge whenever at least one book in the series is tracked.
- **Bottom book card controls:** change status (automatically stamps start date on first *Reading* and finish date on *Read*), set an interactive **1–5 star rating** (click the active star again to clear), toggle custom **Shelves** or create a new shelf on the fly, and type a personal note with automatic debounced saving.
- **Tree context menu (right-click):**
  - on books: **Reading Status → …** and **Shelves → …** submenus;
  - on series: **Mark entire series as Read** (asks for confirmation when a series has more than 20 books), **Add unread series volumes to Converter** (queues only books whose status is neither *Read* nor *Dropped*), and **Clear series statuses**.

### Syncing `user_state.db`, Backups, Library Config Export/Import & Shelf Management
In **Settings → Library → Local Library**:
- **Metadata on export from Library:** choose the default policy when sending books from local or online libraries to the Converter, an e-reader, or via OPDS — **Library priority** (uses catalog author, title, series, number, genres, and language while keeping rich file-only fields such as annotation, translator, publisher, and ISBN), **Fill missing only**, or **File only**. In the Converter queue, you can switch any library book's metadata source at any time via the context menu (**Load Metadata from File** / **Apply Library Metadata**, with full Undo/Redo).
- **Reading tracker database (`user_state.db`):** choose a custom file path inside iCloud Drive, Nextcloud, or Synology Drive to sync your reading tracker across macOS and Windows (your existing DB is safely copied when moving to a new path; click **Default** to restore the standard location).
- **Backup & export:**
  - **Export Backup (JSON) / Import Backup (JSON)** — full backup of statuses, ratings, notes, and shelves with **Merge** (resolves conflicts by `updated_at`) and **Overwrite** modes;
  - **Export to CSV** — UTF-8 CSV (`Title, Author, Series, SeriesNum, Status, Rating, DateRead, Shelves, Note`) compatible with spreadsheets, Goodreads, and LiveLib;
  - **Export Library Settings (JSON) / Import Library Settings (JSON)** (also accessible from the Library source rail) — back up or transfer all configured libraries (INPX, FLibrary 7z, Local Folders, LitRes, Author.Today, OPDS) and general library settings without passwords or tokens, supporting **Merge** and **Overwrite** modes with missing-path warnings.
- **Manage Shelves...:** create, rename, pick custom colors, and delete shelves.

### Local Folders & Online Libraries (Local Folder, INPX, LitRes, Author.Today & OPDS)
The left edge of the **Library** tab features a **collapsible icon-rail sources panel** displaying only the libraries you have connected (Local Folders, one or more INPX / FLibrary 7z libraries, LitRes, Author.Today, OPDS) alongside **+ Add** and **Export / Import** controls:
- **Local Folder (Books & Comics):** connect any local directory on disk (scanned recursively) containing books (**FB2**, **FB2.ZIP**, **FB3**, **FB3.ZIP**, **EPUB**, **MOBI/PRC/AZW/AZW3**, **DOCX**, **TXT**, **MD**) and comics (**CBZ**, **CBR**). Supports selecting media types (books and/or comics), configuring a path and filename template with live preview, folder verification, automatic extraction of embedded metadata (`ComicInfo.xml` for CBZ, FB2/FB3/EPUB metadata, and filename parsing fallback), fast incremental rescanning that skips unchanged files, full-text search, media/reader/tracker filtering (**All / Books / Comics / ✓ On reader**, plus **Status** and **Shelf** filters), a bottom preview card (cover art, synopsis, format, size, plus page count and manga RTL badge for comics) with an integrated **Reading Tracker** bar (reading status, 1–5 star rating, custom shelves, and personal notes included in backup and CSV export), direct metadata and cover editing via the context menu (**Edit Metadata & Cover...** with online lookup and Cover Studio, atomic write-back for `.cbz`/`.fb2`/`.fb2.zip`/`.fb3`/`.epub`/`.docx`/`.md`, and instant catalog updates), organizing one or multiple selected files according to the configured path template (**Organize by Template** in the context menu with fresh metadata re-reading, empty subfolder cleanup, instant re-indexing, and tracker/shelf preservation), one-click `.cbr` to `.cbz` repackaging with immediate index registration, serving connected local folders, search, covers, and shared shelves over **Wi-Fi / OPDS 1.2** via the built-in server (**OPDS / Wi-Fi** button), and queuing to Converter or direct **Send to Reader** without duplicating files on disk.
- **LitRes (`litres.ru`):** access your purchased DRM-free text books via the built-in browser sign-in (**Sign in via Browser (LitRes)...**) or a browser session (`SID` / cookie stored securely in OS Keychain / `keyring`). Supports downloading in all formats supported by Versto (**FB2**, **FB2.ZIP**, **FB3**, **EPUB**, **AZW3**, **MOBI**, **PRC**, **AZW**, **DOCX**, **TXT**, **MD**) with automatic safe unpacking of ZIP-wrapped books; source settings let you choose a preferred download format (with automatic fallback to other available formats), books per page (1–200, default 50), and maximum catalog pages per sync (1–10000, default 100). Each book shows its download-availability status (**Allowed**, **Read online only**, **DRM only**, **Subscribers only**, **Purchase required**, **In cloud**) with hover tooltips; restricted titles are skipped, while audiobooks and comics are filtered out in v1.
- **Author.Today (`author.today`):** connect your personal library via the official REST API with email/password sign-in (supports email 2FA verification; Bearer token stored securely in OS Keychain / `keyring`). Downloads only books where the author explicitly enables official file downloads (online-only titles are flagged with the exact restriction reason) and optionally auto-cleans downloaded `.fb2` / `.fb2.zip` files with the built-in **Cleaner**.
- **OPDS 1.2 / 2.0:** connect public or self-hosted LAN/NAS catalogs (e.g. Calibre-Web, Kavita with opt-in local IP access) using `None / Basic / Bearer` authentication.
- **Storage Layout, Downloads & HTML Export:** adding a new local folder or ready-to-sync online library (or changing a local folder path) automatically scans its contents into the library list. By default, books in local folder libraries and online libraries are organized using the `{author_last} {author_first} {author_middle}/{series}/{serno} - {title}` template (under `online_libraries/<source_id>/` or a per-source custom folder; you can customize the template or use your Settings filename builder). During sync and downloads, non-empty book files that already exist in the target folder are automatically linked to the catalog and skipped without re-downloading or creating duplicates. Supports cancellable background catalog sync to `online_libraries_cache.sqlite`, search and status filtering (**All / In Cloud / Downloaded / DRM / ✓ On reader**), live `✓ ` highlighting for books already present on the connected e-reader, an **Open on Website** context menu action, **Select Undownloaded** and **Export HTML...** actions to export undownloaded titles with clickable website links for manual downloading, downloading selected or all available books, queuing downloaded books to the Converter, and direct **Send to Reader** delivery.

#### Available Library Path Template Tags
The path template controls folder layout and file naming when downloading from online libraries and when organizing files in local folder libraries. Use `/` to separate subfolders; the last segment defines the filename (the file extension is appended automatically). Empty tags and dangling separators (extra spaces or dashes) are cleaned up automatically, an empty `{series}` folder is omitted, and a completely empty author segment falls back to `Unknown Author`.

| Tag | Description |
| :--- | :--- |
| `{author}` | Full display name of the author (or multiple authors separated by commas) |
| `{author_last}` | Last name of the primary author (or full name for single-word names) |
| `{author_first}` | First name of the primary author (if present) |
| `{author_middle}` | Middle name / patronymic of the primary author (if present) |
| `{series}` | Book series name (subfolder is skipped when empty) |
| `{serno}` | Zero-padded series number (`01`, `02`, `10`) |
| `{serno_raw}` | Raw series number without leading zeros (`1`, `2`, `10`) |
| `{title}` | Book title |
| `{format}` | Lowercase file format/extension (`fb2`, `fb2.zip`, `epub`, `cbz`, etc.) |
| `{remote_id}` | Book identifier within the source |
| `{year}` | Publication year (if present in metadata) |

## 9. Auto-Updates, Themes & Keyboard Shortcuts

- **Auto-Updates:** checks GitHub Releases automatically (or via **Help → Check for Updates...** / **About**), downloads the exact build for your OS & CPU architecture, and verifies **SHA-256** before installation.
- **Themes & Languages:** 2 theme families (**Modern** and **Golden**) with **Auto / Light / Dark** modes (header `☀ / ☾` toggle) and instant **English / Russian** switching.

### Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Cmd+O` / `Ctrl+O` | Add FB2 / ZIP files |
| `Cmd+F` / `Ctrl+F` | Context-aware search on the active tab — Converter, Settings, Library, or Reader (`Esc` clears) |
| `Cmd+,` / `Ctrl+,` | Open Settings |
| `Cmd+Z` / `Ctrl+Z` | Undo last action |
| `Shift+Cmd+Z` / `Ctrl+Y` | Redo |
| `Alt+↑` / `Alt+↓` | Move selected rows up / down |
| `Delete` / `Backspace` | Remove selected books from the queue or connected e-reader |
| `Cmd+Enter` / `Ctrl+Enter` | Convert all books (or submit Edit Book / Batch Edit / Watch Folder dialogs) |
| `Shift+Cmd+Enter` / `Ctrl+Shift+Enter` | Convert selected books only |

## 10. Troubleshooting & Diagnostics

- **Conversion failure or layout issue:** open **FB2 Inspector...** to check XML/images, then run **Convert with Debug Report** to generate `*_fbc-report.zip`.
- **Application log & build number:** the **About** tab displays both version and build number (`3.0.0 (build 466)`), and **Open Log** opens `fbc_gui.log` (with a **Debug** toggle next to it for verbose diagnostics).
- **Report a bug:** open an issue in the `PDykun/versto` repository on GitHub with your Versto version/build and relevant lines from `fbc_gui.log`.
