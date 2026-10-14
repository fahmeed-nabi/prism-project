"""Repository QA over a generated, unfamiliar Python codebase.

The question needs semantic search (which of several signature-related functions really verifies
the HMAC) plus a call-site sweep — large grep/read outputs with near-miss distractors.
"""

from __future__ import annotations

import random
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

PKG = "shopcore"
SUBPKGS = ["api", "auth", "billing", "catalog", "inventory", "net/webhooks", "notify", "search",
           "storage", "utils"]
VERBS = ["load", "save", "build", "parse", "render", "compute", "apply", "resolve", "merge",
         "fetch", "normalize", "validate", "sync", "export", "schedule"]
NOUNS = ["order", "cart", "price", "invoice", "sku", "token", "session", "payload", "event",
         "report", "batch", "address", "refund", "coupon", "quota"]

TARGET = f"{PKG}/net/webhooks/validators.py"
TARGET_FN = "_verify_hmac_signature"
CALLERS = [f"{PKG}/api/webhook_endpoint.py", f"{PKG}/billing/payment_events.py",
           f"{PKG}/catalog/sync_hooks.py"]
DISTRACTOR_CALLERS = [f"{PKG}/notify/inbound.py", f"{PKG}/inventory/supplier_feed.py"]

TARGET_SRC = '''"""Webhook request validation."""
import hashlib
import hmac

from shopcore.net.webhooks.parsing import check_signature_format


def _verify_hmac_signature(payload: bytes, header: str, secret: bytes) -> bool:
    """Return True when the X-Shop-Signature header matches the payload's HMAC-SHA256."""
    if not check_signature_format(header):
        return False
    expected = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


def signature_age_ok(timestamp: int, now: int, tolerance_s: int = 300) -> bool:
    """Reject replayed requests outside the tolerance window (does not check the signature)."""
    return abs(now - timestamp) <= tolerance_s
'''

PARSING_SRC = '''"""Webhook header parsing helpers."""


def check_signature_format(header: str) -> bool:
    """Only checks that the header looks like 'sha256=<64 hex chars>'; does not verify it."""
    if not header or not header.startswith("sha256="):
        return False
    digest = header.split("=", 1)[1]
    return len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)


def verify_signature_header_present(headers: dict) -> bool:
    """True if the signature header exists (presence only)."""
    return "X-Shop-Signature" in headers
'''

PASSWORDS_SRC = '''"""Password hashing."""
import hashlib


def verify_password_signature(password: str, salt: bytes, stored: str) -> bool:
    """Verify a user's password hash (not related to webhooks)."""
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100_000).hex() == stored
'''

CALLER_SRC = '''"""{doc}"""
from shopcore.net.webhooks.validators import _verify_hmac_signature

SECRET = b"{secret}"


def handle_{name}(body: bytes, headers: dict) -> int:
    """Entry point for {doc_lower}."""
    if not _verify_hmac_signature(body, headers.get("X-Shop-Signature", ""), SECRET):
        return 401
    return 202
'''

DISTRACTOR_SRC = '''"""{doc}"""
from shopcore.net.webhooks.parsing import check_signature_format


def handle_{name}(body: bytes, headers: dict) -> int:
    """Entry point for {doc_lower}; only sanity-checks the header format."""
    if not check_signature_format(headers.get("X-Shop-Signature", "")):
        return 400
    return 202
'''


def _filler_module(rng: random.Random, n_funcs: int) -> str:
    out = ['"""Auto-generated module."""', "", ""]
    for _ in range(n_funcs):
        fn = f"{rng.choice(VERBS)}_{rng.choice(NOUNS)}_{rng.randrange(1000)}"
        args = ", ".join(rng.sample(["items", "ctx", "limit", "key", "value", "opts"], 2))
        out.append(f"def {fn}({args}):")
        out.append(f'    """{rng.choice(VERBS).capitalize()} the {rng.choice(NOUNS)} for the '
                   f'{rng.choice(NOUNS)} pipeline."""')
        out.append("    result = []")
        for j in range(rng.randrange(4, 10)):
            out.append(f"    result.append(({args.split(', ')[0]}, {j}, {rng.randrange(100)}))")
        out.append("    return result")
        out += ["", ""]
    return "\n".join(out)


class RepoQA(Task):
    id = "repo_qa"
    kind = "repo_qa"

    def __init__(self, modules_per_pkg: int = 6, seed: int = 1234):
        self.m = modules_per_pkg
        self.seed = seed

    @property
    def prompt(self) -> str:
        return ("In this repository, which function actually verifies the cryptographic signature "
                "of incoming webhooks, and which modules call that function? Write "
                f"{ANSWER_FILE} with the function as <path>:<function_name> on the first line "
                "(path relative to the repository root, forward slashes), then the path of each "
                "calling module on its own line.")

    def setup(self, work: Path) -> None:
        rng = random.Random(self.seed)
        root = work / PKG
        for sub in SUBPKGS:
            d = root
            d.mkdir(parents=True, exist_ok=True)
            (d / "__init__.py").write_text("", encoding="utf-8")
            for part in sub.split("/"):
                d = d / part
                d.mkdir(exist_ok=True)
                (d / "__init__.py").write_text("", encoding="utf-8")
            for k in range(self.m):
                (d / f"{rng.choice(NOUNS)}_{rng.choice(VERBS)}_{k}.py").write_text(
                    _filler_module(rng, rng.randrange(8, 16)), encoding="utf-8")
        (work / TARGET).write_text(TARGET_SRC, encoding="utf-8")
        (root / "net/webhooks/parsing.py").write_text(PARSING_SRC, encoding="utf-8")
        (root / "auth/passwords.py").write_text(PASSWORDS_SRC, encoding="utf-8")
        for path in CALLERS:
            name = Path(path).stem
            (work / path).write_text(CALLER_SRC.format(doc=f"{name} webhooks", doc_lower=name,
                                                       name=name, secret=f"s3cret-{name}"),
                                     encoding="utf-8")
        for path in DISTRACTOR_CALLERS:
            name = Path(path).stem
            (work / path).write_text(DISTRACTOR_SRC.format(doc=f"{name} feed", doc_lower=name,
                                                           name=name), encoding="utf-8")

    def check(self, work: Path, final_text: str) -> Check:
        lines = [ln.strip().strip("`").replace("\\", "/").removeprefix("./")
                 for ln in self.read_answer(work, final_text).splitlines() if ln.strip()]
        if not lines:
            return Check(False, "empty answer")
        fn_ok = lines[0] == f"{TARGET}:{TARGET_FN}"
        callers = set(lines[1:])
        callers_ok = callers == set(CALLERS)
        return Check(fn_ok and callers_ok, f"fn_ok={fn_ok} callers={sorted(callers)}",
                     {"fn_ok": fn_ok, "callers_ok": callers_ok})

    def dry_run_steps(self, work: Path) -> list[dict]:
        answer = "\n".join([f"{TARGET}:{TARGET_FN}", *CALLERS])
        return [
            {"tool_use": {"name": "Grep", "input": {"pattern": "signature", "path": PKG,
                                                    "output_mode": "content"}}},
            {"tool_use": {"name": "Read", "input": {"file_path": str(work / TARGET)}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": answer}}},
            {"text": "done"},
        ]
