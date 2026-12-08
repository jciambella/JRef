# Privacy policy

JRef runs on your computer and keeps your library there. It has no account, no telemetry, no analytics and no
update check, and it transfers no information to other networked systems unless you ask for it or turn it on,
as described below.

## What JRef sends, and to whom

| When | What is sent | To | How to avoid it |
|---|---|---|---|
| You import a PDF (drag and drop, *Import PDFs*, the inbox folder) and **Look up the details of imported PDFs online** is on (the default) | The DOI, arXiv ID or title found in the PDF | Crossref (`api.crossref.org`), arXiv (`export.arxiv.org`), OpenAlex (`api.openalex.org`) | Turn the option off in **Preferences ▸ Online metadata**. Imports then use only what the PDF contains and wait in the Inbox for you to check them. |
| You choose **Look Up Metadata** or **Add by DOI or arXiv ID** | The DOI, arXiv ID or title you look up | The same three services | Do not use these commands. |
| Any of the requests above | The contact e-mail of **Preferences ▸ Online metadata**, if you entered one, in the request's `User-Agent` header (Crossref and OpenAlex ask for it to give faster service) | The same three services | Leave the field empty. |
| You ask a question in **Ask AI** (Study mode) | The text of the paper (or, if you allow it, the PDF file), its supplementary PDFs and your question; for a question about a project, the catalogue of its papers (records, abstracts, your ratings, tags and notes) and passages of their PDFs, or with *Ask Each Paper* the text of each paper | The provider you chose and configured: Anthropic, OpenAI, Google, your own OpenAI-compatible server, or Ollama on your computer | Do not use Ask AI, or use a local model through Ollama, which keeps everything on your computer. JRef shows a notice the first time you use each cloud provider. |
| You choose **Ask in browser**, open a DOI or a web address | Nothing is sent by JRef: your web browser opens the page | | |

JRef does not send the PDFs you import, your notes, tags or projects anywhere. When you share a library between
devices, JRef writes change files into the synchronised folder you chose; your sync application (Dropbox,
Google Drive, OneDrive, Qsync, Syncthing...) transfers them, under that service's own privacy policy.

API keys for Ask AI are stored on your computer only (Windows: encrypted with your Windows account; elsewhere
in the system keyring when available, otherwise in a file only your user account can read), never in the settings file or the synchronised folder.

## Third-party services

Requests to Crossref, arXiv, OpenAlex and the Ask AI providers are governed by those services' own terms and
privacy policies, which you can read on their websites. JRef bundles open-source components (Python, Qt for
Python, PyMuPDF and others, listed in `LICENSES.txt` of the Windows installation); none of them sends data on
its own.

## Contact

Questions about this policy: open an issue at <https://github.com/jciambella/JRef/issues>.
