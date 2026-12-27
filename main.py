"""Publish the existing competition receipt without starting the trader."""

import os
from pathlib import Path


def publish() -> None:
    source = Path(os.getenv("MAKEFUN_BOT_DIR", Path(__file__).resolve().parent))
    destination = Path(os.getenv("MAKEFUN_OUTPUT_DIR", "/output"))
    receipt = source / "PREDICTED.json"
    destination.mkdir(parents=True, exist_ok=True)
    (destination / receipt.name).write_bytes(receipt.read_bytes())


if __name__ == "__main__":
    publish()
