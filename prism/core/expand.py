"""prism_expand: the single recovery path shared by M1b, M2, M3 and M4.

Every expansion is logged as an ``expand`` event with the tokens it returned, so recovery debt is
counted identically for every module.
"""

from __future__ import annotations

import re

from prism.core.session import Session
from prism.core.text import BM25, chunk_lines, estimate_tokens

EXPAND_TOOL_DESCRIPTION = (
    "Retrieve content that Prism shortened or hid. Pass the ref shown in a placeholder "
    "(e.g. ref_ab12cd34ef). Optionally pass `lines` as 'START-END' (1-based) to get a line range, "
    "or `query` to get only the most relevant sections. With neither, returns the full original."
)

EXPAND_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ref": {"type": "string", "description": "Reference id, e.g. ref_ab12cd34ef"},
        "lines": {"type": "string", "description": "Optional line range START-END"},
        "query": {"type": "string", "description": "Optional search terms"},
    },
    "required": ["ref"],
}

MAX_QUERY_CHUNKS = 4


def expand(session: Session, ref: str, lines: str | None = None, query: str | None = None) -> str:
    art = session.store.get_artifact(ref.strip())
    if art is None:
        session.log("expand_miss", "", ref=ref)
        return f"[prism] unknown ref {ref!r}"
    content: str = art["content"]
    mode = "full"
    if lines:
        m = re.match(r"\s*(\d+)\s*[-:]\s*(\d+)\s*$", lines)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            body = content.splitlines()[max(a - 1, 0) : b]
            content = "\n".join(f"{a + i}: {line}" for i, line in enumerate(body))
            mode = "lines"
    elif query:
        chunks = chunk_lines(content)
        idx = BM25([c[2] for c in chunks]).top(query, MAX_QUERY_CHUNKS)
        if idx:
            content = "\n...\n".join(f"[lines {chunks[i][0]}-{chunks[i][1]}]\n{chunks[i][2]}"
                                     for i in sorted(idx))
            mode = "query"
        else:
            content = "[prism] no section matched the query; call again without `query` for all."
            mode = "query_empty"
    session.log("expand", art["module"], ref=ref, mode=mode, tokens=estimate_tokens(content),
                source=art["source"])
    return content
