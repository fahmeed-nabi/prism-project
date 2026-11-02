"""SWE-bench Verified as a PrismBench task source (plan §7.1): real repositories, real issues.

An instance is one GitHub issue with the maintainers' fix and the tests that came with it. The
agent gets the repository at the commit before the fix and the issue text, nothing else; the
checker then applies the hidden test patch and runs the tests the way the SWE-bench harness does
(``pytest -rA`` on the files the test patch touches, statuses read from the short summary):
success = every FAIL_TO_PASS test passes and every PASS_TO_PASS test still passes.

Instances live as JSON files in ``swe_instances/`` next to this module and become tasks named
``swe_<instance_id>``. ``prism bench swe fetch`` downloads them from the Hugging Face dataset,
``prism bench swe validate`` proves each one on this machine (its FAIL_TO_PASS tests fail at the
base commit and pass with the maintainers' patch) and records the test lists that hold here, so
a Windows-only failure in PASS_TO_PASS never masquerades as the agent's mistake.

The SWE-bench harness runs each instance in a Docker image; here the per-instance environment
is a ``uv`` virtualenv (the harness's Python version and package pins, kept in ``SPECS``) under
``%LOCALAPPDATA%\\prism\\swe``, built once and shared by every run of the instance. Each run
gets a fresh checkout (``git archive`` of the base commit, committed as a single-commit
repository so the fix cannot be read from history) installed into that environment as
editable, so ``python`` and ``pytest`` on the agent's PATH run its working copy.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prism.bench.tasks.base import Check, Task, long_path

DATASET = "princeton-nlp/SWE-bench_Verified"
ROWS_URL = ("https://datasets-server.huggingface.co/rows?dataset=princeton-nlp%2FSWE-bench_Verified"
            "&config=default&split=test&offset={offset}&length=100")
N_ROWS = 500
INSTANCES = Path(__file__).parent / "swe_instances"
TASK_PREFIX = "swe_"
PYTEST = ("pytest", "-rA", "-p", "no:cacheprovider")  # SWE-bench: ``pytest -rA``
STATUSES = ("PASSED", "FAILED", "ERROR", "SKIPPED", "XFAIL", "XPASS")
PASS = {"PASSED", "XFAIL"}  # the harness's ``test_passed``
GIT_ID = ("-c", "user.name=prism", "-c", "user.email=prism@localhost")


def cache_dir() -> Path:
    env = os.environ.get("PRISM_SWE_CACHE")
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA") or Path.home(), "prism", "swe")


# --- environments (SWE-bench harness constants, python.py) -----------------------------------

@dataclass(frozen=True)
class Spec:
    python: str
    install: tuple[str, ...] = ("-e", ".")  # pip target inside the checkout
    reqs: str = ""  # requirements file in the repository, when the harness installs one
    pins: tuple[str, ...] = ()  # the harness's pip_packages, installed first
    constraints: tuple[str, ...] = ()  # upper bounds that keep old releases importable today
    extra: tuple[str, ...] = ("pytest",)  # test runner when the project does not pull it in


_PYTEST_PINS = {
    "4.4": ("atomicwrites==1.4.1", "attrs==23.1.0", "more-itertools==10.1.0", "pluggy==0.13.1",
            "py==1.11.0", "setuptools==68.0.0", "six==1.16.0"),
    "4.5": ("atomicwrites==1.4.1", "attrs==23.1.0", "more-itertools==10.1.0", "pluggy==0.11.0",
            "py==1.11.0", "setuptools==68.0.0", "six==1.16.0", "wcwidth==0.2.6"),
    "4.6": ("atomicwrites==1.4.1", "attrs==23.1.0", "more-itertools==10.1.0", "packaging==23.1",
            "pluggy==0.13.1", "py==1.11.0", "six==1.16.0", "wcwidth==0.2.6"),
    "5.0": ("atomicwrites==1.4.1", "attrs==23.1.0", "more-itertools==10.1.0", "packaging==23.1",
            "pluggy==0.13.1", "py==1.11.0", "wcwidth==0.2.6"),
    "5.3": ("attrs==23.1.0", "more-itertools==10.1.0", "packaging==23.1", "pluggy==0.13.1",
            "py==1.11.0", "wcwidth==0.2.6"),
    "5.4": ("py==1.11.0", "packaging==23.1", "attrs==23.1.0", "more-itertools==10.1.0",
            "pluggy==0.13.1"),
    "6.0": ("attrs==23.1.0", "iniconfig==2.0.0", "more-itertools==10.1.0", "packaging==23.1",
            "pluggy==0.13.1", "py==1.11.0", "toml==0.10.2"),
    "6.2": ("attrs==23.1.0", "iniconfig==2.0.0", "packaging==23.1", "pluggy==0.13.1", "py==1.11.0",
            "toml==0.10.2"),
    "7.0": ("attrs==23.1.0", "iniconfig==2.0.0", "packaging==23.1", "pluggy==0.13.1", "py==1.11.0"),
    "7.1": ("attrs==23.1.0", "iniconfig==2.0.0", "packaging==23.1", "pluggy==0.13.1", "py==1.11.0",
            "tomli==2.0.1"),
    "7.4": ("iniconfig==2.0.0", "packaging==23.1", "pluggy==1.3.0", "exceptiongroup==1.1.3",
            "tomli==2.0.1"),
}
_PYTEST_PINS.update({"5.1": _PYTEST_PINS["5.0"], "5.2": _PYTEST_PINS["5.0"],
                     "6.3": _PYTEST_PINS["6.2"], "7.2": _PYTEST_PINS["7.1"]})
_PYTEST_PINS.update({k: _PYTEST_PINS["7.4"] for k in ("8.0", "8.1", "8.2", "8.3", "8.4")})

# Sphinx 3.x/4.x: the harness pins these in setup.py (sed); here they are resolver constraints.
# setuptools 81 dropped pkg_resources, which Sphinx imported until 5.0.
_SPHINX_OLD = ("Jinja2<3.1", "MarkupSafe<=2.0.1", "alabaster<0.7.12", "sphinxcontrib-applehelp<=1.0.7",
               "sphinxcontrib-devhelp<=1.0.5", "sphinxcontrib-qthelp<=1.0.6",
               "sphinxcontrib-htmlhelp<=2.0.4", "sphinxcontrib-serializinghtml<=1.1.9", "setuptools<81")
_FLASK_PINS = ("setuptools==70.0.0", "click==8.1.3", "itsdangerous==2.1.2", "Jinja2==3.1.2",
               "MarkupSafe==2.1.1", "Werkzeug==2.3.7")
_SEABORN_PINS = ("contourpy==1.1.0", "cycler==0.11.0", "fonttools==4.42.1", "importlib-resources==6.0.1",
                 "kiwisolver==1.4.5", "matplotlib==3.7.2", "numpy==1.25.2", "packaging==23.1",
                 "pandas==2.0.0", "pillow==10.0.0", "pyparsing==3.0.9", "python-dateutil==2.8.2",
                 "pytz==2023.3.post1", "scipy==1.11.2", "six==1.16.0", "tzdata==2023.1", "zipp==3.16.2")


def spec_for(repo: str, version: str) -> Spec:
    if repo == "pytest-dev/pytest":
        return Spec("3.9", pins=_PYTEST_PINS.get(version, ()), extra=())
    if repo == "pylint-dev/pylint":
        pins = ("astroid==3.0.0a6", "setuptools") if version.startswith("3.") else ()
        return Spec("3.9", reqs="requirements_test.txt", pins=pins)
    if repo == "sphinx-doc/sphinx":
        old = float(version) < 5.0
        # docutils 0.22 dropped ``docutils.utils.roman`` (the LaTeX builder, loaded by every app)
        docutils = "docutils<0.18" if old else "docutils<0.20" if float(version) < 6 else "docutils<0.22"
        return Spec("3.9", install=("-e", ".[test]"), constraints=(*_SPHINX_OLD, docutils) if old else (docutils,),
                    pins=("Jinja2==3.0.3", "setuptools<81") if old else ())
    if repo == "psf/requests":
        return Spec("3.9")
    if repo == "pallets/flask":
        return Spec("3.9" if version in ("2.0",) else "3.10" if version == "2.1" else "3.11",
                    reqs="requirements/dev.txt", pins=_FLASK_PINS)
    if repo == "mwaskom/seaborn":
        return Spec("3.9", install=("-e", ".[dev]"), pins=_SEABORN_PINS)
    raise ValueError(f"no environment spec for {repo}; SWE-bench repos supported here: "
                     "pytest, pylint, sphinx, requests, flask, seaborn")


# --- instances ------------------------------------------------------------------------------

@dataclass
class Instance:
    instance_id: str
    repo: str
    base_commit: str
    environment_setup_commit: str
    version: str
    problem_statement: str
    patch: str
    test_patch: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    created_at: str = ""
    difficulty: str = ""
    local: dict[str, Any] = field(default_factory=dict)  # from ``validate`` on this machine

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Instance:
        def lst(v):
            return list(json.loads(v)) if isinstance(v, str) else list(v)

        return cls(row["instance_id"], row["repo"], row["base_commit"], row["environment_setup_commit"],
                   str(row["version"]), row["problem_statement"], row["patch"], row["test_patch"],
                   lst(row["FAIL_TO_PASS"]), lst(row["PASS_TO_PASS"]), row.get("created_at", ""),
                   row.get("difficulty", ""), dict(row.get("local") or {}))

    def to_json(self) -> dict[str, Any]:
        return {"instance_id": self.instance_id, "repo": self.repo, "base_commit": self.base_commit,
                "environment_setup_commit": self.environment_setup_commit, "version": self.version,
                "created_at": self.created_at, "difficulty": self.difficulty,
                "problem_statement": self.problem_statement, "patch": self.patch,
                "test_patch": self.test_patch, "FAIL_TO_PASS": self.fail_to_pass,
                "PASS_TO_PASS": self.pass_to_pass, "local": self.local}

    @property
    def task_id(self) -> str:
        return TASK_PREFIX + self.instance_id

    @property
    def spec(self) -> Spec:
        return spec_for(self.repo, self.version)

    @property
    def env_key(self) -> str:
        return f"{self.repo.replace('/', '__')}-{self.environment_setup_commit[:10]}"

    @property
    def f2p(self) -> list[str]:
        """FAIL_TO_PASS as validated on this machine, else as shipped."""
        return list(self.local.get("fail_to_pass") or self.fail_to_pass)

    @property
    def p2p(self) -> list[str]:
        return list(self.local.get("pass_to_pass") or self.pass_to_pass)

    def save(self, directory: Path = INSTANCES) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        p = directory / f"{self.instance_id}.json"
        p.write_text(json.dumps(self.to_json(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return p


def load_instances(directory: Path = INSTANCES) -> dict[str, Instance]:
    out = {}
    for p in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        inst = Instance.from_row(json.loads(p.read_text(encoding="utf-8")))
        out[inst.instance_id] = inst
    return out


def dataset_rows(cache: Path | None = None) -> list[dict[str, Any]]:
    """All 500 rows of SWE-bench Verified, downloaded once from the Hugging Face rows API."""
    path = (cache or cache_dir()) / "verified.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    rows: list[dict[str, Any]] = []
    for offset in range(0, N_ROWS, 100):
        with urllib.request.urlopen(ROWS_URL.format(offset=offset), timeout=120) as r:
            rows.extend(x["row"] for x in json.load(r)["rows"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def fetch(ids: list[str], directory: Path = INSTANCES) -> list[Instance]:
    """Save the named instances as task files (keeping any local validation already recorded)."""
    rows = {r["instance_id"]: r for r in dataset_rows()}
    have = load_instances(directory)
    out = []
    for i in ids:
        if i not in rows:
            raise KeyError(f"{i} is not in {DATASET}")
        inst = Instance.from_row(rows[i])
        if i in have:
            inst.local = have[i].local
        inst.save(directory)
        out.append(inst)
    return out


# --- repositories and environments -----------------------------------------------------------

def _git(*args: str, cwd: Path | None = None, check: bool = True, input: str | None = None,
         timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", input=input, timeout=timeout, check=check)


MAX_WORK_PATH = 150  # the agent's tools and the instance's Python see plain paths (MAX_PATH 260)


def rmtree(path: Path) -> None:
    """``shutil.rmtree`` that clears the read-only bit git sets on its objects (Windows)."""
    def onerror(fn, p, _exc):
        os.chmod(p, 0o666)
        fn(p)

    if path.exists():
        shutil.rmtree(long_path(path), onerror=onerror)


def mirror(repo: str, cache: Path | None = None) -> Path:
    """A bare mirror of the GitHub repository, cloned once and refreshed when a commit is missing."""
    path = (cache or cache_dir()) / "repos" / (repo.replace("/", "__") + ".git")
    if not path.is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        _git("clone", "--mirror", "--quiet", f"https://github.com/{repo}.git", str(path), timeout=3600)
    return path


def has_commit(mirror_path: Path, commit: str) -> bool:
    return _git("cat-file", "-e", f"{commit}^{{commit}}", cwd=mirror_path, check=False).returncode == 0


def checkout(repo: str, commit: str, dest: Path, cache: Path | None = None) -> None:
    """``git archive`` of one commit, extracted into ``dest`` and committed there as the only
    history: the agent can diff against it but cannot read the fix out of ``git log``."""
    m = mirror(repo, cache)
    if not has_commit(m, commit):
        _git("remote", "update", "--prune", cwd=m, timeout=3600)
    tar = subprocess.run(["git", "archive", "--format=tar", commit], cwd=m, capture_output=True,
                         check=True, timeout=1800).stdout
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        _extract(tf, dest)
    _git("init", "--quiet", "-b", "main", cwd=dest)
    _git("config", "core.autocrlf", "false", cwd=dest)
    _git("config", "core.longpaths", "true", cwd=dest)
    _git("add", "-A", cwd=dest)
    _git(*GIT_ID, "commit", "--quiet", "-m", f"{repo} @ {commit[:12]}", cwd=dest)


def _extract(tf: tarfile.TarFile, dest: Path) -> None:
    """Write a ``git archive`` tar under ``dest`` through extended-length paths (``tarfile``'s
    own extraction joins members with ``/``, which those paths reject). Symlinks become files
    holding their target, as git itself checks them out on Windows without symlink rights."""
    for m in tf.getmembers():
        parts = m.name.split("/")
        if m.name.startswith("/") or ".." in parts:
            raise ValueError(f"unsafe archive member {m.name!r}")
        target = long_path(dest.joinpath(*parts))
        if m.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if m.issym():
            target.write_text(m.linkname, encoding="utf-8")
        elif m.isreg():
            with tf.extractfile(m) as f:  # type: ignore[union-attr]
                target.write_bytes(f.read())


def _uv(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None,
        timeout: int = 1800) -> subprocess.CompletedProcess:
    p = subprocess.run(["uv", *args], cwd=cwd, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, check=False)
    if p.returncode:
        raise RuntimeError(f"uv {' '.join(args[:3])} failed:\n{p.stderr[-2000:]}")
    return p


def env_python(env: Path) -> Path:
    return env / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")


def build_env_vars(inst: Instance) -> dict[str, str]:
    """setuptools_scm cannot read a version from a single-commit checkout without tags."""
    return {**os.environ, "SETUPTOOLS_SCM_PRETEND_VERSION": f"{inst.version}.0"}


def ensure_env(inst: Instance, cache: Path | None = None, log=print) -> Path:
    """The instance's virtualenv: the harness's Python and pins, the repository's requirements
    and an editable install at the environment-setup commit. Built once per environment key."""
    cache = cache or cache_dir()
    env = cache / "envs" / inst.env_key
    marker = env / "prism-ready.json"
    if marker.is_file():
        return env
    rmtree(env)
    spec = inst.spec
    log(f"building environment {inst.env_key} (python {spec.python})")
    _uv("venv", "--quiet", "--seed", "--python", spec.python, str(env))
    src = cache / "envsrc" / inst.env_key
    rmtree(src)
    checkout(inst.repo, inst.environment_setup_commit, src, cache)
    (env / "constraints.txt").write_text("\n".join(spec.constraints) + "\n", encoding="utf-8")
    base = _pip_base(env)
    ev = build_env_vars(inst)
    if spec.pins:
        _uv(*base, *spec.pins, env=ev)
    isolation = True
    if spec.reqs and (src / spec.reqs).is_file():  # may itself install ``-e .`` (pylint)
        isolation = _install_project(base, ("-r", spec.reqs), src, ev)
    isolation = _install_project(base, spec.install, src, ev, isolation)
    if spec.extra:
        _uv(*base, *spec.extra, env=ev)
    marker.write_text(json.dumps({"instance": inst.instance_id, "python": spec.python,
                                  "built": time.strftime("%Y-%m-%d %H:%M:%S"),
                                  "platform": platform.platform(), "build_isolation": isolation}),
                      encoding="utf-8")
    return env


def _pip_base(env: Path) -> tuple[str, ...]:
    return ("pip", "install", "--quiet", "--python", str(env_python(env)), "-c",
            str(env / "constraints.txt"))


def _install_project(base: tuple[str, ...], target: tuple[str, ...], cwd: Path, ev: dict[str, str],
                     isolation: bool = True) -> bool:
    """Editable install of the checkout. A project whose pyproject pins a setuptools older than
    PEP 660 (pylint 2.x: ``setuptools~=62.6``) builds with the environment's own setuptools
    instead. Returns whether build isolation was used."""
    if isolation:
        try:
            _uv(*base, *target, cwd=cwd, env=ev)
            return True
        except RuntimeError as e:
            if "build_editable" not in str(e):
                raise
    _uv(*base, "--no-build-isolation", *target, cwd=cwd, env=ev)
    return False


def install_editable(inst: Instance, env: Path, work: Path) -> None:
    """Install this run's working copy into the environment, with its dependencies at the base
    commit (the harness runs the install there too: dependencies drift between the environment
    commit and the base commit, e.g. pytest 5.4's ``wcwidth``). Seconds once the environment
    holds them."""
    marker = json.loads((env / "prism-ready.json").read_text(encoding="utf-8")) \
        if (env / "prism-ready.json").is_file() else {}
    _install_project(_pip_base(env), inst.spec.install, work, build_env_vars(inst),
                     isolation=marker.get("build_isolation", True))


def run_environment(inst: Instance, env: Path) -> dict[str, str]:
    """What the agent's shell sees: the instance's virtualenv first on PATH."""
    scripts = env_python(env).parent
    return {"PATH": f"{scripts}{os.pathsep}{os.environ.get('PATH', '')}", "VIRTUAL_ENV": str(env),
            "SETUPTOOLS_SCM_PRETEND_VERSION": f"{inst.version}.0"}


# --- evaluation (SWE-bench grading, pytest repositories) ---------------------------------------

def patched_files(test_patch: str) -> list[str]:
    """The files the test patch touches: what the harness runs pytest on (``get_test_directives``)."""
    out = []
    for m in re.finditer(r"^diff --git a/(\S+) b/(\S+)$", test_patch, re.MULTILINE):
        if m.group(2) not in out:
            out.append(m.group(2))
    return out


def parse_pytest(log: str) -> dict[str, str]:
    """Test id -> status from ``pytest -rA``'s short summary (the harness's ``parse_log_pytest``)."""
    out = {}
    for line in log.splitlines():
        if not line.startswith(STATUSES):
            continue
        if line.startswith("FAILED"):
            line = line.replace(" - ", " ")
        parts = line.split()
        if len(parts) <= 1:
            continue
        if parts[0] == "SKIPPED" and re.fullmatch(r"\[\d+\]", parts[1]):
            continue  # ``SKIPPED [N] path:line: reason`` is a count, not a test
        out[parts[1]] = parts[0]
    return out


def run_tests(python: Path | str, work: Path, files: list[str], timeout: int = 1800) -> str:
    env = {**os.environ, "PATH": f"{Path(python).parent}{os.pathsep}{os.environ.get('PATH', '')}",
           "VIRTUAL_ENV": str(Path(python).parent.parent)}
    env.pop("PYTHONPATH", None)
    # pytest's own suite prunes a shared temp root, so each check gets its own; it also writes
    # test files several directories deep under it, so the root must be short (a temp root
    # under the run directory took pytester's files past Windows' 260-character limit and
    # failed four PASS_TO_PASS tests in every pilot run)
    tmp = cache_dir() / "tmp" / hashlib.sha1(str(work).encode()).hexdigest()[:8]
    rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    env.update(TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
    try:
        p = subprocess.run([str(python), "-m", *PYTEST, *files], cwd=work, env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    finally:
        rmtree(tmp)
    return p.stdout + "\n" + p.stderr


def apply_test_patch(inst: Instance, work: Path) -> str | None:
    """Reset the test files to the base commit and apply the hidden tests (as the harness does).
    Returns the error text when the patch does not apply."""
    files = patched_files(inst.test_patch)
    tracked = set(_git("ls-files", "--", *files, cwd=work, check=False).stdout.split())
    if tracked:
        _git("checkout", "HEAD", "--", *sorted(tracked), cwd=work, check=False)
    for f in files:  # files the patch adds, left by an earlier application
        if f not in tracked and (work / f).is_file():
            (work / f).unlink()
    p = _git("apply", "--whitespace=nowarn", "-", cwd=work, check=False, input=inst.test_patch)
    return None if p.returncode == 0 else p.stderr.strip() or "git apply failed"


def grade(inst: Instance, statuses: dict[str, str], f2p: list[str] | None = None,
          p2p: list[str] | None = None) -> tuple[bool, dict[str, Any]]:
    f2p = inst.f2p if f2p is None else f2p
    p2p = inst.p2p if p2p is None else p2p
    f2p_fail = [t for t in f2p if statuses.get(t) not in PASS]
    p2p_fail = [t for t in p2p if statuses.get(t) not in PASS]
    ok = not f2p_fail and not p2p_fail
    return ok, {"f2p": f"{len(f2p) - len(f2p_fail)}/{len(f2p)}", "p2p": f"{len(p2p) - len(p2p_fail)}/{len(p2p)}",
                "f2p_failed": f2p_fail[:20], "p2p_failed": p2p_fail[:20]}


def evaluate(inst: Instance, python: Path | str, work: Path) -> tuple[dict[str, str], str | None]:
    """Statuses of the instance's tests in ``work`` after the hidden test patch, or the apply error."""
    err = apply_test_patch(inst, work)
    if err:
        return {}, err
    log = run_tests(python, work, patched_files(inst.test_patch))
    if work.parent.is_dir():  # next to the run's harness output
        (work.parent / "swe_tests.log").write_text(log, encoding="utf-8")
    return parse_pytest(log), None


def validate(inst: Instance, cache: Path | None = None, log=print) -> dict[str, Any]:
    """Prove the instance on this machine: FAIL_TO_PASS fails at the base commit and passes
    with the maintainers' patch; PASS_TO_PASS passes both times. Records the lists that hold
    here (``local``) so the checker never blames the agent for a platform failure."""
    cache = cache or cache_dir()
    env = ensure_env(inst, cache, log)
    py = env_python(env)
    work = cache / "validate" / inst.instance_id / "work"
    rmtree(work.parent)
    checkout(inst.repo, inst.base_commit, work, cache)
    install_editable(inst, env, work)
    t0 = time.monotonic()
    before, err = evaluate(inst, py, work)
    if err:
        return {"ok": False, "error": f"test patch: {err}"}
    shutil.copy(work.parent / "swe_tests.log", work.parent / "before.log")
    p = _git("apply", "--whitespace=nowarn", "-", cwd=work, check=False, input=inst.patch)
    if p.returncode:
        return {"ok": False, "error": f"gold patch: {p.stderr.strip()}"}
    after, err = evaluate(inst, py, work)
    if err:
        return {"ok": False, "error": f"test patch after gold: {err}"}
    seconds = round((time.monotonic() - t0) / 2, 1)
    f2p_ok = [t for t in inst.fail_to_pass if before.get(t) not in PASS and after.get(t) in PASS]
    p2p_ok = [t for t in inst.pass_to_pass if before.get(t) in PASS and after.get(t) in PASS]
    f2p_dropped = [t for t in inst.fail_to_pass if t not in f2p_ok]
    p2p_dropped = [t for t in inst.pass_to_pass if t not in p2p_ok]
    ok = bool(f2p_ok) and not f2p_dropped
    pyver = subprocess.run([str(py), "-c", "import platform; print(platform.python_version())"],
                           capture_output=True, text=True, check=False).stdout.strip()
    inst.local = {"ok": ok, "python": pyver, "platform": platform.platform(),
                  "validated": time.strftime("%Y-%m-%d"), "test_seconds": seconds,
                  "fail_to_pass": f2p_ok, "pass_to_pass": p2p_ok,
                  "f2p_dropped": f2p_dropped, "p2p_dropped": p2p_dropped,
                  "f2p_before": {t: before.get(t, "missing") for t in f2p_dropped},
                  "f2p_after": {t: after.get(t, "missing") for t in f2p_dropped}}
    return inst.local


# --- the task ---------------------------------------------------------------------------------

PROMPT = """The Python project in the current directory ({repo}) has this issue reported against it:

<issue>
{problem}
</issue>

Fix the issue in the project's source. The project is installed in the active Python environment, \
so `python` and `pytest` run against your working copy. Make the smallest change that resolves \
the issue and keeps the existing tests passing; do not modify the existing tests."""


class SWETask(Task):
    """One SWE-bench Verified instance. Subclasses (``task_class``) bind ``instance``."""

    instance: Instance
    kind = "bugfix"
    harnesses = ("claude_code",)

    def __init__(self, seed: int = 1234, env_python: str | None = None, editable: bool = True,
                 cache: Path | None = None):
        self.seed = seed
        self._python = Path(env_python) if env_python else None
        self._editable = editable
        self._cache = cache

    @property
    def prompt(self) -> str:
        return PROMPT.format(repo=self.instance.repo, problem=self.instance.problem_statement.strip())

    def python(self) -> Path:
        if self._python is None:
            self._python = env_python(ensure_env(self.instance, self._cache))
        return self._python

    def setup(self, work: Path) -> None:
        if os.name == "nt" and len(str(work.resolve())) > MAX_WORK_PATH:
            raise ValueError(f"work dir {work} is too long for a real repository's tree under "
                             f"Windows' 260-character path limit: use a shorter bench --out")
        checkout(self.instance.repo, self.instance.base_commit, work, self._cache)
        py = self.python()
        if self._editable:
            install_editable(self.instance, py.parent.parent, work)

    def environment(self, work: Path) -> dict[str, str]:
        return run_environment(self.instance, self.python().parent.parent)

    def check(self, work: Path, final_text: str) -> Check:
        statuses, err = evaluate(self.instance, self.python(), work)
        if err:
            return Check(False, f"test patch did not apply: {err[:200]}")
        ok, extra = grade(self.instance, statuses)
        return Check(ok, f"f2p={extra['f2p']} p2p={extra['p2p']}", extra)

    def dry_run_steps(self, work: Path) -> list[dict[str, Any]]:
        gold = work.parent / "swe_gold.patch"
        gold.write_text(self.instance.patch, encoding="utf-8")
        files = patched_files(self.instance.test_patch)
        return [
            {"tool_use": {"name": "Bash", "input": {"command": f"python -m pytest -rA -x {' '.join(files)}",
                                                    "description": "run the tests"}}},
            {"tool_use": {"name": "Bash", "input": {"command": f'git apply "{gold.as_posix()}"',
                                                    "description": "apply the fix"}}},
            {"text": f"Fixed {self.instance.instance_id}."},
        ]


def regrade(out: Path, task_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Grade finished runs again from their work trees (the checker is a pure function of the
    final tree) and rewrite ``results.jsonl``: for a checker fix after the fact. Each changed
    record keeps its first verdict under ``regraded_from``. Returns the changed records."""
    from prism.bench.tasks import TASKS

    path = out / "results.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    changed = []
    for r in rows:
        if not r["task"].startswith(TASK_PREFIX) or (task_ids and r["task"] not in task_ids):
            continue
        work = out / "runs" / r["run_id"] / "work"
        if not work.is_dir():
            continue
        task = TASKS[r["task"]]()
        if isinstance(task, SWETask):  # the reading tasks' review variant has no environment
            install_editable(task.instance, task.python().parent.parent, work)
        check = task.check(work, "")
        if (check.success, check.detail) != (r["success"], r["check_detail"]):
            r.setdefault("regraded_from", {"success": r["success"], "check_detail": r["check_detail"]})
            r["success"], r["check_detail"] = check.success, check.detail
            changed.append(r)
    if changed:
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return changed


def task_class(inst: Instance) -> type[SWETask]:
    return type(f"SWE_{inst.instance_id.replace('-', '_')}", (SWETask,),
                {"id": inst.task_id, "instance": inst, "__doc__": f"SWE-bench Verified {inst.instance_id}"})


def swe_tasks(directory: Path = INSTANCES) -> dict[str, type[SWETask]]:
    return {inst.task_id: task_class(inst) for inst in load_instances(directory).values()}
