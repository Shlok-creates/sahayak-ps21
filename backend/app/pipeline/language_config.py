"""Deterministic Devanagari marker words for Hindi (hi) vs Marathi (mr) fallback."""

HI_MARKER_WORDS: frozenset[str] = frozenset(
    {
        "है",
        "हैं",
        "नहीं",
        "क्या",
        "कैसे",
        "कौन",
        "में",
        "के",
        "लिए",
        "और",
        "या",
        "को",
        "का",
        "की",
        "समझाइए",
        "बताइए",
        "लिखिए",
        "हिंदी",
    }
)

MR_MARKER_WORDS: frozenset[str] = frozenset(
    {
        "आहे",
        "आहेत",
        "नाही",
        "काय",
        "कसे",
        "कोणत्या",
        "कोणते",
        "मध्ये",
        "साठी",
        "आणि",
        "किंवा",
        "येथे",
        "त्या",
        "मराठी",
        "स्पष्ट",
        "करा",
        "लिहा",
        "सांगा",
    }
)
