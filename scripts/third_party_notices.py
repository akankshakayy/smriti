"""Generate THIRD_PARTY_NOTICES.md: every dependency and model Smriti uses, with its
licence and whether that licence restricts offering Smriti as a service.

    uv run python scripts/third_party_notices.py          # write THIRD_PARTY_NOTICES.md
    uv run python scripts/third_party_notices.py --check  # exit 1 if it is out of date
    (make notices)

Sources:
- Python: uv.lock (every locked package; runtime = reachable from the workspace
  members backend, worker and eval; dev = reachable only from the `dev` group), with
  the licence from the installed package's metadata (License-Expression, else License,
  else the "License ::" classifiers).
- Web: web/package-lock.json (the `license` field; `dev: true` = build/test only).
- Desktop: desktop/**/Cargo.lock and desktop/package-lock.json when they exist.
- licenses/models.toml: models, cloud services, servers, evaluation-only packages and
  corrections for packages whose metadata is missing or incomplete.

Flags (worst branch of an AND, best branch of an OR):
- restricts: restricts offering Smriti as a service, or needs permission first:
  AGPL, SSPL, BUSL/BSL, Elastic, Commons Clause, EUPL, CC-*-NC, non-commercial,
  research-only, and custom licences (LicenseRef-*) unless listed otherwise.
- unknown: no licence found, or marked "verify": treated as restricting until checked.
- copyleft: GPL, LGPL, MPL, EPL, CDDL, CC-BY-SA: obligations when the code is
  distributed (the desktop app, an on-premises install for a customer); a hosted
  service is not distribution, but these must still be honoured if we ship them.
- ok: permissive (MIT, BSD, Apache-2.0, ISC, PSF, Unlicense, 0BSD, Zlib, CC0, CC-BY,
  BlueOak, OFL fonts, PostgreSQL, Python-2.0, MIT-0).
The output has no timestamp, so --check is deterministic.
"""

import argparse
import importlib.metadata as md
import json
import re
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "THIRD_PARTY_NOTICES.md"
DATA = ROOT / "licenses" / "models.toml"
WORKSPACE_MEMBERS = ("smriti-backend", "smriti-worker", "smriti-eval")
OWN_PACKAGES = {"smriti", *WORKSPACE_MEMBERS}

OK, COPYLEFT, UNKNOWN, RESTRICTS = "ok", "copyleft", "unknown", "restricts"
SEVERITY = {OK: 0, COPYLEFT: 1, UNKNOWN: 2, RESTRICTS: 3}
NOT_USED, SERVICE = "not-used", "service"
LABELS = {
    OK: "ok",
    COPYLEFT: "copyleft: obligations when distributing",
    UNKNOWN: "UNKNOWN: check before offering as a service",
    RESTRICTS: "RESTRICTS SERVICE",
    NOT_USED: "not used",
    SERVICE: "service (development only)",
}

PERMISSIVE = {
    "MIT", "MIT-0", "BSD", "BSD-2-Clause", "BSD-3-Clause", "0BSD", "Apache-2.0", "ISC",
    "PSF-2.0", "Python-2.0", "Unlicense", "Zlib", "CC0-1.0", "CC-BY-3.0", "CC-BY-4.0",
    "BlueOak-1.0.0", "OFL-1.1", "PostgreSQL", "BSL-1.0", "MIT-CMU", "X11", "WTFPL",
}  # fmt: skip
# BSL-1.0 is the Boost licence (permissive); Business Source is BUSL-1.1.
RESTRICTIVE_PATTERNS = (
    r"^AGPL", r"^SSPL", r"^BUSL", r"Business Source", r"^Elastic", r"Commons[- ]Clause",
    r"^EUPL", r"^CC-BY(-SA)?-NC", r"-NC-", r"non-?commercial", r"research", r"^LicenseRef-",
)  # fmt: skip
COPYLEFT_PATTERNS = (r"^GPL", r"^LGPL", r"^MPL", r"^EPL", r"^CDDL", r"^CC-BY-SA")

# Free-text licence names (metadata `License` fields, classifiers) -> SPDX ids.
ALIASES = {
    "mit license": "MIT",
    "mit": "MIT",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache licensed, as found in the license file": "Apache-2.0",
    "3-clause bsd license": "BSD-3-Clause",
    "bsd license": "BSD",
    "bsd": "BSD",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
    "isc license (iscl)": "ISC",
    "the unlicense (unlicense)": "Unlicense",
}


def normalise(raw: str | None) -> str:
    """A licence string as an SPDX-like expression ("unknown" when empty)."""
    if raw is None or not raw.strip():
        return "unknown"
    text = " ".join(raw.split())
    alias = ALIASES.get(text.lower())
    if alias:
        return alias
    text = re.sub(r"\s+(or|and|with)\s+", lambda m: f" {m.group(1).upper()} ", text, flags=re.I)
    return text


def _single(licence: str) -> str:
    lid = licence.strip().strip("()").strip()
    if not lid or lid.lower() in {"unknown", "verify", "none", "unlicensed"}:
        return UNKNOWN
    if " WITH " in lid:  # e.g. "GPL-2.0 WITH Classpath-exception-2.0": the base decides
        lid = lid.split(" WITH ", 1)[0]
    base = lid.removesuffix("+").removesuffix("-or-later").removesuffix("-only")
    if lid in PERMISSIVE or base in PERMISSIVE:
        return OK
    if any(re.search(p, lid, re.I) for p in RESTRICTIVE_PATTERNS):
        return RESTRICTS
    if any(re.search(p, lid, re.I) for p in COPYLEFT_PATTERNS):
        return COPYLEFT
    return UNKNOWN


def _split_top(expr: str, op: str) -> list[str]:
    parts, depth, start = [], 0, 0
    token = f" {op} "
    i = 0
    while i < len(expr):
        ch = expr[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and expr.startswith(token, i):
            parts.append(expr[start:i])
            i += len(token)
            start = i
            continue
        i += 1
    parts.append(expr[start:])
    return [p.strip() for p in parts]


def classify(expr: str) -> str:
    """ok / copyleft / unknown / restricts for an SPDX-like expression: OR takes the
    best branch, AND the worst."""
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")") and _balanced(expr[1:-1]):
        expr = expr[1:-1].strip()
    branches = _split_top(expr, "OR")
    if len(branches) > 1:
        return min((classify(b) for b in branches), key=SEVERITY.__getitem__)
    parts = _split_top(expr, "AND")
    if len(parts) > 1:
        return max((classify(p) for p in parts), key=SEVERITY.__getitem__)
    return _single(expr)


def _balanced(text: str) -> bool:
    depth = 0
    for ch in text:
        depth += ch == "("
        depth -= ch == ")"
        if depth < 0:
            return False
    return depth == 0


@dataclass(frozen=True)
class Entry:
    name: str
    version: str
    licence: str
    flag: str
    scope: str = ""
    note: str = ""
    extra: dict[str, str] = field(default_factory=dict)


def _flag(licence: str, verdict: str | None) -> str:
    return verdict if verdict else classify(licence)


# --- Python --------------------------------------------------------------------------


def _metadata_licence(name: str) -> str | None:
    try:
        meta = md.metadata(name)
    except md.PackageNotFoundError:
        return None
    expr = meta.get("License-Expression")
    if expr:
        return str(expr)
    lic = meta.get("License")
    if lic and len(lic) < 100 and "\n" not in lic.strip():
        return str(lic)
    classifiers = [
        c.split("::")[-1].strip()
        for c in meta.get_all("Classifier") or []
        if c.startswith("License ::") and c.split("::")[-1].strip() != "OSI Approved"
    ]
    if classifiers:
        return " OR ".join(normalise(c) for c in sorted(set(classifiers)))
    return None


def _reachable(packages: dict[str, dict[str, object]], roots: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    stack = list(roots)
    while stack:
        name = stack.pop()
        if name in seen or name not in packages:
            continue
        seen.add(name)
        deps = packages[name].get("dependencies") or []
        stack.extend(d["name"] for d in deps)  # type: ignore[union-attr,index]
    return seen


def python_entries(data: dict[str, object]) -> list[Entry]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    packages: dict[str, dict[str, object]] = {}
    versions: dict[str, list[str]] = {}
    for p in lock["package"]:
        packages.setdefault(p["name"], p)
        versions.setdefault(p["name"], []).append(str(p.get("version", "")))
    runtime = _reachable(packages, WORKSPACE_MEMBERS) - OWN_PACKAGES
    root = packages.get("smriti", {})
    dev_roots = [d["name"] for d in (root.get("dev-dependencies") or {}).get("dev", [])]  # type: ignore[union-attr]
    dev = _reachable(packages, dev_roots) - runtime - OWN_PACKAGES
    overrides: dict[str, dict[str, str]] = data.get("python_override", {})  # type: ignore[assignment]
    out = []
    for name in sorted(runtime | dev):
        o = overrides.get(name, {})
        licence = normalise(o.get("licence") or _metadata_licence(name))
        out.append(
            Entry(
                name=name,
                version=", ".join(sorted(set(versions[name]))),
                licence=licence,
                flag=_flag(licence, o.get("verdict")),
                scope="runtime" if name in runtime else "dev",
                note=o.get("note", ""),
            )
        )
    return out


def eval_python_entries(data: dict[str, object]) -> list[Entry]:
    rows: list[dict[str, str]] = data.get("eval_python", [])  # type: ignore[assignment]
    return [
        Entry(r["name"], "unpinned", normalise(r["licence"]), _flag(r["licence"], r.get("verdict")),
              "eval only", r.get("note", ""))
        for r in sorted(rows, key=lambda r: r["name"].lower())
    ]  # fmt: skip


# --- npm -----------------------------------------------------------------------------


def npm_entries(lockfile: Path, notes: dict[str, str] | None = None) -> list[Entry]:
    """`notes` (licenses/models.toml [npm_note]) adds a note to a package by name."""
    lock = json.loads(lockfile.read_text())
    notes = notes or {}
    out = []
    for path, info in lock.get("packages", {}).items():
        if not path:
            continue
        name = info.get("name") or path.rsplit("node_modules/", 1)[-1]
        raw = info.get("license")
        if isinstance(raw, dict):
            raw = raw.get("type")
        if raw is None:
            pkg = lockfile.parent / path / "package.json"
            if pkg.exists():
                raw = json.loads(pkg.read_text()).get("license")
        licence = normalise(raw if isinstance(raw, str) else None)
        out.append(
            Entry(
                name=name,
                version=str(info.get("version", "")),
                licence=licence,
                flag=classify(licence),
                scope="dev" if info.get("dev") else "runtime",
                note=notes.get(name, ""),
            )
        )
    unique = {(e.name, e.version, e.scope): e for e in out}
    return sorted(unique.values(), key=lambda e: (e.name, e.version))


# --- Rust ----------------------------------------------------------------------------


def cargo_entries(lockfile: Path) -> list[Entry]:
    lock = tomllib.loads(lockfile.read_text())
    crates = {
        (p["name"], p["version"])
        for p in lock.get("package", [])
        if p.get("source")  # crates from a registry or repository; local ones have none
    }
    return [
        Entry(name, version, "unknown (run cargo-about)", UNKNOWN, "runtime")
        for name, version in sorted(crates)
    ]


# --- Curated -------------------------------------------------------------------------


def curated(data: dict[str, object], kind: str) -> list[Entry]:
    rows: list[dict[str, str]] = data.get(kind, [])  # type: ignore[assignment]
    out = []
    for r in rows:
        if kind == "service":
            where = {"id": r["id"], "source": r["source"]}
            used = r.get("used_in", "")
            out.append(Entry(r["name"], "", r["terms"], SERVICE, used, r.get("note", ""), where))
            continue
        licence = normalise(r["licence"])
        out.append(
            Entry(
                name=r["name"],
                version="",
                licence=licence,
                flag=_flag(licence, r.get("verdict")),
                scope=r.get("used_in", ""),
                note=r.get("note", ""),
                extra={"id": r["id"], "source": r["source"]},
            )
        )
    return out


# --- Rendering -----------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _table(entries: list[Entry], *, models: bool = False) -> list[str]:
    if models:
        lines = ["| Name | Id | Licence | Flag | Used in | Note |", "|---|---|---|---|---|---|"]
        for e in entries:
            name = f"[{_cell(e.name)}]({e.extra['source']})"
            row = [name, f"`{_cell(e.extra['id'])}`", _cell(e.licence), LABELS[e.flag],
                   _cell(e.scope), _cell(e.note)]  # fmt: skip
            lines.append("| " + " | ".join(row) + " |")
        return lines
    lines = ["| Package | Version | Licence | Scope | Flag | Note |", "|---|---|---|---|---|---|"]
    for e in entries:
        row = [_cell(e.name), _cell(e.version), _cell(e.licence), e.scope, LABELS[e.flag],
               _cell(e.note)]  # fmt: skip
        lines.append("| " + " | ".join(row) + " |")
    return lines


def _counts(entries: list[Entry]) -> str:
    counts = {k: sum(e.flag == k for e in entries) for k in LABELS}
    shown = [f"{n} {LABELS[k].split(':')[0].lower()}" for k, n in counts.items() if n]
    return f"{len(entries)} entries: " + ", ".join(shown)


def render() -> str:
    data = tomllib.loads(DATA.read_text())
    sections: list[tuple[str, str, list[Entry], bool]] = [
        ("Models", "Weights Smriti can load (licences from `licenses/models.toml`).",
         curated(data, "model"), True),
        ("Cloud services (development only)",
         "Called only with `ENVIRONMENT=development` for allowed recordings (CLAUDE.md "
         "rule 1); not part of the product.", curated(data, "service"), True),
        ("Servers Smriti runs next to", "Separate programs, not linked into Smriti.",
         curated(data, "runtime"), True),
        ("Python packages (uv.lock)",
         "runtime = installed with the backend, worker or eval; dev = tests and lint only.",
         python_entries(data), False),
        ("Python packages for the speech-to-text evaluation only",
         "`scripts/stt_candidates/requirements*.txt`: installed where the evaluation runs, "
         "never in the deployed image.", eval_python_entries(data), False),
    ]  # fmt: skip
    web_lock = ROOT / "web" / "package-lock.json"
    if web_lock.exists():
        sections.append(
            ("Web app packages (web/package-lock.json)",
             "runtime = bundled into the web app; dev = build and test tools only.",
             npm_entries(web_lock, data.get("npm_note", {})), False)
        )  # fmt: skip
    desktop = ROOT / "desktop"
    if desktop.exists():
        for lock in sorted(desktop.rglob("Cargo.lock")):
            rel = lock.relative_to(ROOT)
            sections.append((f"Desktop crates ({rel})", "Licences need cargo-about.",
                             cargo_entries(lock), False))  # fmt: skip
        desktop_npm = desktop / "package-lock.json"
        if desktop_npm.exists():
            sections.append(("Desktop app packages (desktop/package-lock.json)", "",
                             npm_entries(desktop_npm), False))  # fmt: skip

    lines = [
        "# Third-party notices",
        "",
        "Generated by `uv run python scripts/third_party_notices.py` (`make notices`) from",
        "`uv.lock`, the installed Python packages' metadata, `web/package-lock.json`",
        "and `licenses/models.toml`. Do not edit by hand; `--check` fails when it is out",
        "of date. Licences of the listed projects are theirs; this file is a summary for",
        "Smriti's own compliance, not legal advice.",
        "",
        "Flags: **RESTRICTS SERVICE** = the licence restricts offering Smriti as a service",
        "to other companies, or needs written permission first. **UNKNOWN** = no licence",
        "found or still to verify: treated as restricting until checked. **copyleft** =",
        "obligations when the code is distributed (the desktop app, an on-premises install",
        "for a customer). Everything else is permissive.",
        "",
        "## Needs attention before offering Smriti as a service",
        "",
    ]
    flagged = [
        (title, e)
        for title, _intro, entries, _m in sections
        for e in entries
        if e.flag in (RESTRICTS, UNKNOWN, COPYLEFT)
    ]
    order = {RESTRICTS: 0, UNKNOWN: 1, COPYLEFT: 2}
    flagged.sort(key=lambda t: (order[t[1].flag], t[0], t[1].name.lower(), t[1].version))
    lines += ["| Flag | What | Where | Licence | Scope | Note |", "|---|---|---|---|---|---|"]
    for title, e in flagged:
        what = f"{e.name} {e.version}".strip()
        row = [LABELS[e.flag], _cell(what), title.split(" (")[0], _cell(e.licence),
               _cell(e.scope), _cell(e.note)]  # fmt: skip
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    for title, intro, entries, models in sections:
        lines += [f"## {title}", ""]
        if intro:
            lines += [intro, ""]
        lines += [_counts(entries), ""]
        lines += _table(entries, models=models)
        lines.append("")
    if not (ROOT / "desktop").exists():
        lines += [
            "## Desktop app",
            "",
            "Not in this repository yet. When it is added, its `Cargo.lock` and",
            "`package-lock.json` are listed here (crate licences need `cargo-about`).",
            "",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="exit 1 if the file is stale")
    args = parser.parse_args(argv)
    text = render()
    if args.check:
        current = OUTPUT.read_text() if OUTPUT.exists() else ""
        if current != text:
            print(
                "THIRD_PARTY_NOTICES.md is out of date: run `make notices` and commit it",
                file=sys.stderr,
            )
            return 1
        print("THIRD_PARTY_NOTICES.md is up to date")
        return 0
    OUTPUT.write_text(text)
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
