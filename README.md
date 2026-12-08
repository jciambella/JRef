<img src="packaging/branding/jref_logo_ribbon.svg" width="96" alt="JRef logo">

# JRef — Journal Reference Manager

JRef is a local, file-first reference manager for people who write papers in LaTeX. Every PDF is stored once,
named after its citation key, and every project keeps its own BibTeX file up to date — if you like, directly
inside the folder of the manuscript you are writing.

## What it does

- **Import by drag and drop.** JRef hashes the PDF (SHA-256, so duplicates are refused), reads the DOI or arXiv
  ID from the first pages, fetches the record from Crossref or arXiv, and falls back to an OpenAlex title search
  when the PDF prints no identifier. A reference without its PDF can be added from its **DOI or arXiv ID**
  (`Ctrl+Shift+D`; several at once, links from doi.org and arxiv.org work too).
- **Deterministic keys and file names.** `Surname_Year`, `Surname1_Surname2_Year`, `Surname1_et_al_Year`, with
  `a`, `b`, … on collisions. The same string is the BibTeX key and the file name: `pdfs/<year>/<key>.pdf`.
- **Projects are logical collections.** One PDF can belong to any number of projects without being copied.
  Each project writes `bibtex/<project>.bib` (and optionally a second copy wherever your `.tex` lives);
  acronyms and proper names in titles are protected with braces (`{Mullins}`, `{FEM}`).
- **Search** over metadata and the full text of the PDFs (SQLite FTS5), with field syntax such as
  `author:anand journal:solids year:2015-2020 rating:>=4 is:unread`.
- **Ratings** from one to five stars, set on the reference sheet, in the table, from the context menu or with the
  keys `1`-`5` in the list (`0` clears); filter and sort by them.
- Supplementary files per entry, notes, an inbox folder that imports whatever you save into it, and a
  Mendeley import that leaves your PDFs where they are.
- **Several devices** (PCs and an Android app) share one library through any synchronised folder — Dropbox,
  Google Drive, OneDrive, Qsync, Syncthing — using per-device change journals instead of a shared database.
- **Share a project as a ZIP.** Right-click a project › *Export PDFs as ZIP…* writes one archive with its PDFs,
  each named after its citation key, plus the project's `.bib` (optionally supplementary files and sub-projects),
  ready to send to colleagues. The library itself is not touched.
- **Manuscript check.** A project whose `.bib` is also written next to a manuscript compares the keys its `.tex`
  files cite with the project: cited but missing (one click adds those the library has), and never cited.
- **Ask AI** about a paper in Study mode, with your own API key (OpenAI, Anthropic, Google) or a local model (Ollama).
  Notes are Markdown with LaTeX mathematics: the preview and the answers show the formulas typeset
  (`$...$`, `$$...$$`, `\(...\)`, `\[...\]`, `equation`/`align` environments, fenced `math`/`latex` blocks), and
  copying them gives back their LaTeX.
- **Ask AI about a whole project**: the catalogue of its papers (abstracts, your ratings, tags and notes) plus
  passages of their PDFs found for each question; answers cite with `\cite{Key}`, and the keys open the papers.
  *Ask Each Paper* puts one question to every paper and tabulates the answers (CSV), then sums them up.
- **Fits the desktop.** Right-click › *Open With* lists the PDF viewers your system knows (Windows: the same
  list as Explorer, plus *Choose Another App…*) without changing the default one. Starting JRef again brings
  the open window to the front instead of a second copy, and the window adapts to narrow and portrait
  screens: chips wrap, the reference sheet moves below the list.

## The window

![JRef 0.8: shelf, project header with the manuscript check, filter chips, rows view and reference sheet](docs/images/jref-0.8-workspace.png)

The navy **shelf** on the left holds the **Inbox** (imports whose details still need a check), the **Library**,
your **projects** (each with the state of its `.bib` file) and your **saved searches**. Above the list, **chips**
filter by rating, read state, PDF, project, year, author, venue and tag; the list shows one reference per row with
its citation key first (or a classic **table**, `Ctrl+2`). The **reference sheet** on the right edits the details
and shows the `\cite` command and the exact BibTeX entry. `Ctrl+K` searches, or runs a command when you type `>`
first; `Ctrl+J` opens **Study mode** (notes and Ask AI for one paper).

## Download

Get the package for your system from the **[latest release](https://github.com/jciambella/JRef/releases/latest)**;
each one brings its own Python, nothing else is needed.

| System | File | Install |
|---|---|---|
| Windows 10 / 11 | `JRef-<version>-Setup.exe` | Run it: installs for your account, no administrator rights. |
| macOS 12 or later | `JRef-<version>-macOS-arm64.dmg` (Apple silicon) or `-x86_64.dmg` (Intel) | Drag JRef to Applications. First start: *System Settings ▸ Privacy & Security ▸ Open Anyway* (the app is not notarised by Apple). |
| Ubuntu 22.04 or later | `jref_<version>_amd64.deb` | `sudo apt install ./jref_<version>_amd64.deb` |

Details, uninstalling and building the packages yourself: [docs/setup.md](docs/setup.md).
[Code signing policy](docs/code-signing-policy.md) · [Privacy policy](docs/privacy.md)

**From source** (Windows, macOS, Linux; Python 3.11 or later):

```bash
git clone https://github.com/jciambella/JRef jref
cd jref
python -m venv .venv
.venv\Scripts\activate          # Windows;  macOS/Linux: source .venv/bin/activate
pip install -e ".[gui]"
python -m bibmanager            # or simply: jref
```

On first start JRef asks for the library folder. Read [docs/setup.md](docs/setup.md) before putting it in a
cloud-synchronised folder.

## Documentation

| Document | Contents |
|---|---|
| [docs/setup.md](docs/setup.md) | Installation, the library folder, keeping it in Dropbox / Google Drive / OneDrive, a second computer |
| [docs/privacy.md](docs/privacy.md) | What JRef sends over the network, to whom, and how to turn it off |
| [docs/code-signing-policy.md](docs/code-signing-policy.md) | Code signing policy: what is signed, by whom, team roles |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version |
| [docs/ai-assistant.md](docs/ai-assistant.md) | Ask AI: OpenAI API key step by step, other providers, costs and privacy |
| [ANDROID.md](ANDROID.md) | How sharing between devices works, the phone app, building the APK |
| [SPEC.md](SPEC.md) | Functional specification, database schema, metadata pipeline |

## Repository layout

```
bibmanager/core/     pure Python: database, storage, extractor, bibtex_manager, sync, assistant, ...
bibmanager/gui/      desktop application (PySide6)
bibmanager/mobile/   Android application (Kivy)
tests/               pytest suite (core, GUI, import, sync, assistant)
packaging/           Windows installer, Android build, branding, maintenance tools
.github/workflows/   release.yml: tests on Windows/macOS/Ubuntu, then the three packages for every tag v*;
                     android.yml builds the APK on every push to main
```

The Python package keeps its historical name `bibmanager`; the product is JRef.

## Development

```bash
pip install -e ".[gui,dev]"
pytest
```

The core tests run without Qt; the GUI tests need PySide6 (`QT_QPA_PLATFORM=offscreen` on a headless machine).

## Licence

JRef is free software: you can redistribute it and/or modify it under the terms of the
[GNU Affero General Public License](LICENSE), version 3 or (at your option) any later version. It is distributed
without any warranty. The components it bundles keep their own licences, all compatible with this one: Qt for
Python (LGPL-3.0), PyMuPDF (AGPL-3.0), Unidecode (GPL-2.0-or-later), httpx, bibtexparser, watchdog and the
formula typesetter ziamath with ziafont and latex2mathml (permissive licences), Python (PSF), the Source Serif 4,
JetBrains Mono and STIX Two Math fonts (OFL-1.1) and DejaVu Sans (Bitstream Vera licence).
