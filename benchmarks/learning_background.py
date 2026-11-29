"""Build a fixed, label-free warm-up stream from the archived crawl."""

from __future__ import annotations

import argparse
import gzip
import json
import random
from pathlib import Path

from benchmarks.learning_dataset import ARCHIVE, HARD_SET, SEED


def build(output: Path) -> None:
    with HARD_SET.open() as source:
        hard = [json.loads(line) for line in source]
    forbidden_hosts = {page["apex"] for page in hard}
    forbidden_text = {page["text"].strip() for page in hard}
    with (ARCHIVE / "graph-nodes.jsonl").open() as source:
        candidates = [p["url_id"] for p in map(json.loads, source)
                      if p["apex"] not in forbidden_hosts and p["text_chars"] >= 40]
    sample = random.Random(SEED).sample(sorted(candidates), 2600)
    selected = set(sample)
    texts = {}
    for shard in sorted(ARCHIVE.glob("pages-*.jsonl.gz")):
        with gzip.open(shard, "rt") as source:
            for line in source:
                page = json.loads(line)
                if page["url_id"] in selected and page.get("text", "").strip() not in forbidden_text:
                    texts[page["url_id"]] = page["text"]
    ordered = [(u, texts[u]) for u in sample if u in texts][:2000]
    if len(ordered) != 2000:
        raise ValueError("insufficient independent warm-up pages")
    output.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(output, "wt") as dest:
        for url_id, text in ordered:
            print(json.dumps({"url_id": url_id, "text": text}, ensure_ascii=False), file=dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
