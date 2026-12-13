#!/usr/bin/env python
"""
Contract checks. Run from repo root:

    python scripts/check_contracts.py                 # core checks; unbuilt things are reported as PEND
    python scripts/check_contracts.py --through S2    # also require specs/tests/artifacts for slices S0..S2
    python scripts/check_contracts.py --strict        # everything must exist (use before submission)
    python scripts/check_contracts.py --db URL        # also apply schema.sql to a throwaway Postgres DB

Exit code 1 if any check FAILs. PEND never fails unless it falls inside --through / --strict.
Requires: pydantic>=2, pyyaml. Optional: psycopg (for --db), fastapi (route check once the app exists).
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

results: list[tuple[str, str, str]] = []  # (status, name, detail)


def ok(name: str) -> None:
    results.append(("PASS", name, ""))


def fail(name: str, detail: str) -> None:
    results.append(("FAIL", name, detail))


def pend(name: str, detail: str) -> None:
    results.append(("PEND", name, detail))


def slice_num(s: str) -> int:
    return int(s[1:])


# ------------------------------------------------------------------ 1. models + examples
def check_models():
    try:
        from app.schemas import contracts as c
    except Exception as e:  # noqa: BLE001
        fail("contracts import", repr(e))
        return None
    ok("contracts import")

    # money fields must never be float
    bad = []
    for name, obj in vars(c).items():
        if isinstance(obj, type) and issubclass(obj, c.BaseModel) and obj.__module__ == c.__name__:
            for fname, f in obj.model_fields.items():
                if fname in c.MONEY_FIELDS and "float" in str(f.annotation):
                    bad.append(f"{name}.{fname}")
    src_tree = ast.parse((ROOT / "backend/app/schemas/contracts.py").read_text())
    for node in ast.walk(src_tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in c.MONEY_FIELDS and "float" in ast.unparse(node.annotation):
                bad.append(f"AST:{node.target.id}")
    fail("no float money", ", ".join(sorted(set(bad)))) if bad else ok("no float money")

    # float input must land as exact Decimal, not binary noise
    try:
        inv = c.ExtractedInvoice(total=1150.1, subtotal="1,000.10", tax=150)
        assert inv.total == Decimal("1150.1") and inv.subtotal == Decimal("1000.10") and inv.tax == Decimal("150")
        assert c.ExtractedInvoice(currency="usd").currency == "USD"
        ok("decimal coercion")
    except Exception as e:  # noqa: BLE001
        fail("decimal coercion", repr(e))

    # money serialises as string in JSON
    try:
        dumped = json.loads(c.ExtractedInvoice(total="12.50").model_dump_json())
        assert dumped["total"] == "12.50", dumped["total"]
        ok("money serialises as string")
    except Exception as e:  # noqa: BLE001
        fail("money serialises as string", repr(e))

    # Decimal precision policy (matches NUMERIC(18,4))
    try:
        assert c.ExtractedInvoice(total="1.23455").total == Decimal("1.2346"), "half-up rounding to 4 places"
        assert c.ExtractedInvoice(total="2.5").total == Decimal("2.5"), "<=4 places left untouched"
        assert c.ExtractedInvoice(total="99999999999999.9999").total == Decimal("99999999999999.9999")
        try:
            c.ExtractedInvoice(total="100000000000000")
            raise AssertionError("1e14 must be rejected")
        except AssertionError:
            raise
        except Exception:  # noqa: BLE001
            pass
        ok("decimal precision policy")
    except Exception as e:  # noqa: BLE001
        fail("decimal precision policy", repr(e))

    # upload result must carry job_id when accepted
    try:
        from uuid import uuid4
        from datetime import datetime, timezone

        doc = c.DocumentOut(id=uuid4(), filename="a.pdf", file_type="pdf", size_bytes=1, sha256="a" * 64,
                            status="queued", uploaded_at=datetime.now(timezone.utc))
        c.UploadItemResult(filename="a.pdf", accepted=True, document=doc, job_id=uuid4())
        c.UploadItemResult(filename="b.exe", accepted=False, error=c.ErrorBody(code="unsupported_file_type", message="x"))
        for bad in (dict(accepted=True, document=doc), dict(accepted=False)):
            try:
                c.UploadItemResult(filename="x", **bad)
                raise AssertionError(f"inconsistent upload result accepted: {bad.keys()}")
            except AssertionError:
                raise
            except Exception:  # noqa: BLE001
                pass
        ok("upload result carries job_id")
    except Exception as e:  # noqa: BLE001
        fail("upload result carries job_id", repr(e)[:300])

    # examples
    valid_dir, invalid_dir = ROOT / "docs/examples/valid", ROOT / "docs/examples/invalid"
    for p in sorted(valid_dir.glob("*.json")):
        try:
            c.ExtractedInvoice.model_validate(json.loads(p.read_text()))
            ok(f"example valid: {p.name}")
        except Exception as e:  # noqa: BLE001
            fail(f"example valid: {p.name}", str(e)[:300])
    expected_error = {  # file -> substring that must appear in the validation error
        "bad_date.json": "invoice_date",
        "bad_currency.json": "currency",
        "unknown_field.json": "hallucinated",
        "non_numeric_total.json": "total",
    }
    for p in sorted(invalid_dir.glob("*.json")):
        want = expected_error.get(p.name)
        if want is None:
            fail(f"example invalid: {p.name}", "not listed in expected_error in check_contracts.py")
            continue
        try:
            c.ExtractedInvoice.model_validate(json.loads(p.read_text()))
            fail(f"example invalid: {p.name}", "was accepted but must be rejected")
        except Exception as e:  # noqa: BLE001
            ok(f"example invalid: {p.name}") if want in str(e) else fail(
                f"example invalid: {p.name}", f"rejected, but error lacks '{want}': {str(e)[:200]}"
            )
    for missing in set(expected_error) - {p.name for p in invalid_dir.glob("*.json")}:
        fail(f"example invalid: {missing}", "file missing")
    return c


# ------------------------------------------------------------------ 2. state machine
def check_state_machine(c):
    if c is None:
        return
    legal = {(a, b) for a, bs in c.ALLOWED_TRANSITIONS.items() for b in bs}
    errs = []
    for a in c.JobStatus:
        for b in c.JobStatus:
            try:
                c.assert_transition(a, b)
                raised = False
            except c.InvalidTransition:
                raised = True
            if (a, b) in legal and raised:
                errs.append(f"legal {a.value}->{b.value} raised")
            if (a, b) not in legal and not raised:
                errs.append(f"illegal {a.value}->{b.value} allowed")
    if set(c.ALLOWED_TRANSITIONS) != set(c.JobStatus):
        errs.append("ALLOWED_TRANSITIONS does not cover every JobStatus")
    # terminal sanity: succeeded has no exits; failed can only be retried
    if c.ALLOWED_TRANSITIONS[c.JobStatus.SUCCEEDED]:
        errs.append("succeeded must be terminal")
    fail("job state machine", "; ".join(errs)) if errs else ok("job state machine (16 pairs)")
    for proto in ("Processor", "Extractor", "Validator", "JobQueue"):
        ok(f"interface {proto}") if hasattr(c, proto) else fail(f"interface {proto}", "missing in contracts.py")
    q = getattr(c, "JobQueue", None)
    need = [m for m in ("enqueue", "claim", "heartbeat", "complete", "fail", "retry", "reap_expired") if not hasattr(q, m)]
    fail("JobQueue lease methods", f"missing {need}") if need else ok("JobQueue has heartbeat + reap_expired")
    lease, beat = getattr(c, "JOB_LEASE_SECONDS", 0), getattr(c, "JOB_HEARTBEAT_SECONDS", 0)
    fail("lease > heartbeat", f"lease={lease} heartbeat={beat}") if not (beat > 0 and lease >= 3 * beat) else ok(
        f"lease {lease}s >= 3x heartbeat {beat}s")


# ------------------------------------------------------------------ 3. validation rules
def load_rules():
    return yaml.safe_load((ROOT / "docs/validation_rules.yaml").read_text())


def check_rules(c, through: int | None, strict: bool):
    data = load_rules()
    errs, ids = [], []
    sev = {"info", "warning", "error"}
    for r in data["rules"]:
        for k in ("id", "name", "severity", "review", "check"):
            if k not in r:
                errs.append(f"{r.get('id', '?')} missing {k}")
        if not re.fullmatch(r"V\d{3}", str(r.get("id", ""))):
            errs.append(f"bad id {r.get('id')}")
        if r.get("severity") not in sev:
            errs.append(f"{r.get('id')} bad severity")
        if not isinstance(r.get("review"), bool):
            errs.append(f"{r.get('id')} review must be bool")
        ids.append(r.get("id"))
    if len(ids) != len(set(ids)):
        errs.append("duplicate rule ids")
    tol = data.get("tolerance", {})
    if "default" not in tol:
        errs.append("tolerance.default missing")
    for k, v in tol.items():
        try:
            Decimal(str(v))
        except Exception:  # noqa: BLE001
            errs.append(f"tolerance {k} not decimal")
    cur = data.get("allowed_currencies", [])
    if not cur or len(cur) != len(set(cur)) or not all(re.fullmatch(r"[A-Z]{3}", str(x)) for x in cur):
        errs.append("allowed_currencies must be a non-empty list of unique 3-letter uppercase codes")
    for p in (ROOT / "docs/examples/valid").glob("*.json"):
        code = (json.loads(p.read_text()).get("currency") or "").upper()
        if code and code not in cur:
            errs.append(f"{p.name}: currency {code} not in allowed_currencies")
    fail("validation_rules.yaml", "; ".join(errs)) if errs else ok(f"validation_rules.yaml ({len(ids)} rules, {len(cur)} currencies)")

    tests_file = ROOT / "tests/unit/test_validation_rules.py"
    text = tests_file.read_text() if tests_file.exists() else ""
    missing = [f"test_{i}_{k}" for i in ids for k in ("pass", "fail") if f"def test_{i}_{k}" not in text]
    due = strict or (through is not None and through >= 4)
    if missing:
        (fail if due else pend)("rule tests (pass+fail per rule)", f"{len(missing)} missing, e.g. {missing[:2]}")
    else:
        ok("rule tests (pass+fail per rule)")


# ------------------------------------------------------------------ 4. routes
def task_ids() -> list[str]:
    text = (ROOT / "TASK.md").read_text()
    return re.findall(r"^\| ((?:R|D|NF|SC)\d+) \|", text, flags=re.M)


def check_routes(c, through: int | None, strict: bool):
    data = yaml.safe_load((ROOT / "docs/api_routes.yaml").read_text())
    ids = set(task_ids())
    errs, seen = [], set()
    for r in data["routes"]:
        key = (r["method"], r["path"])
        if not re.fullmatch(r"S[0-7]", str(r.get("slice", ""))):
            errs.append(f"{key} needs slice: S0..S7")
        if key in seen:
            errs.append(f"duplicate route {key}")
        seen.add(key)
        for field in ("response", "request"):
            v = r.get(field)
            if isinstance(v, str) and re.fullmatch(r"[A-Z]\w+", v) and c is not None and not hasattr(c, v):
                errs.append(f"{key} {field} model '{v}' not in contracts.py")
        for q in r.get("reqs", []):
            if q not in ids:
                errs.append(f"{key} cites unknown requirement {q}")
    fail("api_routes.yaml", "; ".join(errs)) if errs else ok(f"api_routes.yaml ({len(data['routes'])} routes)")

    main = ROOT / "backend/app/main.py"
    if not main.exists():
        pend("FastAPI serves documented routes", "backend/app/main.py not built yet")
        return
    try:
        from app.main import app  # type: ignore

        served = {(m, r.path) for r in app.routes if hasattr(r, "methods") for m in r.methods if m not in ("HEAD", "OPTIONS")}
        limit = 99 if strict else (through if through is not None else -1)
        documented = {(r["method"], r["path"]) for r in data["routes"]}
        due = {(r["method"], r["path"]) for r in data["routes"] if slice_num(r["slice"]) <= limit}
        missing = due - served
        undocumented = {s for s in served if s[1].startswith("/api/v1")} - documented
        not_yet = documented - due - served
        if missing or undocumented:
            fail("FastAPI serves documented routes", f"missing={sorted(missing)} undocumented={sorted(undocumented)}")
        else:
            ok("FastAPI serves documented routes (no undocumented routes)")
        if not_yet:
            pend("routes for later slices", f"{len(not_yet)} not yet served (expected)")
    except Exception as e:  # noqa: BLE001
        fail("FastAPI serves documented routes", f"could not import app: {e!r}")


# ------------------------------------------------------------------ 5. schema.sql vs contracts
def split_top_level(body: str) -> list[str]:
    parts, depth, cur = [], 0, ""
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def parse_schema(sql: str) -> dict[str, dict[str, str]]:
    sql = re.sub(r"--[^\n]*", "", sql)
    tables: dict[str, dict[str, str]] = {}
    for m in re.finditer(r"CREATE TABLE (\w+) \(", sql):
        i, depth = m.end(), 1
        while depth:
            depth += {"(": 1, ")": -1}.get(sql[i], 0)
            i += 1
        cols: dict[str, str] = {}
        for part in split_top_level(sql[m.end() : i - 1]):
            first = part.split()[0].upper()
            if first in {"UNIQUE", "PRIMARY", "FOREIGN", "CHECK", "CONSTRAINT"}:
                continue
            name, rest = part.split(None, 1)
            cols[name] = rest
        tables[m.group(1)] = cols
    return tables


def enum_values_in_check(defn: str) -> set[str] | None:
    m = re.search(r"CHECK \(\w+ IN \(([^)]*)\)\)", defn)
    return set(re.findall(r"'([^']*)'", m.group(1))) if m else None


def check_schema(c):
    if c is None:
        return None
    sql = (ROOT / "backend/db/schema.sql").read_text()
    try:
        tables = parse_schema(sql)
    except Exception as e:  # noqa: BLE001
        fail("schema.sql <-> contracts.py", f"schema.sql could not be parsed (unbalanced parentheses?): {e!r}")
        return None
    errs: list[str] = []

    def need(table: str, fields, rename: dict[str, str] | None = None):
        cols = tables.get(table)
        if cols is None:
            errs.append(f"table {table} missing")
            return
        for f in fields:
            col = (rename or {}).get(f, f)
            if col not in cols:
                errs.append(f"{table}.{col} missing (from contracts field '{f}')")

    inv_fields = [f for f in c.ExtractedInvoice.model_fields if f != "line_items"]
    sys_fields = ["id", "document_id", "status", "needs_review", "prompt_version", "created_at", "updated_at"]
    need("invoices", inv_fields + sys_fields)
    need("invoice_line_items", c.LineItem.model_fields)
    need("documents", [f for f in c.DocumentOut.model_fields if f not in ("latest_job", "invoice_ids")])
    need("processing_jobs", c.JobOut.model_fields, {"progress": "checkpoint"})
    need("validation_issues", c.ValidationIssueOut.model_fields)
    need("invoice_corrections", c.CorrectionOut.model_fields)
    need("document_pages", ["page_number", "text", "sheet_name", "row_start", "row_end", "warnings"])
    need("processing_events", ["document_id", "job_id", "event", "detail", "at"])

    enum_map = {
        ("documents", "file_type"): c.FileType,
        ("documents", "status"): c.DocumentStatus,
        ("processing_jobs", "status"): c.JobStatus,
        ("invoices", "status"): c.InvoiceStatus,
        ("validation_issues", "severity"): c.Severity,
        ("document_pages", "method"): c.ExtractionMethod,
    }
    for (t, col), enum in enum_map.items():
        defn = tables.get(t, {}).get(col, "")
        got, want = enum_values_in_check(defn), {e.value for e in enum}
        if got != want:
            errs.append(f"{t}.{col} CHECK {sorted(got) if got else None} != enum {sorted(want)}")

    for t, col in [("invoices", m) for m in ("subtotal", "tax", "total")] + [
        ("invoice_line_items", m) for m in ("quantity", "unit_price", "amount")
    ]:
        if not tables.get(t, {}).get(col, "").upper().startswith("NUMERIC"):
            errs.append(f"{t}.{col} must be NUMERIC")
    stripped = re.sub(r"--[^\n]*", "", sql)
    if re.search(r"\b(FLOAT|REAL|DOUBLE PRECISION|MONEY)\b", stripped, flags=re.I):
        errs.append("float/real/money type found in schema")

    fail("schema.sql <-> contracts.py", "; ".join(errs)) if errs else ok("schema.sql <-> contracts.py")
    return tables


def check_db(url: str, tables):
    """Creates a uniquely named throwaway database, applies schema.sql, compares columns, drops ONLY what it created."""
    import uuid

    try:
        import psycopg
        from psycopg.conninfo import make_conninfo
    except ImportError:
        fail("--db apply schema", "pip install 'psycopg[binary]'")
        return
    name = f"contract_check_{uuid.uuid4().hex[:8]}"
    admin, created = None, False
    try:
        admin = psycopg.connect(url, autocommit=True)
        admin.execute(f"CREATE DATABASE {name}")  # fails if it somehow exists; never pre-drops anything
        created = True
        with psycopg.connect(make_conninfo(url, dbname=name), autocommit=True) as conn:
            conn.execute((ROOT / "backend/db/schema.sql").read_text())
            live: dict[str, set[str]] = {}
            for t, col in conn.execute(
                "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema='public'"
            ):
                live.setdefault(t, set()).add(col)
        errs = [f"{t}: parser/DB column mismatch {set(cols) ^ live.get(t, set())}"
                for t, cols in (tables or {}).items() if set(cols) != live.get(t, set())]
        fail("--db apply schema", "; ".join(errs)) if errs else ok("--db apply schema.sql and columns match")
    except Exception as e:  # noqa: BLE001
        fail("--db apply schema", repr(e)[:400])
    finally:
        if admin is not None:
            if created:
                try:
                    admin.execute(f"DROP DATABASE IF EXISTS {name}")
                except Exception:  # noqa: BLE001
                    print(f"WARNING: could not drop temp database {name}; drop it manually", file=sys.stderr)
            admin.close()


# ------------------------------------------------------------------ 6. traceability
def check_traceability(through: int | None, strict: bool):
    tr = yaml.safe_load((ROOT / "docs/traceability.yaml").read_text())
    ids = task_ids()
    reqs, slices = tr["requirements"], tr["slices"]
    errs = []
    if len(ids) != len(set(ids)):
        errs.append("duplicate IDs in TASK.md")
    errs += [f"{i} in TASK.md but not in traceability.yaml" for i in ids if i not in reqs]
    errs += [f"{i} in traceability.yaml but not in TASK.md" for i in reqs if i not in ids]
    for i, r in reqs.items():
        for s in r.get("slices", []):
            if s not in slices:
                errs.append(f"{i} cites unknown slice {s}")
        if not r.get("slices"):
            errs.append(f"{i} has no slice")
        if not (r.get("tests") or r.get("artifacts")):
            errs.append(f"{i} has no tests or artifacts")
    fail("traceability (every requirement -> slice -> proof)", "; ".join(errs)) if errs else ok(
        f"traceability: {len(ids)} requirements all mapped"
    )

    limit = 99 if strict else through
    due_missing, pending_missing = [], []
    for i, r in reqs.items():
        last = max((slice_num(s) for s in r.get("slices", [])), default=0)
        for p in r.get("tests", []) + r.get("artifacts", []):
            if not (ROOT / p).exists():
                (due_missing if limit is not None and last <= limit else pending_missing).append(f"{i}:{p}")
    for sid, s in slices.items():
        if not (ROOT / s["spec"]).exists():
            (due_missing if limit is not None and slice_num(sid) <= limit else pending_missing).append(f"{sid}:{s['spec']}")
    if due_missing:
        fail("proof exists for due slices", f"{len(due_missing)} missing, e.g. {due_missing[:3]}")
    elif limit is not None:
        ok(f"proof exists for slices through S{limit}" if not strict else "proof exists for all requirements")
    if pending_missing:
        pend("proof for later slices", f"{len(pending_missing)} files not yet created (expected)")


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--through", help="slice id, e.g. S2: require proof for slices up to it")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--db", help="Postgres admin URL; applies schema.sql to a throwaway database")
    a = ap.parse_args()
    through = slice_num(a.through) if a.through else None

    c = check_models()
    check_state_machine(c)
    check_rules(c, through, a.strict)
    check_routes(c, through, a.strict)
    tables = check_schema(c)
    if a.db:
        check_db(a.db, tables)
    check_traceability(through, a.strict)

    width = max(len(n) for _, n, _ in results)
    for st, n, d in results:
        print(f"[{st}] {n.ljust(width)}  {d}".rstrip())
    f = sum(1 for s, *_ in results if s == "FAIL")
    p = sum(1 for s, *_ in results if s == "PEND")
    print(f"\n{len(results) - f - p} passed, {f} failed, {p} pending")
    return 1 if f else 0


if __name__ == "__main__":
    sys.exit(main())
