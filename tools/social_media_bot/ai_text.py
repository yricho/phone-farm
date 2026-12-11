"""Generate post texts with a free OpenRouter model.

The dashboard's **Buat teks dengan AI** button calls :class:`OpenRouterTextGenerator`
to write one short, casual Indonesian status for a Facebook post. The API key
comes from the ``OPENROUTER_API_KEY`` environment variable (never from the
command line, where other users could see it with ``ps``) and is never logged.

The default model is ``google/gemma-4-31b-it:free`` (steadier Indonesian than
the random free models). When it is rate-limited (HTTP 429) or retired (404),
one more request goes to ``openrouter/free``, OpenRouter's router over the
currently available free models. Set ``OPENROUTER_MODEL`` (or
``--openrouter-model``) to choose another model.

Only the Python standard library is used.

Example::

    export OPENROUTER_API_KEY=sk-or-...
    python -c "from ai_text import from_env; print(from_env().generate('kopi pagi'))"
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

__all__ = [
    "DEFAULT_MODEL",
    "AiTextError",
    "OpenRouterTextGenerator",
    "from_env",
]

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
#: Free Gemma model used by default (see https://openrouter.ai/models).
DEFAULT_MODEL = "google/gemma-4-31b-it:free"
#: Router over OpenRouter's free models, used when the main model is
#: rate-limited or gone.
FALLBACK_MODEL = "openrouter/free"
#: HTTP statuses that switch to the fallback model.
_FALLBACK_STATUSES = frozenset({404, 429})
#: Environment variables read by :func:`from_env`.
API_KEY_ENV = "OPENROUTER_API_KEY"
MODEL_ENV = "OPENROUTER_MODEL"
#: Fallback key file next to this module (git-ignored). The environment
#: variable wins when both are set.
KEY_FILE_NAME = "openrouter.key"
DEFAULT_KEY_FILE = Path(__file__).resolve().with_name(KEY_FILE_NAME)
#: Longest topic accepted from the dashboard.
MAX_TOPIC_CHARS = 200
#: Longest post text returned (Facebook allows far more; statuses stay short).
MAX_POST_CHARS = 500
#: Token budget per request; room for a reasoning model's thinking plus answer.
MAX_TOKENS = 1200
#: Requests made when the answer comes back empty.
ATTEMPTS = 2
#: Most alternatives asked for in one request.
MAX_ALTERNATIVES = 5
#: Line that separates alternatives in a multi-text answer.
_SEPARATOR = "---"

_SYSTEM_PROMPT = (
    "Kamu menulis status Facebook singkat dalam Bahasa Indonesia sehari-hari "
    "untuk akun pribadi. Tulis tepat satu postingan, 1 sampai 3 kalimat, santai "
    "dan sopan. Boleh satu emoji. Jangan pakai tagar berlebihan, jangan pakai "
    "tautan, dan jangan pakai tanda kutip. Balas hanya dengan teks postingan, "
    "tanpa penjelasan."
)

_SYSTEM_PROMPT_MANY = (
    "Kamu menulis status Facebook singkat dalam Bahasa Indonesia sehari-hari "
    "untuk akun pribadi. Tulis beberapa versi yang berbeda satu sama lain, "
    "masing-masing 1 sampai 3 kalimat, santai dan sopan. Boleh satu emoji per "
    "versi. Jangan pakai tagar berlebihan, tautan, tanda kutip, nomor, atau "
    f"penjelasan. Pisahkan setiap versi dengan satu baris berisi {_SEPARATOR} saja."
)

_SYSTEM_PROMPT_REWRITE = (
    "Kamu menulis ulang postingan Facebook dalam Bahasa Indonesia. Buat "
    "beberapa versi yang maknanya sama dengan teks asli, tetapi susunan kata "
    "dan kalimatnya berbeda satu sama lain. Pertahankan persis semua tautan, "
    "@mention, tagar, nomor telepon, harga, angka, tanggal, nama orang, nama "
    "produk, dan nama tempat. Jangan menambah informasi, janji, atau ajakan "
    "baru. Panjangnya mirip teks asli dan boleh tetap memakai baris baru. "
    "Jangan pakai tanda kutip, nomor urut, atau penjelasan. Pisahkan setiap "
    f"versi dengan satu baris berisi {_SEPARATOR} saja."
)
#: Longest text :meth:`OpenRouterTextGenerator.rewrite_many` accepts.
MAX_REWRITE_CHARS = 3000

_TIME_OF_DAY = (
    (4, 10, "pagi"),
    (10, 15, "siang"),
    (15, 18, "sore"),
)


class AiTextError(Exception):
    """The post text could not be generated; the message is shown to the user."""

    def __init__(self, message: str, *, status: Optional[int] = None) -> None:
        super().__init__(message)
        #: HTTP status from OpenRouter, when the failure was an HTTP error.
        self.status = status


def _time_of_day(moment: datetime) -> str:
    for start, end, name in _TIME_OF_DAY:
        if start <= moment.hour < end:
            return name
    return "malam"


def _clean(text: str, limit: int = MAX_POST_CHARS) -> str:
    """Strip quotes/labels models sometimes add and keep the post short."""

    cleaned = text.strip()
    # Some models prefix the answer ("Status:", "Postingan:") or wrap it in quotes.
    cleaned = re.sub(r"^(status|postingan|post)\s*:\s*", "", cleaned, flags=re.I)
    if len(cleaned) >= 2 and cleaned[0] in "\"'“”" and cleaned[-1] in "\"'“”":
        cleaned = cleaned[1:-1].strip()
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    if len(cleaned) > limit:
        cut = cleaned[:limit]
        # End on a sentence when possible instead of mid-word.
        stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        cleaned = cut[: stop + 1] if stop > limit // 2 else cut.rsplit(" ", 1)[0]
    return cleaned.strip()


def _split_alternatives(
    raw: str, limit: int = MAX_POST_CHARS, blank_lines: bool = True
) -> List[str]:
    """Split a multi-version answer on ``---`` lines (or blank lines)."""

    parts = re.split(r"^\s*-{3,}\s*$", raw, flags=re.M)
    if len(parts) < 2 and blank_lines:
        parts = re.split(r"\n\s*\n", raw)
    texts: List[str] = []
    for part in parts:
        # Models sometimes number the versions anyway ("1. ", "Versi 2:").
        part = re.sub(r"^\s*(versi\s*)?\d+[.):]\s*", "", part.strip(), flags=re.I)
        cleaned = _clean(part, limit)
        if cleaned and cleaned not in texts:
            texts.append(cleaned)
    return texts


class OpenRouterTextGenerator:
    """Write one casual post text with an OpenRouter chat model."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_MODEL,
        timeout: float = 45.0,
        opener: Optional[Callable[..., Any]] = None,
        clock: Callable[[], datetime] = datetime.now,
        fallback_model: Optional[str] = FALLBACK_MODEL,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("api_key must not be empty")
        self._api_key = api_key.strip()
        self.model = (model or DEFAULT_MODEL).strip()
        fallback = (fallback_model or "").strip()
        self.fallback_model = fallback if fallback and fallback != self.model else None
        #: Model that wrote the last text (the fallback when it was used).
        self.last_model: Optional[str] = None
        self._timeout = float(timeout)
        self._opener = opener or urllib.request.urlopen
        self._clock = clock
        #: Where the key came from ("OPENROUTER_API_KEY" or a file name).
        self.key_source = ""

    def __repr__(self) -> str:  # never show the key
        return f"OpenRouterTextGenerator(model={self.model!r})"

    def _request_text(self, topic: str) -> str:
        topic = " ".join(str(topic or "").split())[:MAX_TOPIC_CHARS]
        if topic:
            return f"Tulis status tentang: {topic}"
        return (
            "Tulis status santai tentang aktivitas sehari-hari di waktu "
            f"{_time_of_day(self._clock())}."
        )

    def generate(self, topic: str = "") -> str:
        """Return one post text about *topic* (or about the time of day)."""

        return self._complete(_SYSTEM_PROMPT, self._request_text(topic), _clean)

    def generate_many(self, topic: str = "", count: int = 3) -> List[str]:
        """Return up to *count* different post texts from one request.

        At least one text is returned; a model that writes fewer versions than
        asked gives fewer alternatives instead of an error.
        """

        amount = max(1, min(int(count), MAX_ALTERNATIVES))
        if amount == 1:
            return [self.generate(topic)]
        request = f"{self._request_text(topic)} Tulis {amount} versi."
        return self._complete(
            _SYSTEM_PROMPT_MANY, request, lambda raw: _split_alternatives(raw)[:amount]
        )

    def rewrite_many(self, text: str, count: int = 3) -> List[str]:
        """Return up to *count* reworded versions of *text* from one request.

        Links, names and numbers are asked to stay unchanged; callers should
        still check them (see :func:`post_variants.keeps_protected`).
        """

        original = (text or "").strip()
        if not original:
            raise ValueError("text must not be empty")
        if len(original) > MAX_REWRITE_CHARS:
            raise AiTextError(
                f"the text is longer than {MAX_REWRITE_CHARS} characters to reword"
            )
        amount = max(1, min(int(count), MAX_ALTERNATIVES))
        limit = max(MAX_POST_CHARS, len(original) * 2)
        request = f"Teks asli:\n{original}\n\nTulis {amount} versi."
        return self._complete(
            _SYSTEM_PROMPT_REWRITE,
            request,
            # Rewrites may keep blank lines, so only "---" separates versions.
            lambda raw: [
                version
                for version in _split_alternatives(raw, limit, blank_lines=False)
                if version != original
            ][:amount],
        )

    def _complete(self, system: str, request_text: str, parse: Callable[[str], Any]) -> Any:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": request_text},
            ],
            "temperature": 0.9,
            # Free reasoning models spend tokens thinking before they answer;
            # 300 tokens left some of them with an empty answer.
            "max_tokens": MAX_TOKENS,
            # Keep the thinking short and out of the response.
            "reasoning": {"effort": "low", "exclude": True},
        }
        models = [self.model] + ([self.fallback_model] if self.fallback_model else [])
        for index, model in enumerate(models):
            payload["model"] = model
            try:
                text = self._ask(payload, parse)
            except AiTextError as exc:
                has_next = index + 1 < len(models)
                if has_next and exc.status in _FALLBACK_STATUSES:
                    continue  # rate-limited or retired: try the fallback model
                raise
            if text:
                self.last_model = model
                return text
        raise AiTextError(
            "the model returned no text; try again or set another model "
            f"with {MODEL_ENV}"
        )

    def _ask(self, payload: Dict[str, Any], parse: Callable[[str], Any] = _clean) -> Any:
        """Ask one model; retry once when the answer comes back empty."""

        # A free reasoning model can still run out of room; a second request
        # usually succeeds (or lands on another model behind openrouter/free).
        for _attempt in range(ATTEMPTS):
            data = self._post(payload)
            try:
                message = data["choices"][0]["message"]
            except (KeyError, IndexError, TypeError):
                raise AiTextError(
                    f"OpenRouter returned an unexpected answer: {str(data)[:200]}"
                ) from None
            text = parse(str(message.get("content") or ""))
            if text:
                return text
        return ""

    def _post(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        request = urllib.request.Request(
            OPENROUTER_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                # Optional attribution header; deliberately generic.
                "X-Title": "PhoneFarm Dashboard",
            },
            method="POST",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raise AiTextError(self._http_error_message(exc), status=exc.code) from None
        except urllib.error.URLError as exc:
            raise AiTextError(f"could not reach OpenRouter: {exc.reason}") from None
        except TimeoutError:
            raise AiTextError(
                f"OpenRouter did not answer within {self._timeout:.0f}s"
            ) from None
        try:
            return json.loads(body)
        except ValueError:
            raise AiTextError("OpenRouter returned a non-JSON answer") from None

    @staticmethod
    def _http_error_message(exc: urllib.error.HTTPError) -> str:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
            detail = str((body.get("error") or {}).get("message") or "")
        except Exception:
            pass
        finally:
            exc.close()
        known = {
            401: f"the OpenRouter API key was rejected; check {API_KEY_ENV}",
            402: "the OpenRouter account has no credit for this model",
            404: f"the model was not found; check {MODEL_ENV}",
            429: "the free model is rate-limited right now; try again in a minute",
        }
        message = known.get(exc.code, f"OpenRouter error {exc.code}")
        return f"{message} ({detail})" if detail else message


def read_key_file(path: Path) -> str:
    """First non-empty, non-comment line of *path*; ``""`` when unreadable."""

    try:
        content = Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in content.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return ""


def from_env(
    model: Optional[str] = None,
    key_file: Optional[Path] = None,
) -> Optional[OpenRouterTextGenerator]:
    """Build a generator from the API key; ``None`` when no key is configured.

    The key comes from ``OPENROUTER_API_KEY``, or else from *key_file*
    (default: ``openrouter.key`` next to this module). The chosen source is
    recorded in ``generator.key_source`` (never the key itself).
    """

    key = os.environ.get(API_KEY_ENV, "").strip()
    source = API_KEY_ENV
    if not key:
        path = Path(key_file) if key_file is not None else DEFAULT_KEY_FILE
        key = read_key_file(path)
        source = path.name
    if not key:
        return None
    chosen = (model or os.environ.get(MODEL_ENV, "") or DEFAULT_MODEL).strip()
    generator = OpenRouterTextGenerator(key, model=chosen)
    generator.key_source = source
    return generator
