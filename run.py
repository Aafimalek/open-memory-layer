"""Runs everything: categorise, replay the chats, answer the probes, write `export/`."""

import argparse
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from memory_layer.export import problems, write_exports
from memory_layer.ledger import Store
from memory_layer.llm import CachedLLM, LLMError, from_env
from memory_layer.models import Reply
from memory_layer.replay import Run, replay


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"), help="folder with the brief's input files")
    parser.add_argument("--export", type=Path, default=Path("export"), help="folder for the four result files")
    parser.add_argument("--state", type=Path, default=Path(".state"), help="folder for the database and the LLM cache")
    parser.add_argument("--fresh", action="store_true", help="also drop forget markers, for a different dataset")
    parser.add_argument("--show", action="store_true", help="print every question and reply")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue]
    load_dotenv()
    try:
        model = from_env()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        model.complete("Answer with the word ok.", "Are you there?", Reply)
    except LLMError as error:
        print(f"The model is not usable, so nothing was changed. {error}", file=sys.stderr)
        return 2
    llm = CachedLLM(model, args.state / "llm_cache.db", model.cache_name)
    store = Store(args.state / "memory.db")
    if args.fresh:
        store.clear_markers()

    started = time.monotonic()
    run = replay(args.data, llm, store, show=print if args.show else lambda line: None)
    write_exports(run, args.export)
    print(summary(run, model.model, time.monotonic() - started))
    found = problems(args.export, args.data)
    for problem in found[:20]:
        print(f"problem: {problem}", file=sys.stderr)
    if llm.failures:
        print(f"problem: {llm.failures} model calls failed. Run again to fill the gaps.", file=sys.stderr)
    return 1 if found or llm.failures else 0


def summary(run: Run, model: str, seconds: float) -> str:
    stats = run.stats
    share = 100 * stats.by_llm_rows / max(stats.total, 1)
    facts = sum(len(records) for records in run.memory.values())
    biggest = max((tokens for _, tokens in run.contexts), default=0)
    return (
        f"{model}, {seconds:.0f} s\n"
        f"categories: {stats.total} rows, {share:.1f}% needed the LLM ({stats.llm_payees} payees, "
        f"{stats.llm_calls} calls, {stats.failed} without an answer)\n"
        f"memory: {facts} fact versions for {len(run.memory)} users\n"
        f"answers: {len(run.answers)} probes, {len(run.contexts)} agent calls, largest context {biggest} tokens, "
        f"{run.templates} replies used the computed wording"
    )


if __name__ == "__main__":
    sys.exit(main())
