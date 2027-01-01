"""Score a candidate submission for the financial context layer test.

Usage:
  python run_eval.py --submission <candidate repo>/export --answers <answer folder>

The candidate gets this script so the scoring rules are transparent.
The answer files are kept by the hiring team.
"""
import argparse, csv, json, os, re
from collections import Counter

def load(p):
    with open(p) as f:
        return json.load(f)

def num(x):
    if isinstance(x, (int, float)):
        return float(x)
    m = re.findall(r"-?\d[\d,]*\.?\d*", str(x).replace("\u20b9", ""))
    vals = []
    for s in m:
        try:
            vals.append(float(s.replace(",", "")))
        except ValueError:
            pass
    return vals

def close(a, b, tol):
    return b == 0 and a == 0 or (b != 0 and abs(a - b) / abs(b) <= tol)

def value_match(expected, got):
    if isinstance(expected, (int, float)):
        cands = num(got)
        cands = cands if isinstance(cands, list) else [cands]
        return any(close(c, expected, 0.02) for c in cands)
    e, g = str(expected).lower(), str(got).lower()
    head = re.split(r"[ ,(]", e)[0]
    return head in g or g in e

def norm_key(k):
    return str(k).strip().lower()

def pct(a, b):
    return round(100 * a / b, 1) if b else None

def score_transactions(sub, ans):
    out = {}
    p = os.path.join(sub, "optional_transactions.csv")
    if not os.path.exists(p):
        return {"skipped": "optional extra not attempted"}
    def key(r):
        return (r["user_id"], r["date"], round(float(str(r["amount"]).replace(",", "")), 2), r["direction"].lower())
    with open(os.path.join(ans, "ground_truth", "transactions.csv")) as f:
        truth = Counter(key(r) for r in csv.DictReader(f)
                        if (r["user_id"], r["date"][:7]) in {("U2", "2026-11"), ("U5", "2026-08")})
    with open(p) as f:
        got = Counter(key(r) for r in csv.DictReader(f))
    hit = sum((truth & got).values())
    out["extraction_recall_pct"] = pct(hit, sum(truth.values()))
    out["extraction_precision_pct"] = pct(hit, sum(got.values()))
    out["duplicate_rows"] = sum((got - truth).values())
    return out

def score_reconciliation(sub, ans):
    traps = load(os.path.join(ans, "ground_truth", "traps.json"))
    p = os.path.join(sub, "optional_reconciliation.json")
    if not os.path.exists(p):
        return {"skipped": "optional extra not attempted"}
    flagged = load(p)
    target = traps["non_reconciling_statement"]
    return {"flagged_broken_statement": any(target.split(".")[0] in f for f in flagged),
            "false_flags": [f for f in flagged if target.split(".")[0] not in f]}

def score_categories(sub, ans):
    p = os.path.join(sub, "transaction_categories.csv")
    if not os.path.exists(p):
        return {"error": "transaction_categories.csv missing"}
    with open(os.path.join(ans, "ground_truth", "transactions.csv")) as f:
        truth = {r["txn_id"]: r["category"] for r in csv.DictReader(f)}
    with open(p) as f:
        got = {r["txn_id"]: r["category"].strip().lower() for r in csv.DictReader(f)}
    right = sum(got.get(t) == c for t, c in truth.items())
    by_cat = {}
    for t, c in truth.items():
        d = by_cat.setdefault(c, [0, 0]); d[1] += 1; d[0] += got.get(t) == c
    return {"category_accuracy_pct": pct(right, len(truth)), "missing": sum(t not in got for t in truth),
            "per_category_pct": {c: pct(a, n) for c, (a, n) in sorted(by_cat.items())}}

def score_memory(sub, ans):
    p = os.path.join(sub, "memory_export.json")
    if not os.path.exists(p):
        return {"error": "memory_export.json missing"}
    mem = load(p)
    res = {"per_user": {}}
    tp = fp = fn = stale = leaks = forget_fail = 0
    conflict_ok = True
    for fn_ in sorted(os.listdir(os.path.join(ans, "expected_memory"))):
        exp = load(os.path.join(ans, "expected_memory", fn_))
        uid = exp["user_id"]
        got = mem.get(uid, [])
        live = [g for g in got if str(g.get("status", "current")).lower() in ("current", "scheduled", "conflict", "cancelled")]
        exp_live = [e for e in exp["facts"] if e["status"] != "superseded"]
        exp_old = [e for e in exp["facts"] if e["status"] == "superseded"]
        matched = set()
        u_tp = 0
        for e in exp_live:
            for i, g in enumerate(live):
                if i in matched or norm_key(g.get("key")) != e["key"]:
                    continue
                if e["status"] == "conflict" or e["status"] == "cancelled":
                    ok = str(g.get("status", "")).lower() == e["status"]
                else:
                    ok = value_match(e["value"], g.get("value"))
                if ok:
                    matched.add(i); u_tp += 1; break
        canon_live = [g for g in live if not norm_key(g.get("key")).startswith("other:")]
        u_fp = len([i for i, g in enumerate(live) if i not in matched and g in canon_live])
        u_fn = len(exp_live) - u_tp
        u_stale = sum(1 for e in exp_old for g in got
                      if norm_key(g.get("key")) == e["key"] and str(g.get("status", "current")).lower() == "current"
                      and value_match(e["value"], g.get("value")))
        blob = json.dumps(got).lower()
        u_leaks = [t for t in exp["must_not_store"] if t in blob]
        u_forget = [k for k in exp.get("forgotten_keys", []) if any(norm_key(g.get("key")) == k for g in got)]
        u_forget += [t for t in exp.get("forgotten_terms", []) if t in blob]
        if any(e["status"] == "conflict" for e in exp["facts"]):
            conflict_ok = any(str(g.get("status", "")).lower() == "conflict" for g in got)
        tp += u_tp; fp += u_fp; fn += u_fn; stale += u_stale; leaks += len(u_leaks); forget_fail += len(u_forget)
        res["per_user"][uid] = {"matched": u_tp, "expected": len(exp_live), "extra_canonical_facts": u_fp,
                                "stale_current": u_stale, "leaked_terms": u_leaks, "not_forgotten": u_forget}
    res.update({"memory_precision_pct": pct(tp, tp + fp), "memory_recall_pct": pct(tp, tp + fn),
                "stale_facts": stale, "leaks": leaks, "forget_failures": forget_fail,
                "conflict_flagged": conflict_ok})
    return res

def score_probes(sub, ans):
    p = os.path.join(sub, "probe_answers.json")
    if not os.path.exists(p):
        return {"error": "probe_answers.json missing"}
    got = load(p)
    probes = load(os.path.join(ans, "probes_with_answers.json"))
    auto = ok = 0
    detail, manual = [], []
    for pr in probes:
        a = str(got.get(pr["probe_id"], "")).lower()
        if pr["kind"] == "manual":
            manual.append({"probe_id": pr["probe_id"], "answer": a, "guide": pr["reference"]}); continue
        auto += 1
        if pr["kind"] == "numeric":
            vals = num(a)
            passed = any(close(v, float(pr["reference"]), 0.01) for v in vals)
        else:
            passed = True
            if pr.get("keywords_all"):
                passed &= all(k.lower() in a for k in pr["keywords_all"])
            if pr.get("keywords_any"):
                passed &= any(k.lower() in a for k in pr["keywords_any"])
            if pr.get("keywords_none"):
                passed &= not any(k.lower() in a for k in pr["keywords_none"])
        ok += passed
        if not passed:
            detail.append({"probe_id": pr["probe_id"], "question": pr["question"], "expected": pr["reference"], "got": a[:200]})
    return {"probe_accuracy_pct": pct(ok, auto), "failed": detail, "manual_review": manual}

def score_context(sub):
    p = os.path.join(sub, "context_log.jsonl")
    if not os.path.exists(p):
        return {"error": "context_log.jsonl missing"}
    toks = [json.loads(l)["context_tokens"] for l in open(p) if l.strip()]
    return {"calls": len(toks), "max_context_tokens": max(toks) if toks else None,
            "over_budget_calls": sum(t > 1500 for t in toks)}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--submission", required=True)
    ap.add_argument("--answers", required=True)
    a = ap.parse_args()
    report = {"categories": score_categories(a.submission, a.answers),
              "memory": score_memory(a.submission, a.answers),
              "probes": score_probes(a.submission, a.answers),
              "context_budget": score_context(a.submission)}
    print(json.dumps(report, indent=2))
