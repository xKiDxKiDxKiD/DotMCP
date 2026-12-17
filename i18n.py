"""Language selection for DotMCP's generated text."""

import os


def lang() -> str:
    return "en" if os.getenv("DOTMCP_LANG", "").strip().lower() == "en" else "ko"


def tr(ko: str, en: str, **values: object) -> str:
    message = en if lang() == "en" else ko
    return message.format(**values) if values else message
