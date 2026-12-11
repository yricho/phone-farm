"""Offline variations of one post text, so a rack does not post 20 copies.

The dashboard's **Variasi teks per HP** mode sends the operator's own text to
every phone, but each phone gets a differently worded version. The AI writes
the versions when it can; :class:`PostVariator` is the offline fallback.

A variation keeps the meaning and changes only the wrapping: an optional
opening line, an optional closing line, an emoji, everyday synonyms
("tidak" / "nggak", "terima kasih" / "makasih") and the final punctuation.
Links, @mentions, #hashtags and numbers (prices, phone numbers) are never
changed; :func:`protected_tokens` lists them so AI rewrites can be checked too.

Example::

    >>> v = PostVariator(rng=random.Random(1))
    >>> len(set(v.vary_many("Promo kopi susu hari ini cuma Rp15.000!", 5)))
    5
"""

from __future__ import annotations

import random
import re
import threading
from typing import Iterable, List, Optional, Sequence, Set, Tuple

__all__ = ["PostVariator", "protected_tokens", "keeps_protected"]

#: Pieces that must survive any rewrite unchanged.
_PROTECTED = re.compile(
    r"https?://\S+|www\.\S+"  # links
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|id|net|org|me|ly|io|co|gl|link|shop|store)\b/?\S*"  # wa.me/…, bit.ly/…
    r"|[@#][\w.]+"  # mentions and hashtags
    r"|\d[\d.,:/-]*\d{2,}|\d{3,}",  # prices, phone numbers, dates (3+ digits)
    re.I,
)

#: Interchangeable everyday words (same position in the sentence).
_SYNONYMS: Tuple[Tuple[str, ...], ...] = (
    ("terima kasih", "makasih", "terima kasih banyak"),
    ("tidak", "nggak", "enggak"),
    ("sudah", "udah"),
    ("saja", "aja"),
    ("yuk", "ayo"),
    ("teman-teman", "kawan-kawan"),
    ("sekarang", "saat ini"),
    ("untuk", "buat"),
    ("bagus", "keren", "mantap"),
    ("murah", "terjangkau"),
    ("informasi", "info"),
    ("jangan lupa", "jangan sampai lupa"),
    ("silakan", "monggo"),
    ("cepat", "segera"),
    ("banyak", "beragam"),
    ("senang", "bahagia"),
    ("semoga", "mudah-mudahan"),
)

_OPENERS = (
    "Halo semua!",
    "Hai teman-teman!",
    "Halo kawan!",
    "Info nih.",
    "Sekadar berbagi.",
    "Kabar baik!",
    "Spesial hari ini!",
    "Buat yang belum tahu,",
    "Mau berbagi sedikit.",
    "Ada kabar nih!",
)

_CLOSERS = (
    "Semoga bermanfaat.",
    "Terima kasih 🙏",
    "Selamat beraktivitas!",
    "Salam hangat.",
    "Semoga harimu menyenangkan!",
    "Sampai jumpa lagi.",
    "Tetap semangat!",
    "Have a nice day!",
    "Sehat selalu ya.",
    "Makasih sudah mampir.",
)

_EMOJIS = (
    "😊", "🙏", "✨", "👍", "🔥", "💯", "🙌", "❤️", "😍", "🎉",
    "👌", "💪", "🌟", "☺️", "🤗", "😉", "💙", "🌸", "☀️", "📢",
)

#: Most attempts to find a variation not used yet.
_ATTEMPTS = 60


def protected_tokens(text: str) -> List[str]:
    """Links, @mentions, #hashtags and long numbers in *text*, in order."""

    return [match.group(0).rstrip(".,!?)") for match in _PROTECTED.finditer(text or "")]


def keeps_protected(original: str, rewrite: str) -> bool:
    """Whether *rewrite* still contains every protected token of *original*."""

    return all(token in (rewrite or "") for token in protected_tokens(original))


def _split_protected(text: str) -> List[Tuple[str, bool]]:
    """``[(piece, is_protected), ...]`` covering all of *text*."""

    pieces: List[Tuple[str, bool]] = []
    last = 0
    for match in _PROTECTED.finditer(text):
        if match.start() > last:
            pieces.append((text[last : match.start()], False))
        pieces.append((match.group(0), True))
        last = match.end()
    if last < len(text):
        pieces.append((text[last:], False))
    return pieces


def _match_case(word: str, like: str) -> str:
    if like.isupper() and len(like) > 1:
        return word.upper()
    if like[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


def _has_emoji(text: str) -> bool:
    return any(ord(char) > 0x2500 for char in text)


class PostVariator:
    """Write differently worded versions of one post text, offline.

    Args:
        rng: Optional :class:`random.Random` (tests pass a seeded one).
    """

    def __init__(self, rng: Optional[random.Random] = None) -> None:
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        patterns = []
        for group in _SYNONYMS:
            for word in sorted(group, key=len, reverse=True):
                patterns.append(re.escape(word))
        self._words = re.compile(r"(?<![\w-])(" + "|".join(patterns) + r")(?![\w-])", re.I)
        self._groups = {word: group for group in _SYNONYMS for word in group}

    def vary(self, text: str, avoid: Iterable[str] = ()) -> str:
        """One version of *text* that differs from it and from *avoid*.

        Returns *text* unchanged only when it is empty.
        """

        base = (text or "").strip()
        if not base:
            return base
        used: Set[str] = set(avoid) | {base}
        with self._lock:
            candidate = base
            for _ in range(_ATTEMPTS):
                candidate = self._compose(base)
                if candidate not in used:
                    return candidate
            # Very short texts and many phones: stack more pieces until unique.
            for _ in range(_ATTEMPTS):
                candidate = f"{self._compose(candidate)} {self._rng.choice(_EMOJIS)}"
                if candidate not in used:
                    return candidate
            return candidate

    def vary_many(self, text: str, count: int, avoid: Sequence[str] = ()) -> List[str]:
        """*count* versions of *text*, all different from each other."""

        seen = list(avoid)
        versions: List[str] = []
        for _ in range(max(0, int(count))):
            version = self.vary(text, seen)
            seen.append(version)
            versions.append(version)
        return versions

    # ------------------------------------------------------------------
    def _compose(self, base: str) -> str:
        rng = self._rng
        body = self._swap_words(base) if rng.random() < 0.7 else base
        body = self._retouch_ending(body)
        if not _has_emoji(body[-3:]) and rng.random() < 0.6:
            body = f"{body} {rng.choice(_EMOJIS)}"

        parts = [body]
        lead = rng.random()
        if lead < 0.45:
            parts.insert(0, rng.choice(_OPENERS))
        if rng.random() < 0.5 or (lead >= 0.45 and body == base):
            parts.append(rng.choice(_CLOSERS))
        # Multi-line posts keep their own layout; short ones may get line breaks.
        joiner = "\n\n" if "\n" in base or rng.random() < 0.35 else " "
        return joiner.join(parts)

    def _swap_words(self, text: str) -> str:
        rng = self._rng

        def replace(match: "re.Match[str]") -> str:
            word = match.group(0)
            group = self._groups.get(word.lower())
            if not group or rng.random() < 0.4:
                return word
            choice = rng.choice([w for w in group if w != word.lower()] or [word])
            return _match_case(choice, word)

        return "".join(
            piece if protected else self._words.sub(replace, piece)
            for piece, protected in _split_protected(text)
        )

    def _retouch_ending(self, text: str) -> str:
        rng = self._rng
        stripped = text.rstrip()
        if not stripped or _has_emoji(stripped[-2:]):
            return stripped
        # Never touch the end of a link or a number.
        last = _split_protected(stripped)[-1]
        if last[1]:
            return stripped
        roll = rng.random()
        if stripped.endswith("."):
            if roll < 0.3:
                return stripped[:-1] + "!"
            if roll < 0.45:
                return stripped[:-1]
        elif stripped.endswith("!"):
            if roll < 0.25:
                return stripped + "!"
            if roll < 0.4:
                return stripped[:-1] + "."
        elif stripped[-1].isalnum() and roll < 0.5:
            return stripped + rng.choice((".", "!"))
        return stripped
