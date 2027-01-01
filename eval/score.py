"""Scores the system on synthetic users with the hiring team's own script.

    uv run python -m eval.score --seeds 101 102 103            # the model in .env
    uv run python -m eval.score --seeds 101 102 103 --oracle   # a stand-in for a perfect model, no key

The oracle shows what the code alone gets right. The gap between the two is the model's doing.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from eval import run_eval
from eval.oracle import OracleLLM
from eval.synth import generate
from memory_layer.export import write_exports
from memory_layer.ledger import Store
from memory_layer.llm import LLM, CachedLLM, from_env
from memory_layer.replay import replay

METRICS = {
    "categories %": ("categories", "category_accuracy_pct"),
    "precision %": ("memory", "memory_precision_pct"),
    "recall %": ("memory", "memory_recall_pct"),
    "stale": ("memory", "stale_facts"),
    "leaks": ("memory", "leaks"),
    "not forgotten": ("memory", "forget_failures"),
    "conflict": ("memory", "conflict_flagged"),
    "probes %": ("probes", "probe_accuracy_pct"),
    "max context": ("context_budget", "max_context_tokens"),
}


def score(seed: int, folder: Path, llm: LLM | None = None) -> dict[str, Any]:
    """Generates one seed, runs the whole system on it, and returns the script's report."""
    generate(seed, folder)
    run = replay(folder / "data", llm or OracleLLM(folder / "oracle.json"), Store())
    write_exports(run, folder / "export")
    submission, answers = str(folder / "export"), str(folder / "answers")
    return {
        "categories": run_eval.score_categories(submission, answers),
        "memory": run_eval.score_memory(submission, answers),
        "probes": run_eval.score_probes(submission, answers),
        "context_budget": run_eval.score_context(submission),
    }


def misses(report: dict[str, Any]) -> dict[str, Any]:
    """Only what went wrong, for reading."""
    memory = {
        user: {name: value for name, value in found.items() if name not in ("matched", "expected") and value}
        for user, found in report["memory"]["per_user"].items()
    }
    short = {
        user: f"{found['matched']} of {found['expected']} facts"
        for user, found in report["memory"]["per_user"].items()
        if found["matched"] < found["expected"]
    }
    return {
        "facts missed": short,
        "memory": {user: found for user, found in memory.items() if found},
        "probes": report["probes"]["failed"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seeds", type=int, nargs="+", default=[101, 102, 103])
    parser.add_argument("--oracle", action="store_true", help="use the perfect stand-in instead of a real model")
    parser.add_argument("--out", type=Path, default=Path(".state/synth"))
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue]

    llm = None
    if not args.oracle:
        load_dotenv()
        model = from_env()
        llm = CachedLLM(model, args.out.parent / "llm_cache.db", model.cache_name)
    print("seed  " + "  ".join(METRICS))
    for seed in args.seeds:
        report = score(seed, args.out / str(seed), llm)
        cells = [str(report[part][name]).rjust(len(title)) for title, (part, name) in METRICS.items()]
        print(f"{seed:<4}  " + "  ".join(cells))
        found = misses(report)
        if any(found.values()):
            print(json.dumps(found, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
