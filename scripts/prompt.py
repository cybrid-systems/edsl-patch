"""The one unified system prompt for synth generation, SFT export and eval baselines (#97)."""

from __future__ import annotations

import hashlib

from edsl_patch import SYSTEM_CONTRACT

EXAMPLE = (
    'Example answer: [{"kind":"query","op":"find","name":"f"},{"kind":"query","op":"def-use","name":"g"},'
    '{"kind":"synthesis","op":"rebind","name":"f","body":"(lambda (x) (g x))","summary":"why"}]'
    "\nEvery find / def-use must name a define that exists in this file; builtins and stdlib functions "
    "are not queryable (an empty query fails the whole patch)."
)

SYSTEM_PROMPT = SYSTEM_CONTRACT.strip() + "\n" + EXAMPLE


def system_prompt_sha256() -> str:
    return hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()
