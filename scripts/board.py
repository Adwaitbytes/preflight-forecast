"""Export the public forecast board: board.json and a static page for GitHub Pages.

    uv run python scripts/board.py --store run/validator.sqlite --source "testnet netuid 123"
    uv run python scripts/board.py --store .localnet/validator.sqlite --source "localnet run" \\
        --label uid2=model --label uid3=persistence

Writes `docs/board/board.json`, `docs/board/index.html` (the same JSON embedded, so the page
also opens from disk) and the two self-hosted fonts. The store is opened read only.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from forecast.board import build_board
from forecast.store import Store

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(__file__).with_name("board_template.html")
FONTS = ROOT / "video" / "assets" / "fonts"
FONT_FILES = ("Geist-Variable.woff2", "GeistMono-Variable.woff2")


def read_only_store(path: Path) -> Store:
    """An in-memory copy of the store, so the board never writes to a live validator's file."""
    memory = Store(":memory:")
    source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        source.backup(memory.db)
    finally:
        source.close()
    return memory


def labels_from(pairs: list[str], store: Store) -> dict[str, str]:
    """`uid2=model` or `<hotkey>=model` into hotkey -> name, uids resolved at the latest round."""
    out: dict[str, str] = {}
    last = store.last_round()
    roster = {f"uid{m.uid}": m.hotkey for m in store.roster(last)} if last is not None else {}
    for pair in pairs:
        key, sep, name = pair.partition("=")
        if not sep or not name:
            raise SystemExit(f"--label {pair!r}: expected uid<N>=name or <hotkey>=name")
        out[roster.get(key, key)] = name
    return out


def render(board: dict[str, object]) -> str:
    payload = json.dumps(board, allow_nan=False, separators=(",", ":"))
    # Inside a <script> element only "</" can end it early.
    return TEMPLATE.read_text().replace("__BOARD_JSON__", payload.replace("</", "<\\/"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--store", type=Path, required=True, help="a validator's SQLite store")
    parser.add_argument("--source", required=True, help="where the store's rounds ran, shown on the page")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "board")
    parser.add_argument("--label", action="append", default=[], help="uid<N>=name or <hotkey>=name")
    args = parser.parse_args()
    if not args.store.is_file():
        parser.error(f"no store at {args.store}")

    store = read_only_store(args.store)
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    board = build_board(store, source=args.source, generated_at=generated, labels=labels_from(args.label, store))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "board.json").write_text(json.dumps(board, allow_nan=False, indent=1) + "\n")
    (args.out / "index.html").write_text(render(board))
    fonts = args.out / "fonts"
    fonts.mkdir(exist_ok=True)
    for name in FONT_FILES:
        shutil.copyfile(FONTS / name, fonts / name)
    (args.out / ".nojekyll").touch()
    consensus = board["consensus"]
    rounds = board["rounds"]
    assert isinstance(consensus, dict) and isinstance(rounds, list)
    print(
        f"board for {args.source}: consensus round {consensus['round']}, {len(consensus['rows'])} prune odds,"
        f" {len(rounds)} round hashes -> {args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
