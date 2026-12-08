"""Inspector tab "Ask AI": questions about the selected paper to Claude, ChatGPT models, Gemini or a local model.

The provider clients are in ``core/assistant.py`` (pure Python); API keys in ``core/secrets.py``. Reading the PDF and
the HTTP request run in a worker thread; text pieces come back through Qt signals connected to bound slots, so they are
handled on the GUI thread (architecture invariant 4).
"""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.assistant import (
    PDF_LIMIT_BYTES,
    PROVIDERS,
    QUICK_QUESTIONS,
    WEB_APPS,
    AssistantClient,
    AssistantError,
    AssistantSettings,
    ChatMessage,
    PaperContext,
    Usage,
    build_context,
    web_prompt,
)
from ..core.collection_ai import (
    MAP_INSTRUCTIONS,
    QUICK_PROJECT_QUESTIONS,
    SEARCH_TERMS_PROMPT,
    PaperAnswer,
    answers_csv,
    answers_markdown,
    build_catalogue,
    catalogue_message,
    chunk_pages,
    cited_keys,
    link_citations,
    local_search_terms,
    parse_search_terms,
    question_message,
    synthesis_message,
)
from ..core.collection_ai import web_prompt as project_web_prompt
from ..core.extractor import PdfReadError, read_pdf
from ..core.library import Library
from ..core.models import Collection, Paper
from ..core.secrets import KeyStore
from . import icons
from .mathview import MarkdownView

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Exchange:
    question: str
    answer: str = ""
    error: str = ""
    usage: Usage | None = None
    model: str = ""
    done: bool = False
    status: str = ""  # what is being done before the answer comes (reading PDFs, searching...)
    sources: str = ""  # project questions: what was sent besides the catalogue ("12 passages from 7 papers")
    each: bool = False  # "Ask each paper"
    rows: list[PaperAnswer] = field(default_factory=list)  # its answers, one per paper


@dataclass(slots=True)
class Conversation:
    exchanges: list[Exchange] = field(default_factory=list)

    def history(self) -> list[ChatMessage]:
        """Previous complete exchanges, sent with the next question (failed ones are left out)."""
        messages: list[ChatMessage] = []
        for exchange in self.exchanges:
            if exchange.done and exchange.answer and not exchange.error:
                messages += [ChatMessage("user", exchange.question), ChatMessage("assistant", exchange.answer)]
        return messages


# --------------------------------------------------------------------------- worker
class _Bridge(QObject):
    chunk = Signal(int, str)
    finished = Signal(int, object)  # Usage
    failed = Signal(int, str)
    context = Signal(int, object)  # PaperContext
    models = Signal(int, object)  # list[str] | str (error)
    # questions about a project
    progress = Signal(int, str)  # what the worker is doing
    indexed = Signal(int, int, str, object)  # paper id, PDF signature, [(page, text)]: stored on the GUI thread
    terms = Signal(int, object)  # search terms: the GUI searches the passages and lets the worker go on
    mapReady = Signal(int)  # "Ask each paper": the PDFs are indexed, the GUI confirms and prepares the requests
    mapped = Signal(int, object)  # PaperAnswer
    mapDone = Signal(int)  # every paper answered: the overview follows


@dataclass(slots=True)
class _Job:
    token: int
    settings: AssistantSettings
    key: str
    paper: Paper
    question: str
    history: list[ChatMessage]
    documents: list[tuple[str, Path]]  # (label, path) of the PDFs to read; the main PDF first
    send_pdf: bool
    max_chars: int
    context: PaperContext | None  # cached from a previous question
    cancel: threading.Event


def _run_job(job: _Job, bridge: _Bridge) -> None:
    try:
        context = job.context
        if context is None:
            pages: list[tuple[str, list[str]]] = []
            for label, path in job.documents:
                try:
                    pages.append((label, read_pdf(path).page_texts))
                except PdfReadError as exc:
                    log.warning("%s", exc)
            pdf_bytes = None
            main = job.documents[0][1] if job.documents and job.documents[0][0].startswith("Main") else None
            if job.send_pdf and main is not None:
                data = main.read_bytes()
                limit = PDF_LIMIT_BYTES.get(PROVIDERS[job.settings.provider].api, 0)
                pdf_bytes = data if len(data) <= limit else None
            context = build_context(
                job.paper, pages, max_chars=job.max_chars, pdf_bytes=pdf_bytes, pdf_name=main.name if main else ""
            )
            bridge.context.emit(job.token, context)
        client = AssistantClient(job.settings, job.key)
        try:
            usage = client.ask(
                context, job.history, job.question, lambda text: bridge.chunk.emit(job.token, text), job.cancel.is_set
            )
        finally:
            client.close()
        bridge.finished.emit(job.token, usage)
    except AssistantError as exc:
        bridge.failed.emit(job.token, str(exc))
    except Exception as exc:  # unexpected: shown in the conversation, logged with the traceback
        log.exception("Ask AI failed")
        bridge.failed.emit(job.token, f"{type(exc).__name__}: {exc}")


class _Cancelled(Exception):
    pass


@dataclass(slots=True)
class _ProjectJob:
    """A question about a project. The worker reads the PDFs not indexed yet, gets search terms, then waits for the
    GUI thread (SQLite lives there) to search the passages (``message``) or, for "Ask each paper", to confirm and
    build the requests (``map_inputs``); then it asks."""

    token: int
    settings: AssistantSettings
    key: str
    question: str
    history: list[ChatMessage]
    context: PaperContext  # kind "collection": the catalogue
    to_index: list[tuple[int, Path, str]]
    each: bool
    search_terms: bool
    parallel: int
    cancel: threading.Event
    resume: threading.Event = field(default_factory=threading.Event)
    message: str = ""  # the question with its passages (set by the GUI)
    map_inputs: list[tuple[Paper, PaperContext]] = field(default_factory=list)


def _wait(job: _ProjectJob) -> None:
    while not job.resume.wait(0.1):
        if job.cancel.is_set():
            raise _Cancelled
    job.resume.clear()
    if job.cancel.is_set():
        raise _Cancelled


def _add_usage(total: Usage, usage: Usage | None) -> None:
    if usage is not None:
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        total.cached_tokens += usage.cached_tokens


def _run_project_job(job: _ProjectJob, bridge: _Bridge) -> None:
    total = Usage()
    try:
        for number, (paper_id, path, signature) in enumerate(job.to_index, start=1):
            if job.cancel.is_set():
                raise _Cancelled
            bridge.progress.emit(job.token, f"Reading the PDFs of the project ({number} of {len(job.to_index)})...")
            try:
                pages = read_pdf(path).page_texts
            except PdfReadError as exc:
                log.warning("%s", exc)
                pages = []
            bridge.indexed.emit(job.token, paper_id, signature, chunk_pages(pages))
        on_text = lambda text: bridge.chunk.emit(job.token, text)  # noqa: E731
        client = AssistantClient(job.settings, job.key)
        try:
            if not job.each:
                terms = local_search_terms(job.question)
                if job.search_terms:
                    bridge.progress.emit(job.token, "Choosing what to look for in the PDFs...")
                    previous = next((m.text for m in reversed(job.history) if m.role == "user"), "")
                    asked = f"Previous question: {previous}\nQuestion: {job.question}" if previous else job.question
                    plain = PaperContext(0, "", "", kind="plain", instructions=SEARCH_TERMS_PROMPT)
                    try:
                        reply, usage = client.ask_text(plain, [], asked, job.cancel.is_set)
                        _add_usage(total, usage)
                        terms = parse_search_terms(reply) + terms
                    except AssistantError as exc:  # the question still goes, with the words of the question
                        log.info("search terms: %s", exc)
                bridge.terms.emit(job.token, terms)
                _wait(job)
                _add_usage(total, client.ask(job.context, job.history, job.message, on_text, job.cancel.is_set))
            else:
                bridge.mapReady.emit(job.token)
                _wait(job)
                answers = _ask_each(job, bridge, total)
                if job.cancel.is_set():
                    raise _Cancelled
                bridge.mapDone.emit(job.token)
                message = synthesis_message(job.question, answers)
                _add_usage(total, client.ask(job.context, [], message, on_text, job.cancel.is_set))
        finally:
            client.close()
        bridge.finished.emit(job.token, total)
    except _Cancelled:
        bridge.finished.emit(job.token, total)
    except AssistantError as exc:
        bridge.failed.emit(job.token, str(exc))
    except Exception as exc:
        log.exception("Ask AI about a project failed")
        bridge.failed.emit(job.token, f"{type(exc).__name__}: {exc}")


def _ask_each(job: _ProjectJob, bridge: _Bridge, total: Usage) -> list[PaperAnswer]:
    """The question to every paper, ``job.parallel`` requests at a time; answers come back as they are ready."""

    def one(paper: Paper, context: PaperContext) -> tuple[PaperAnswer, Usage | None]:
        if job.cancel.is_set():
            return PaperAnswer(paper, error="stopped"), None
        client = AssistantClient(job.settings, job.key)
        try:
            text, usage = client.ask_text(context, [], job.question, job.cancel.is_set)
            return PaperAnswer(paper, text.strip()), usage
        except AssistantError as exc:
            return PaperAnswer(paper, error=str(exc)), None
        finally:
            client.close()

    answers: list[PaperAnswer] = []
    with ThreadPoolExecutor(max_workers=max(1, job.parallel)) as pool:
        futures = [pool.submit(one, paper, context) for paper, context in job.map_inputs]
        for future in as_completed(futures):
            answer, usage = future.result()
            _add_usage(total, usage)
            answers.append(answer)
            bridge.mapped.emit(job.token, answer)
    return answers


def _list_models(token: int, settings: AssistantSettings, key: str, bridge: _Bridge) -> None:
    try:
        client = AssistantClient(settings, key)
        try:
            bridge.models.emit(token, client.list_models())
        finally:
            client.close()
    except AssistantError as exc:
        bridge.models.emit(token, str(exc))
    except Exception as exc:
        log.exception("Listing models failed")
        bridge.models.emit(token, f"{type(exc).__name__}: {exc}")


# --------------------------------------------------------------------------- settings dialog
class AssistantSettingsDialog(QDialog):
    """API keys and options. Keys go to the key store (encrypted with the Windows login), never to config.json."""

    def __init__(self, parent: QWidget | None, *, config: Any, keys: KeyStore, provider: str) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ask AI — Settings")
        self.setWindowIcon(icons.app_icon())
        self.setMinimumWidth(620)
        self.config, self.keys = config, keys
        self._keys: dict[str, str] = {}
        self._urls = dict(config.assistant_base_urls)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "<p>Answers come from the provider's <b>API</b>, used with your own API key and billed by the provider "
            "per use. A ChatGPT, Claude or Gemini <i>subscription</i> does not include API use: with a "
            "subscription, use <b>Ask in browser</b> in the panel instead. A local model (Ollama) needs no key and "
            "nothing leaves this computer.</p>"
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)
        form = QFormLayout()
        self.provider = QComboBox()
        for p in PROVIDERS.values():
            self.provider.addItem(p.label, p.id)
        self.provider.setCurrentIndex(max(0, self.provider.findData(provider)))
        form.addRow("Provider:", self.provider)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_link = QLabel()
        self.key_link.setOpenExternalLinks(True)
        self.key_link.setTextFormat(Qt.TextFormat.RichText)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key, 1)
        key_row.addWidget(self.key_link)
        form.addRow("API key:", key_row)
        self.url = QLineEdit()
        form.addRow("Server address:", self.url)
        self.workspace = QLineEdit(config.assistant_workspace_id)
        self.workspace.setPlaceholderText("Only for Claude keys that are not scoped to one workspace (wrkspc_...)")
        self.workspace_label = QLabel("Claude workspace ID:")
        form.addRow(self.workspace_label, self.workspace)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName("fieldLabel")
        form.addRow("", self.hint)
        self.send_pdf = QCheckBox("Send the PDF file itself (figures, tables, equations as printed; more tokens)")
        self.send_pdf.setToolTip("Claude, ChatGPT models and Gemini read PDF files; others always get the text")
        self.send_pdf.setChecked(config.assistant_send_pdf)
        form.addRow("", self.send_pdf)
        self.supplements = QCheckBox("Include the text of supplementary PDFs")
        self.supplements.setChecked(config.assistant_supplements)
        form.addRow("", self.supplements)
        self.max_chars = QSpinBox()
        self.max_chars.setRange(20, 2000)
        self.max_chars.setSingleStep(20)
        self.max_chars.setSuffix(" thousand characters")
        self.max_chars.setValue(config.assistant_max_chars // 1000)
        self.max_chars.setToolTip("About 4 characters per token: 300 thousand characters are about 75 thousand tokens")
        form.addRow("Paper text sent at most:", self.max_chars)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(256, 64000)
        self.max_tokens.setSingleStep(512)
        self.max_tokens.setSuffix(" tokens")
        self.max_tokens.setValue(config.assistant_max_tokens)
        form.addRow("Answer length at most:", self.max_tokens)
        self.passages = QSpinBox()
        self.passages.setRange(0, 100)
        self.passages.setSuffix(" passages")
        self.passages.setValue(config.assistant_passages)
        self.passages.setToolTip(
            "Questions about a project: pieces of the PDFs found for each question and sent with the catalogue "
            "(0: the catalogue only)"
        )
        form.addRow("Project questions:", self.passages)
        self.search_terms = QCheckBox("Let the model choose what to look for in the PDFs (a short extra request)")
        self.search_terms.setChecked(config.assistant_search_terms)
        form.addRow("", self.search_terms)
        layout.addLayout(form)
        self.store_note = QLabel(f"Keys are stored in: {keys.backend}.")
        self.store_note.setObjectName("fieldLabel")
        self.store_note.setWordWrap(True)
        layout.addWidget(self.store_note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        self._current = ""
        self.provider.currentIndexChanged.connect(self._show_provider)
        self._show_provider()

    def _remember(self) -> None:
        if self._current:
            self._keys[self._current] = self.key.text()
            self._urls[self._current] = self.url.text().strip()

    def _show_provider(self, *_args: Any) -> None:
        self._remember()
        pid = str(self.provider.currentData())
        p = PROVIDERS[pid]
        self._current = pid
        self.key.setText(self._keys.get(pid, self.keys.get(pid) if self.keys.is_stored(pid) else ""))
        self.key.setPlaceholderText(
            ("Stored: leave as is" if self.keys.is_stored(pid) else "Paste your API key")
            if p.needs_key
            else "Not needed" if p.local else "Optional"
        )
        self.key.setEnabled(not p.local)
        self.key_link.setText(f"<a href='{p.key_url}'>{'Get Ollama' if p.local else 'Get a key'}</a>" if p.key_url else "")
        self.url.setText(self._urls.get(pid, ""))
        self.url.setPlaceholderText(p.base_url or "https://your-server/v1")
        self.hint.setText(p.hint)
        self.workspace.setVisible(pid == "anthropic")
        self.workspace_label.setVisible(pid == "anthropic")

    def apply(self) -> str:
        """Store keys and options; returns the provider selected in the dialog."""
        self._remember()
        for pid, key in self._keys.items():
            if key.strip() != (self.keys.get(pid) if self.keys.is_stored(pid) else ""):
                self.keys.set(pid, key)
        c = self.config
        c.assistant_base_urls = {pid: url for pid, url in self._urls.items() if url}
        c.assistant_workspace_id = self.workspace.text().strip()
        c.assistant_send_pdf = self.send_pdf.isChecked()
        c.assistant_supplements = self.supplements.isChecked()
        c.assistant_max_chars = self.max_chars.value() * 1000
        c.assistant_max_tokens = self.max_tokens.value()
        c.assistant_passages = self.passages.value()
        c.assistant_search_terms = self.search_terms.isChecked()
        return self._current


class _QuestionEdit(QPlainTextEdit):
    submitted = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(event)


# --------------------------------------------------------------------------- the panel
class AssistantPanel(QWidget):
    """Questions about one paper, or about a project (``set_project``): its catalogue plus passages of its PDFs
    found for each question, or the same question to each paper ("Ask each paper") and an overview."""

    paperChanged = Signal(object)  # Paper whose notes were extended
    projectChanged = Signal(object)  # Collection whose notes were extended
    citationActivated = Signal(str)  # a citation key clicked in an answer
    _tokens = itertools.count(1)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.library: Library | None = None
        self.keys: KeyStore | None = None
        self._save_settings: Callable[[], None] = lambda: None
        self._launch: Callable[[QUrl], Any] = lambda url: None
        self._reveal: Callable[[Path], Any] = lambda path: None
        self.paper: Paper | None = None
        self.project: Collection | None = None
        self.project_papers: list[Paper] = []
        self.conversations: dict[Any, Conversation] = {}  # paper id, or ("project", collection id)
        self._contexts: dict[tuple[Any, ...], PaperContext] = {}
        self._job: _Job | _ProjectJob | None = None
        self._job_paper: Any = None  # the subject of the running job
        self._job_key: tuple[Any, ...] = ()
        self._models_token = 0
        self.bridge = _Bridge(self)
        self.bridge.chunk.connect(self._on_chunk)
        self.bridge.finished.connect(self._on_finished)
        self.bridge.failed.connect(self._on_failed)
        self.bridge.context.connect(self._on_context)
        self.bridge.models.connect(self._on_models)
        self.bridge.progress.connect(self._on_progress)
        self.bridge.indexed.connect(self._on_indexed)
        self.bridge.terms.connect(self._on_terms)
        self.bridge.mapReady.connect(self._on_map_ready)
        self.bridge.mapped.connect(self._on_mapped)
        self.bridge.mapDone.connect(self._on_map_done)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(80)
        self._render_timer.timeout.connect(self._render)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(4)
        self.provider = QComboBox()
        self.provider.setToolTip("Who answers")
        for p in PROVIDERS.values():
            self.provider.addItem(p.label, p.id)
        self.provider.currentIndexChanged.connect(self._on_provider_changed)
        # sized on a few characters, not on the longest entry: the panel must fit a portrait screen
        self.provider.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.provider.setMinimumContentsLength(8)
        top.addWidget(self.provider, 2)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setToolTip("Model (the list comes from the provider; you can also type a model name)")
        self.model.lineEdit().setPlaceholderText("model")
        self.model.currentTextChanged.connect(self._on_model_changed)
        self.model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(10)
        top.addWidget(self.model, 3)
        self.refresh_button = QToolButton()
        self.refresh_button.setObjectName("iconButton")
        self.refresh_button.setToolTip("Get the list of models from the provider")
        self.refresh_button.clicked.connect(self.refresh_models)
        top.addWidget(self.refresh_button)
        self.settings_button = QToolButton()
        self.settings_button.setObjectName("iconButton")
        self.settings_button.setToolTip("API keys and options")
        self.settings_button.clicked.connect(self.open_settings)
        top.addWidget(self.settings_button)
        layout.addLayout(top)

        self.info = QLabel()
        self.info.setObjectName("fieldLabel")
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.TextFormat.RichText)
        self.info.linkActivated.connect(self._on_info_link)
        layout.addWidget(self.info)

        self.transcript = MarkdownView()
        self.transcript.setObjectName("assistantTranscript")
        self.transcript.setFrameShape(QFrame.Shape.NoFrame)
        self.transcript.setOpenLinks(False)  # citation keys open a menu, web links the browser (_on_link)
        self.transcript.anchorClicked.connect(self._on_link)
        layout.addWidget(self.transcript, 1)

        quick = QHBoxLayout()
        quick.setSpacing(4)
        self.quick_buttons: list[QPushButton] = []
        self.project_quick_buttons: list[QPushButton] = []
        for questions, buttons in ((QUICK_QUESTIONS, self.quick_buttons),
                                   (QUICK_PROJECT_QUESTIONS, self.project_quick_buttons)):  # fmt: skip
            for label, question in questions:
                button = QPushButton(label)
                button.setObjectName("subtle")
                button.setToolTip(question)
                button.clicked.connect(lambda _c=False, q=question: self.ask(q))
                quick.addWidget(button)
                buttons.append(button)
        quick.addStretch(1)
        layout.addLayout(quick)

        self.question = _QuestionEdit()
        self.question.setPlaceholderText("Ask a question about this paper (Ctrl+Enter to send)")
        self.question.setFixedHeight(68)
        self.question.submitted.connect(self._send_clicked)
        layout.addWidget(self.question)
        bottom = QHBoxLayout()
        bottom.setSpacing(4)
        self.save_button = QPushButton("Save to Notes")
        self.save_button.setToolTip("Append the last question and answer to the notes of this document")
        self.save_button.clicked.connect(self.save_to_notes)
        self.copy_button = QPushButton("Copy")
        self.copy_button.setToolTip("Copy the last answer")
        self.copy_button.clicked.connect(self.copy_answer)
        self.clear_button = QPushButton("New")
        self.clear_button.setToolTip("Start a new conversation about this document")
        self.clear_button.clicked.connect(self.new_conversation)
        self.web_button = QToolButton()
        self.web_button.setObjectName("sortButton")  # themed like the other menu buttons
        self.web_button.setText("Ask in browser")
        self.web_button.setToolTip(
            "Use your ChatGPT / Claude / Gemini / Copilot subscription: the question is copied and the PDF is shown "
            "in its folder, to drag into the chat"
        )
        self.web_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.web_button)
        for name, url in WEB_APPS:
            menu.addAction(name).triggered.connect(lambda _c=False, n=name, u=url: self.ask_in_browser(n, u))
        self.web_button.setMenu(menu)
        self.table_button = QPushButton("Save Table...")
        self.table_button.setToolTip("Save the answers of each paper as a CSV file (for a spreadsheet)")
        self.table_button.clicked.connect(self.save_table)
        self.each_button = QPushButton("Ask Each Paper")
        self.each_button.setToolTip(
            "Ask the question of every paper of the project separately, with its full text, then get an overview "
            "of the answers (one request per paper)"
        )
        self.each_button.clicked.connect(lambda: self.ask_each(self.question.toPlainText()))
        self.send_button = QPushButton("Ask")
        self.send_button.setObjectName("primary")
        self.send_button.clicked.connect(self._send_clicked)
        for widget in (self.save_button, self.copy_button, self.clear_button, self.web_button, self.table_button):
            bottom.addWidget(widget)
        bottom.addStretch(1)
        bottom.addWidget(self.each_button)
        bottom.addWidget(self.send_button)
        layout.addLayout(bottom)
        self.refresh_icons()
        self._update_state()

    # ------------------------------------------------------------------ wiring
    def bind(
        self,
        library: Library,
        keys: KeyStore,
        *,
        save_settings: Callable[[], None],
        launch: Callable[[QUrl], Any],
        reveal: Callable[[Path], Any],
    ) -> None:
        self.library, self.keys = library, keys
        self._save_settings, self._launch, self._reveal = save_settings, launch, reveal
        config = library.config
        self.provider.blockSignals(True)
        self.provider.setCurrentIndex(max(0, self.provider.findData(config.assistant_provider)))
        self.provider.blockSignals(False)
        self._show_model()
        self._update_state()

    def refresh_icons(self) -> None:
        self.refresh_button.setIcon(icons.sync())
        self.settings_button.setIcon(icons.settings())

    @property
    def provider_id(self) -> str:
        return str(self.provider.currentData())

    def _settings(self) -> AssistantSettings:
        assert self.library is not None
        c = self.library.config
        return AssistantSettings(
            provider=self.provider_id,
            model=self.model.currentText().strip(),
            base_url=c.assistant_base_urls.get(self.provider_id, ""),
            max_tokens=c.assistant_max_tokens,
            workspace_id=c.assistant_workspace_id,
        )

    def _key(self) -> str:
        return self.keys.get(self.provider_id) if self.keys is not None else ""

    def _show_model(self) -> None:
        if self.library is None:
            return
        self.model.blockSignals(True)
        self.model.clear()
        current = self.library.config.assistant_models.get(self.provider_id, "")
        if current:
            self.model.addItem(current)
        self.model.setCurrentText(current)
        self.model.blockSignals(False)

    def _on_provider_changed(self, *_args: Any) -> None:
        if self.library is None:
            return
        self.library.config.assistant_provider = self.provider_id
        self._save_settings()
        self._show_model()
        self._update_state()
        if not self.model.currentText() and (self._key() or not PROVIDERS[self.provider_id].needs_key):
            self.refresh_models()

    def _on_model_changed(self, text: str) -> None:
        if self.library is None:
            return
        self.library.config.assistant_models[self.provider_id] = text.strip()
        self._save_settings()
        self._update_state()

    def refresh_models(self) -> None:
        if self.library is None:
            return
        self._models_token = next(self._tokens)
        self.info.setText("Getting the list of models...")
        threading.Thread(
            target=_list_models, args=(self._models_token, self._settings(), self._key(), self.bridge), daemon=True
        ).start()

    @Slot(int, object)
    def _on_models(self, token: int, result: object) -> None:
        if token != self._models_token:
            return
        if isinstance(result, str):
            self._update_state(error=result)
            return
        models = list(result)  # type: ignore[call-overload]
        current = self.model.currentText()
        self.model.blockSignals(True)
        self.model.clear()
        self.model.addItems(models)
        self.model.setCurrentText(current if current else (models[0] if models else ""))
        self.model.blockSignals(False)
        self._on_model_changed(self.model.currentText())
        self._update_state(note=f"{len(models)} models available." if models else "The provider listed no models.")

    def open_settings(self) -> None:
        if self.library is None or self.keys is None:
            return
        dialog = AssistantSettingsDialog(self, config=self.library.config, keys=self.keys, provider=self.provider_id)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        provider = dialog.apply()
        self._contexts.clear()  # options that shape the context may have changed
        self._save_settings()
        if provider != self.provider_id:
            self.provider.setCurrentIndex(self.provider.findData(provider))
        else:
            self._update_state()
            if not self.model.currentText():
                self.refresh_models()

    def _on_info_link(self, link: str) -> None:
        if link == "#settings":
            self.open_settings()

    # ------------------------------------------------------------------ subject and state
    def set_paper(self, paper: Paper | None) -> None:
        changed = self.project is not None or (paper.id if paper else None) != (self.paper.id if self.paper else None)
        self.paper, self.project, self.project_papers = paper, None, []
        if changed:
            self._render()
        self._update_state()

    def set_project(self, project: Collection | None, papers: list[Paper]) -> None:
        """Questions about a project: ``papers`` are its references (as shown in its list)."""
        changed = self.paper is not None or (project.id if project else None) != (
            self.project.id if self.project else None
        )
        self.paper, self.project, self.project_papers = None, project, list(papers)
        if changed:
            self._render()
        self._update_state()

    @property
    def subject(self) -> Any:
        """Key of the conversation shown: the paper id, or ("project", collection id); None without a subject."""
        if self.project is not None:
            return ("project", self.project.id)
        return self.paper.id if self.paper is not None else None

    def _conversation(self) -> Conversation | None:
        return self.conversations.get(self.subject) if self.subject is not None else None

    def _documents(self) -> list[tuple[str, Path]]:
        """PDFs whose text is sent: the main PDF, then (option) the supplementary PDFs on this computer."""
        assert self.library is not None and self.paper is not None
        documents: list[tuple[str, Path]] = []
        main = self.library.pdf_path(self.paper)
        if main is not None and main.is_file():
            documents.append((f"Main PDF: {main.name}", main))
        if self.library.config.assistant_supplements and self.paper.attachments:
            for attachment in self.library.attachments(self.paper.id):
                path = self.library.attachment_path(attachment)
                if attachment.is_pdf and path.is_file():
                    documents.append((f"Supplementary file: {attachment.display_name}", path))
        return documents

    def _context_key(self, documents: list[tuple[str, Path]]) -> tuple[Any, ...]:
        assert self.library is not None and self.paper is not None
        c = self.library.config
        stamps = tuple((str(p), p.stat().st_mtime) for _label, p in documents)
        send_pdf = c.assistant_send_pdf and PROVIDERS[self.provider_id].pdf_input
        return (self.paper.id, stamps, send_pdf, c.assistant_max_chars, PROVIDERS[self.provider_id].api)

    def _project_context(self) -> tuple[PaperContext, int]:
        """The catalogue of the project as the context of its questions, and the number of papers it describes."""
        assert self.library is not None and self.project is not None
        catalogue = build_catalogue(self.project_papers, self.library.config.assistant_max_chars)
        text = catalogue_message(catalogue, self.project.name)
        return PaperContext(paper_id=0, header=self.project.name, text=text, kind="collection"), catalogue.papers

    def _update_state(self, *, error: str = "", note: str = "") -> None:
        busy = self._job is not None
        is_project = self.project is not None and self.library is not None
        has_paper = self.paper is not None and self.library is not None
        has_subject = has_paper or (is_project and bool(self.project_papers))
        provider = PROVIDERS[self.provider_id]
        needs_key = provider.needs_key and not self._key()
        self.send_button.setText("Stop" if busy else "Ask")
        self.send_button.setEnabled(has_subject or busy)
        for button in self.quick_buttons:
            button.setVisible(not is_project)
        for button in self.project_quick_buttons:
            button.setVisible(is_project)
        for widget in (*self.quick_buttons, *self.project_quick_buttons, self.question):
            widget.setEnabled(has_subject and not busy)
        self.each_button.setVisible(is_project)
        self.each_button.setEnabled(has_subject and not busy)
        self.question.setPlaceholderText(
            f"Ask a question about this {'project' if is_project else 'paper'} (Ctrl+Enter to send)"
        )
        conversation = self._conversation()
        answered = bool(conversation and any(e.answer for e in conversation.exchanges))
        for widget in (self.save_button, self.copy_button, self.clear_button):
            widget.setEnabled(answered and not busy)
        self.save_button.setToolTip(
            f"Append the last question and answer to the notes of this {'project' if is_project else 'document'}"
        )
        last = self._last_answer()
        self.table_button.setVisible(is_project)
        self.table_button.setEnabled(bool(last is not None and last.rows) and not busy)
        self.web_button.setEnabled(has_subject)
        self.provider.setEnabled(not busy)
        self.model.setEnabled(not busy)
        if error:
            self.info.setText(f"<span style='color:#c42b1c'>{escape(error)}</span> &nbsp;<a href='#settings'>Settings</a>")
            return
        if not has_subject:
            self.info.setText(
                "This project has no references yet."
                if is_project
                else "Select one document to ask questions about it."
            )
            return
        if needs_key:
            self.info.setText(
                f"No API key for {escape(provider.label)}. <a href='#settings'>Add a key</a> "
                "&nbsp;or use <b>Ask in browser</b> with a subscription."
            )
            return
        where = "Stays on this computer." if provider.local else f"Sent to {escape(provider.label)}."
        if is_project:
            assert self.library is not None
            n = len(self.project_papers)
            with_pdf = sum(1 for p in self.project_papers if p.has_pdf)
            passages = self.library.config.assistant_passages
            found = f" and up to {passages} passages of their PDFs" if passages and with_pdf else ""
            what = f"The catalogue of the {n} references (abstracts, ratings, tags, notes){found} goes with a question."
            self.info.setText(f"{what} {where} {escape(note)}".strip())
            return
        assert self.paper is not None and self.library is not None
        documents = self._documents()
        cached = self._contexts.get(self._context_key(documents)) if documents else None
        if not documents:
            what = "No PDF on this computer: only the library record (title, authors, abstract) is sent."
        elif self.library.config.assistant_send_pdf and provider.pdf_input:
            what = f"The PDF file{' and supplementary text' if len(documents) > 1 else ''} is sent with each question."
        elif cached is not None:
            cut = " (cut at the configured length)" if cached.truncated else ""
            what = f"About {cached.estimated_tokens // 1000 or 1}k tokens of paper text{cut} are sent with each question."
        else:
            n = len(documents)
            what = f"The text of {n} PDF{'s' if n != 1 else ''} is sent with each question."
        self.info.setText(f"{what} {where} {escape(note)}".strip())

    # ------------------------------------------------------------------ asking
    def _send_clicked(self) -> None:
        if self._job is not None:
            self._job.cancel.set()
            if isinstance(self._job, _ProjectJob):
                self._job.resume.set()
            return
        self.ask(self.question.toPlainText())

    def _acknowledged(self) -> bool:
        """Once per cloud provider: what is sent where, and the warning about confidential manuscripts."""
        assert self.library is not None
        provider = PROVIDERS[self.provider_id]
        config = self.library.config
        if provider.local or provider.id in config.assistant_acknowledged:
            return True
        answer = QMessageBox.question(
            self,
            f"Ask AI — {provider.label}",
            f"The text of the paper (or the PDF file) and your questions are sent to {provider.label} with your API "
            "key, under the provider's terms.\n\n"
            "Do not send confidential documents, such as manuscripts you are reviewing: journals and funders forbid "
            "uploading them to AI services. For those, use a local model (Ollama).\n\nContinue?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        config.assistant_acknowledged = (*config.assistant_acknowledged, provider.id)
        self._save_settings()
        return True

    def _ready_to_ask(self) -> bool:
        provider = PROVIDERS[self.provider_id]
        if provider.needs_key and not self._key():
            self.open_settings()
            if not self._key():
                return False
        if not self.model.currentText().strip():
            self._update_state(error="Choose a model first (refresh the list with the button next to it).")
            return False
        return self._acknowledged()

    def ask(self, question: str) -> None:
        question = question.strip()
        if not question or self.library is None or self._job is not None:
            return
        if self.project is not None:
            self._ask_project(question, each=False)
            return
        if self.paper is None or not self._ready_to_ask():
            return
        provider = PROVIDERS[self.provider_id]
        settings = self._settings()
        documents = self._documents()
        key = self._context_key(documents)
        conversation = self.conversations.setdefault(self.paper.id, Conversation())
        exchange = Exchange(question, model=f"{provider.label} · {settings.model}")
        history = conversation.history()
        conversation.exchanges.append(exchange)
        send_pdf = self.library.config.assistant_send_pdf and provider.pdf_input
        self._job = _Job(
            token=next(self._tokens), settings=settings, key=self._key(), paper=self.paper, question=question,
            history=history, documents=documents, send_pdf=send_pdf, max_chars=self.library.config.assistant_max_chars,
            context=self._contexts.get(key), cancel=threading.Event(),
        )  # fmt: skip
        self._job_paper = self.paper.id
        self._job_key = key
        self.question.clear()
        self._render()
        self._update_state()
        threading.Thread(target=_run_job, args=(self._job, self.bridge), daemon=True).start()

    def ask_each(self, question: str) -> None:
        """The question to every paper of the project separately, then an overview of their answers."""
        question = question.strip()
        if not question:
            self._update_state(note="Write the question to ask of each paper first.")
            self.question.setFocus()
            return
        if self.project is not None and self.library is not None and self._job is None:
            self._ask_project(question, each=True)

    def _ask_project(self, question: str, *, each: bool) -> None:
        assert self.library is not None and self.project is not None
        if not self.project_papers or not self._ready_to_ask():
            return
        provider = PROVIDERS[self.provider_id]
        settings = self._settings()
        context, _described = self._project_context()
        subject = self.subject
        conversation = self.conversations.setdefault(subject, Conversation())
        shown = f"Ask each paper: {question}" if each else question
        exchange = Exchange(shown, model=f"{provider.label} · {settings.model}", each=each)
        history = conversation.history()
        conversation.exchanges.append(exchange)
        config = self.library.config
        wants_pdfs = each or config.assistant_passages > 0
        to_index = self.library.passages_to_index(self.project_papers) if wants_pdfs else []
        self._job = _ProjectJob(
            token=next(self._tokens), settings=settings, key=self._key(), question=question, history=history,
            context=context, to_index=to_index, each=each, search_terms=config.assistant_search_terms and wants_pdfs,
            parallel=1 if provider.local else 4, cancel=threading.Event(),
        )  # fmt: skip
        self._job_paper = subject
        self._job_key = ()
        self.question.clear()
        self._render()
        self._update_state()
        threading.Thread(target=_run_project_job, args=(self._job, self.bridge), daemon=True).start()

    def _current_exchange(self, token: int) -> Exchange | None:
        if self._job is None or token != self._job.token or self._job_paper is None:
            return None
        conversation = self.conversations.get(self._job_paper)
        return conversation.exchanges[-1] if conversation and conversation.exchanges else None

    def _project_job(self, token: int) -> _ProjectJob | None:
        job = self._job
        return job if isinstance(job, _ProjectJob) and job.token == token else None

    @Slot(int, object)
    def _on_context(self, token: int, context: object) -> None:
        if self._job is not None and token == self._job.token:
            self._contexts[self._job_key] = context  # type: ignore[assignment]

    @Slot(int, str)
    def _on_progress(self, token: int, text: str) -> None:
        exchange = self._current_exchange(token)
        if exchange is not None:
            exchange.status = text
            self._render()

    @Slot(int, int, str, object)
    def _on_indexed(self, token: int, paper_id: int, signature: str, chunks: object) -> None:
        """Passages read by the worker: stored here, on the thread of the database (also for a stopped job)."""
        if self.library is None:
            return
        try:
            self.library.store_passages(paper_id, signature, list(chunks))  # type: ignore[call-overload]
        except Exception:  # noqa: BLE001 - e.g. the paper was deleted meanwhile: it is simply not indexed
            log.exception("storing the passages of paper %s failed", paper_id)

    @Slot(int, object)
    def _on_terms(self, token: int, terms: object) -> None:
        job = self._project_job(token)
        exchange = self._current_exchange(token)
        if job is None or exchange is None or self.library is None:
            return
        papers = self._papers_of_job()
        ids = [p.id for p in papers]
        limit = self.library.config.assistant_passages
        searched = limit > 0 and any(p.has_pdf for p in papers)
        passages = self.library.find_passages(ids, list(terms), limit=limit) if searched else []  # type: ignore[call-overload]
        keys = {p.id: p.citation_key for p in papers}
        job.message = question_message(job.question, passages, keys, searched=searched)
        if passages:
            n = len({p.paper_id for p in passages})
            exchange.sources = (
                f"{len(passages)} passage{'s' if len(passages) != 1 else ''} from {n} paper{'s' if n != 1 else ''}"
            )
        exchange.status = "Waiting for the answer..."
        self._render()
        job.resume.set()

    def _papers_of_job(self) -> list[Paper]:
        return self.project_papers if self._job_paper == self.subject else []

    @Slot(int)
    def _on_map_ready(self, token: int) -> None:
        """Every PDF is indexed: confirm the number of requests, then build one context per paper."""
        job = self._project_job(token)
        exchange = self._current_exchange(token)
        if job is None or exchange is None or self.library is None:
            return
        papers = self._papers_of_job()
        max_chars = self.library.config.assistant_max_chars
        inputs = []
        for paper in papers:
            pages = self.library.db.page_texts(paper.id)
            context = build_context(paper, [("Main PDF", pages)] if pages else [], max_chars=max_chars)
            context.instructions = MAP_INSTRUCTIONS
            inputs.append((paper, context))
        tokens = sum(c.estimated_tokens for _p, c in inputs)
        provider = PROVIDERS[self.provider_id]
        without = sum(1 for p, c in inputs if not c.text)
        missing = f"\n\n{without} of them have no PDF text on this computer: only their record is sent." * bool(without)
        where = "runs on this computer" if provider.local else f"sends about {tokens // 1000 or 1}k tokens of text"
        answer = QMessageBox.question(
            self,
            "Ask each paper",
            f"Ask this question of each of the {len(inputs)} papers of the project separately? It {where} "
            f"({len(inputs)} requests), then one more request for the overview.{missing}",
        )
        if answer != QMessageBox.StandardButton.Yes:
            job.cancel.set()
            job.resume.set()
            conversation = self.conversations.get(self._job_paper)
            if conversation and conversation.exchanges and conversation.exchanges[-1] is exchange:
                conversation.exchanges.pop()
            self._job = None
            self._render()
            self._update_state()
            return
        job.map_inputs = inputs
        exchange.status = f"Asking each paper (0 of {len(inputs)})..."
        self._render()
        job.resume.set()

    @Slot(int, object)
    def _on_mapped(self, token: int, answer: object) -> None:
        job = self._project_job(token)
        exchange = self._current_exchange(token)
        if job is None or exchange is None or not isinstance(answer, PaperAnswer):
            return
        exchange.rows.append(answer)
        exchange.status = f"Asking each paper ({len(exchange.rows)} of {len(job.map_inputs)})..."
        if not self._render_timer.isActive():
            self._render_timer.start()

    @Slot(int)
    def _on_map_done(self, token: int) -> None:
        exchange = self._current_exchange(token)
        if exchange is not None:
            exchange.answer = f"{answers_markdown(exchange.rows)}\n\n**Overview**\n\n"
            exchange.status = ""
            self._render()

    @Slot(int, str)
    def _on_chunk(self, token: int, text: str) -> None:
        exchange = self._current_exchange(token)
        if exchange is not None:
            exchange.answer += text
            exchange.status = ""
            if not self._render_timer.isActive():
                self._render_timer.start()

    @Slot(int, object)
    def _on_finished(self, token: int, usage: object) -> None:
        exchange = self._current_exchange(token)
        if exchange is None:
            return
        exchange.usage = usage if isinstance(usage, Usage) else None
        exchange.done = True
        exchange.status = ""
        if self._job is not None and self._job.cancel.is_set():
            if exchange.each and exchange.rows and not exchange.answer:
                exchange.answer = answers_markdown(exchange.rows)
            exchange.answer += "\n\n*[stopped]*"
        self._job = None
        self._render()
        self._update_state()

    @Slot(int, str)
    def _on_failed(self, token: int, message: str) -> None:
        exchange = self._current_exchange(token)
        if exchange is None:
            return
        exchange.error, exchange.done, exchange.status = message, True, ""
        if exchange.each and exchange.rows and not exchange.answer:
            exchange.answer = answers_markdown(exchange.rows)
        self._job = None
        self._render()
        self._update_state(error=message)

    def _known_keys(self, conversation: Conversation) -> list[str]:
        """Keys that answers may cite: the project's, and those of the library cited in the answers."""
        keys = {p.citation_key for p in self.project_papers}
        if self.library is not None:
            for exchange in conversation.exchanges:
                for key in cited_keys(exchange.answer):
                    if key not in keys and self.library.db.get_paper_by_citation_key(key) is not None:
                        keys.add(key)
        return sorted(keys)

    def _render(self) -> None:
        """The conversation as Markdown, formulas typeset (answers are Markdown with LaTeX mathematics)."""
        conversation = self._conversation()
        if conversation is None or not conversation.exchanges:
            if self.project is not None:
                self.transcript.setHtml(
                    f"<p style='color:gray'>Ask about the project <b>{escape(self.project.name)}</b>: which papers "
                    "treat a topic, how their methods compare, what is left open, a related-work paragraph... "
                    "Answers cite the papers with their citation keys (click one to open it). <b>Ask Each Paper</b> "
                    "puts the question to every paper with its full text and sums up the answers.</p>"
                )
                return
            title = escape(self.paper.meta.title or self.paper.citation_key) if self.paper else ""
            self.transcript.setHtml(
                f"<p style='color:gray'>Ask about <b>{title}</b>: its assumptions, equations, methods, results... "
                "Answers cite pages as (p. N). Check important statements in the paper.</p>"
                if self.paper
                else ""
            )
            return
        keys = self._known_keys(conversation) if self.project is not None else []
        parts = []
        for exchange in conversation.exchanges:
            question = exchange.question.replace("\n", "  \n> ")
            parts.append(f"> **You:** {question}\n")
            answer = exchange.answer
            if exchange.each and exchange.rows and not exchange.answer:
                answer = answers_markdown(exchange.rows)
            if answer:
                parts.append(link_citations(answer, keys) if keys else answer)
            if exchange.status:
                parts.append(f"*{escape(exchange.status)}*")
            elif not answer and not exchange.error:
                parts.append("*...*")
            if exchange.error:
                parts.append(f"**Error:** {exchange.error}")
            if exchange.done and not exchange.error:
                usage = exchange.usage.describe() if exchange.usage else ""
                extra = " · ".join(x for x in (escape(exchange.model), exchange.sources, usage) if x)
                parts.append(f"<sub>{extra}</sub>")
            parts.append("\n---\n")
        bar = self.transcript.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        self.transcript.show_markdown("\n\n".join(parts))
        if at_end or self._job is not None:
            bar.setValue(bar.maximum())

    def _on_link(self, url: QUrl) -> None:
        if url.scheme() == "jref" and url.path().startswith("cite/"):
            self.citationActivated.emit(url.path().removeprefix("cite/"))
        elif url.scheme() in ("http", "https", "mailto"):
            self._launch(url)

    # ------------------------------------------------------------------ actions on answers
    def _last_answer(self) -> Exchange | None:
        conversation = self._conversation()
        if conversation is None:
            return None
        return next((e for e in reversed(conversation.exchanges) if (e.answer or e.rows) and not e.error), None)

    def copy_answer(self) -> None:
        exchange = self._last_answer()
        if exchange is not None:
            QGuiApplication.clipboard().setText(exchange.answer or answers_markdown(exchange.rows))

    def save_to_notes(self) -> None:
        exchange = self._last_answer()
        if exchange is None or self.library is None:
            return
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        answer = (exchange.answer or answers_markdown(exchange.rows)).strip()
        block = f"[{stamp} · Ask AI · {exchange.model}]\nQ: {exchange.question}\n\n{answer}\n"
        if self.project is not None:
            project = self.library.db.get_collection(self.project.id)
            if project is None:
                return
            notes = f"{project.notes.rstrip()}\n\n{block}" if project.notes.strip() else block
            self.project = self.library.set_collection_notes(project.id, notes)
            self.projectChanged.emit(self.project)
            return
        if self.paper is None:
            return
        paper = self.library.get_paper(self.paper.id)
        notes = f"{paper.notes.rstrip()}\n\n{block}" if paper.notes.strip() else block
        updated = self.library.update_flags(paper.id, notes=notes)
        self.paperChanged.emit(updated)

    def save_table(self) -> None:
        """The answers of the last "Ask each paper" as a CSV file."""
        exchange = self._last_answer()
        if exchange is None or not exchange.rows or self.project is None:
            return
        name = f"{self.project.slug or 'project'}-answers.csv"
        path, _filter = QFileDialog.getSaveFileName(self, "Save the answers of each paper", name, "CSV files (*.csv)")
        if not path:
            return
        question = exchange.question.removeprefix("Ask each paper: ")
        Path(path).write_text(answers_csv(question, exchange.rows), encoding="utf-8-sig", newline="")
        self._update_state(note=f"Saved {Path(path).name}.")

    def new_conversation(self) -> None:
        if self.subject is not None:
            self.conversations.pop(self.subject, None)
            self._render()
            self._update_state()

    def ask_in_browser(self, name: str, url: str) -> None:
        """Subscription route: copy the prompt, open the chat site, show the PDF so that it can be dragged in."""
        if self.library is None:
            return
        if self.project is not None:
            catalogue = build_catalogue(self.project_papers, self.library.config.assistant_max_chars)
            QGuiApplication.clipboard().setText(
                project_web_prompt(self.project.name, catalogue, self.question.toPlainText())
            )
            self._launch(QUrl(url))
            self._update_state(
                note=f"{name} opened in the browser: paste (Ctrl+V) the catalogue of the project with the question "
                "and send (the PDFs are not included)."
            )
            return
        if self.paper is None:
            return
        QGuiApplication.clipboard().setText(web_prompt(self.paper, self.question.toPlainText()))
        self._launch(QUrl(url))
        pdf = self.library.pdf_path(self.paper)
        if pdf is not None and pdf.is_file():
            self._reveal(pdf)
            how = "drag the PDF (shown in its folder) into the chat, paste the question (Ctrl+V) and send"
        else:
            how = "paste the question (Ctrl+V) and send (this document has no PDF on this computer)"
        self._update_state(note=f"{name} opened in the browser: {how}.")


__all__ = ["AssistantPanel", "AssistantSettingsDialog", "Conversation", "Exchange"]
