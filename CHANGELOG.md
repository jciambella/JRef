# Changelog

## 0.10.0

- **Ratings from one to five stars** instead of a single star. Click a star on the reference sheet or in the
  *Rating* column of the table (the same star again clears it), use *Rating* in the context menu, or press `1`-`5`
  in the list (`0` clears). In the rows view the star of a reference shows its number of stars; clicking it offers
  the ratings. The *Rating* chip filters (five stars, four or more, ... , not rated), *Sort: Rating, best first*
  sorts, and the search accepts `rating:4`, `rating:>=3`, `rating:2-4`, `rating:0` (also `stars:`; `is:rated`).
  References starred before this version have **three stars**. Ratings travel between devices; a device with an
  older JRef, and the phone app, still see a star, and a star given there counts as three.
- **LaTeX formulas typeset** in the notes preview and in Ask AI answers: `$...$` and `\(...\)` inline,
  `$$...$$`, `\[...\]` and the `equation`/`align`/`gather` environments displayed, and fenced `math` or `latex`
  blocks that contain only formulas. Copying gives the LaTeX back; a formula that cannot be typeset is shown as
  written. Formulas follow the light and dark theme. Ask AI is now told to write mathematics this way, not in code
  blocks.
- Database schema v6 (a `rating` column); the upgrade is automatic and does not re-send the library to other
  devices.

## 0.9.0

First public release: free software, and packages for Windows, macOS and Ubuntu on the GitHub releases page.

- **Licence:** JRef is free software under the GNU Affero General Public License, version 3 or later.
- **Packages for macOS and Ubuntu**, built by GitHub Actions next to the Windows installer: a disk image for
  Apple silicon and one for Intel Macs, and a `.deb` package for Ubuntu 22.04 or later.
- **Add by DOI or arXiv ID** (`Ctrl+Shift+D`, also in the menu of *Import PDFs*): paste one or more DOIs or arXiv
  IDs, or their doi.org / arxiv.org links; the details are fetched from Crossref or arXiv and the references are
  added, without a PDF, to the selected project. A DOI already in the library is only added to the project.
- **Open With** in the context menu of a reference: the PDF viewers your system knows (on Windows the same list
  as Explorer, plus *Choose Another App...*), without changing the default one.
- **One JRef at a time:** starting JRef again brings the open window to the front instead of a second copy
  working on the same library.
- **Narrow and portrait screens:** the window can now be about 550 pixels wide instead of 1280; the filter chips
  wrap, the reference sheet moves below the list and Ask AI below the notes.
- **Privacy:** a new option, *Preferences ▸ Online metadata ▸ Look up the details of imported PDFs online*, turns
  off the automatic look-ups on import; see the [privacy policy](docs/privacy.md).
- **Share a project as a ZIP:** right-click a project ▸ *Export PDFs as ZIP...* (its PDFs named after their
  citation keys, plus its `.bib` file).
- Windows installer: shows the privacy summary, installs the licence, and asks you to close a running JRef
  before replacing it.
