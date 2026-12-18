"""Multilingual language detection and lazy-loaded 384-d sentence embeddings."""

import re
import threading

from langdetect import DetectorFactory, LangDetectException, detect

from app.pipeline.language_config import HI_MARKER_WORDS, MR_MARKER_WORDS

DetectorFactory.seed = 0

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_WORD_SPLIT_RE = re.compile(r"[^\u0900-\u097Fa-zA-Z0-9]+")
_ASCII_WORD_RE = re.compile(r"[a-zA-Z]+")
_ENGLISH_ASCII_MARKERS: frozenset[str] = frozenset(
    {
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "to",
        "of",
        "and",
        "in",
        "that",
        "have",
        "it",
        "for",
        "not",
        "on",
        "with",
        "as",
        "you",
        "do",
        "at",
        "this",
        "by",
        "from",
        "or",
        "an",
        "what",
        "which",
        "who",
        "how",
        "why",
        "when",
        "where",
        "explain",
        "define",
        "derive",
        "calculate",
        "state",
        "describe",
        "compare",
        "solve",
        "list",
        "write",
        "find",
        "unit",
        "units",
        "marks",
        "mark",
        "table",
        "summary",
        "give",
        "show",
        "provide",
        "tell",
        "about",
        "physics",
        "optics",
        "mechanics",
        "chapter",
        "topic",
        "syllabus",
        "question",
        "questions",
        "exam",
        "paper",
        "total",
        "by",
        "wise",
        "please",
        "difference",
        "between",
    }
)

_EMBEDDING_MODEL_NAME = "paraphrase-multilingual-MiniLM-L12-v2"
_model_lock = threading.Lock()
_embedding_model = None


def _has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI_RE.search(text))


def _devanagari_marker_language(text: str) -> str:
    """Deterministically distinguish Hindi (hi) vs Marathi (mr) via marker words."""
    tokens = {tok for tok in _WORD_SPLIT_RE.split(text) if tok}
    mr_hits = len(tokens & MR_MARKER_WORDS)
    hi_hits = len(tokens & HI_MARKER_WORDS)
    if mr_hits > hi_hits:
        return "mr"
    return "hi"


def detect_language(text: str) -> str:
    """Detect ISO language code with deterministic Devanagari fallback."""
    cleaned = text.strip()
    if not cleaned:
        return "en"

    has_dev = _has_devanagari(cleaned)
    try:
        detected = detect(cleaned)
        if has_dev:
            if detected in {"hi", "mr"}:
                # Use marker tie-breaker if Marathi markers clearly dominate
                marker_lang = _devanagari_marker_language(cleaned)
                tokens = {tok for tok in _WORD_SPLIT_RE.split(cleaned) if tok}
                if marker_lang == "mr" and len(tokens & MR_MARKER_WORDS) > len(tokens & HI_MARKER_WORDS):
                    return "mr"
                return detected
            return _devanagari_marker_language(cleaned)
        if detected != "en" and cleaned.isascii():
            ascii_words = {w.lower() for w in _ASCII_WORD_RE.findall(cleaned)}
            if ascii_words & _ENGLISH_ASCII_MARKERS:
                return "en"
        return detected or "en"
    except LangDetectException:
        if has_dev:
            return _devanagari_marker_language(cleaned)
        return "en"
    except Exception:
        if has_dev:
            return _devanagari_marker_language(cleaned)
        return "en"


def _get_embedding_model():
    """Lazily initialize the CPU SentenceTransformer model on first call."""
    global _embedding_model
    if _embedding_model is None:
        with _model_lock:
            if _embedding_model is None:
                from sentence_transformers import SentenceTransformer

                _embedding_model = SentenceTransformer(_EMBEDDING_MODEL_NAME, device="cpu")
    return _embedding_model


def warmup_embedding_model() -> float:
    """Preload the CPU SentenceTransformer model into memory at startup and return load ms."""
    import time

    t0 = time.perf_counter()
    model = _get_embedding_model()
    model.encode(["warmup"], normalize_embeddings=True, convert_to_numpy=True)
    return (time.perf_counter() - t0) * 1000.0


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a list of strings into 384-dimensional unit vectors on CPU."""
    if not texts:
        return []
    model = _get_embedding_model()
    vectors = model.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
    return [vec.tolist() for vec in vectors]
