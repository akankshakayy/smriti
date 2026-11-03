"""Download the LLM's tokenizer into data/models/tokenizers (make llm-tokenizer).

The context engine counts tokens with it, so token budgets hold exactly for the
model Ollama serves (qwen2.5:7b). Pinned to a Hugging Face commit and checked
against its SHA-256. It is only read locally; nothing is sent anywhere.
"""

import hashlib
import sys
import time
import urllib.request
from pathlib import Path

URL = (
    "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct/resolve/"
    "a09a35458c702b33eeacc393d103063234e8bc28/tokenizer.json"
)
SHA256 = "c0382117ea329cdf097041132f6d735924b697924d6f6fc3945713e96ce87539"
ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "data" / "models" / "tokenizers" / "qwen2.5" / "tokenizer.json"


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    if TARGET.exists() and sha256_of(TARGET) == SHA256:
        print(f"already installed: {TARGET}")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    partial = TARGET.with_suffix(".part")
    for attempt in range(1, 6):
        try:
            with urllib.request.urlopen(URL, timeout=60) as response:
                partial.write_bytes(response.read())
            break
        except OSError as exc:
            print(f"download failed ({exc}); retry {attempt}/5", file=sys.stderr)
            time.sleep(2 * attempt)
    else:
        return 1
    if sha256_of(partial) != SHA256:
        partial.unlink()
        print("checksum mismatch; not installed", file=sys.stderr)
        return 1
    partial.replace(TARGET)
    print(f"installed {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
