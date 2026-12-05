# Code signing policy

**Status:** JRef has applied, or is about to apply, to the free code signing program of the SignPath
Foundation for its Windows installer. Until the project is accepted, the Windows installer is published
unsigned; the macOS and Linux packages are not covered by this program (see below).

Once accepted, Windows releases are signed as follows:
*Free code signing provided by [SignPath.io](https://signpath.io), certificate by
[SignPath Foundation](https://signpath.org).*

## What is signed

Only the Windows installer `JRef-<version>-Setup.exe`, built by GitHub Actions from this repository
(`.github/workflows/release.yml`, `packaging/windows/build_windows.py`) for a release tag. The build is fully
automated; nothing is built or changed by hand. The installer contains components of other open-source
projects (the Python runtime, Qt for Python, PyMuPDF and the other packages listed in its `LICENSES.txt`); they
are distributed as their maintainers publish them and are not signed by this project.

The macOS app is signed ad hoc (not notarised by Apple) and the Ubuntu / Debian package is not signed; each
release lists the SHA-256 checksums of all its files in `SHA256SUMS.txt`.

## Team roles

| Role | Members |
|---|---|
| Committers and reviewers | [jciambella](https://github.com/jciambella) |
| Approvers (approve every signing request) | [jciambella](https://github.com/jciambella) |

Changes by anyone else are reviewed by a committer before they are merged. All members use multi-factor
authentication for GitHub and SignPath.

## Privacy

JRef transfers no information to other networked systems unless the user asks for it or turns it on; the
details, and how to turn each transfer off, are in the [privacy policy](privacy.md). The Windows installer
shows this summary during installation.
