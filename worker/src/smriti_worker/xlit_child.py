"""IndicXlit, Devanagari to Roman (plan 10.29), as a child process of the Indic worker.

Runs in its own Python 3.9 environment (ai4bharat-transliteration with fairseq), so it
imports nothing from Smriti. Protocol: one JSON object per line on stdin
{"words": [...], "topk": 4}, one per line on stdout {"candidates": {word: [...]}}.
The first line written is {"ready": true, "model": "..."}.
"""

import contextlib
import json
import sys

MODEL = "indicxlit-1.1.3"


def main() -> None:
    import argparse

    import torch
    from ai4bharat.transliteration import XlitEngine

    # PyTorch >= 2.6 loads checkpoints with weights_only=True: allow only the one class
    # the pinned IndicXlit checkpoint stores (its training options), nothing else.
    if hasattr(torch.serialization, "add_safe_globals"):
        torch.serialization.add_safe_globals([argparse.Namespace])

    with contextlib.redirect_stdout(sys.stderr):  # stdout carries only the protocol
        engine = XlitEngine(src_script_type="indic", beam_width=10, rescore=False)
    print(json.dumps({"ready": True, "model": MODEL}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        topk = int(request.get("topk", 4))
        out = {}
        for word in request.get("words", []):
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    got = engine.translit_word(word, lang_code="hi", topk=topk)
                cands = got.get("hi", got) if isinstance(got, dict) else got
                out[word] = [str(c) for c in cands][:topk]
            except Exception:  # noqa: BLE001 - one bad word must not stop the meeting
                out[word] = []
        print(json.dumps({"candidates": out}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
