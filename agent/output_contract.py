"""Boundary between SDK control values and actual model-visible prose."""
import re

HANDOFF_MARKER = "__CAVAI_INTERNAL_FINALIZATION_HANDOFF__"
_LEGACY_OBJECT_REPR = re.compile(r"<object object at 0x[0-9a-fA-F]+>")


def model_text(value):
    """Never stringify SDK control objects, or accept legacy leaked markers."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text == HANDOFF_MARKER or _LEGACY_OBJECT_REPR.fullmatch(text):
        return ""
    return text
