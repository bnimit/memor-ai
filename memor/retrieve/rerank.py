"""Re-order recall's candidates by reading each one against the question.

Vector and keyword search score a memory without ever seeing the question next
to it. A cross-encoder reads the two together, which ranks better and costs
about a second, so it serves searches the model asks for (``memor_recall``) and
never the per-prompt hook.

It needs the ``rerank`` extra; without it, or if anything goes wrong, recall
keeps the order it had.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading

#: 23 MB. On 120 held-out LongMemEval questions, recall at its own cut-offs and
#: k=5 found every session needed 87% of the time with it and 80% without, and
#: had an answering message in the first three 83% against 76% (paired sign
#: tests: p=0.02 and p=0.05). mxbai-rerank-xsmall-v1 was no better at the
#: message level (88%, 84%) for three times the time and four times the size.
MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
#: Pinned, so results cannot change under a user and what is run is known.
REVISION = "a09144355adeed5f58c8ed011d209bf8ee5a1fec"
MODEL_FILE = "onnx/model_quantized.onnx"
#: How many of recall's candidates are read. Cost grows with it.
CANDIDATES = 30
#: How much of each. The part nearest the question is chosen by ``excerpt``.
_READ_CHARS = 1000
_MAX_TOKENS = 512
_BATCH = 8

_lock = threading.Lock()
_model = None


def available() -> bool:
    """Whether the extra is installed and not switched off."""
    if os.environ.get("MEMOR_RERANK", "1").lower() in ("0", "false", "no", "off"):
        return False
    return all(importlib.util.find_spec(m) for m in ("onnxruntime", "tokenizers"))


class CrossEncoder:
    def __init__(self) -> None:
        import onnxruntime
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        options.log_severity_level = 3
        self._session = onnxruntime.InferenceSession(
            hf_hub_download(MODEL, MODEL_FILE, revision=REVISION), options,
            providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._tokenizer = Tokenizer.from_file(
            hf_hub_download(MODEL, "tokenizer.json", revision=REVISION))
        self._tokenizer.enable_truncation(_MAX_TOKENS, strategy="longest_first")
        self._tokenizer.enable_padding()

    def score(self, query: str, texts: list[str]) -> list[float]:
        import numpy as np

        scores = [0.0] * len(texts)
        # Alike lengths together, so little of a batch is padding.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        for at in range(0, len(order), _BATCH):
            batch = order[at:at + _BATCH]
            encoded = self._tokenizer.encode_batch([(query, texts[i] or " ") for i in batch])
            feed = {"input_ids": [e.ids for e in encoded],
                    "attention_mask": [e.attention_mask for e in encoded],
                    "token_type_ids": [e.type_ids for e in encoded]}
            out = self._session.run(None, {
                k: np.array(v, dtype=np.int64) for k, v in feed.items() if k in self._inputs})
            for i, value in zip(batch, out[0].reshape(len(batch), -1)[:, 0]):
                scores[i] = float(value)
        return scores


def load() -> CrossEncoder:
    """The model, downloaded on first use and kept for the process."""
    global _model
    with _lock:
        if _model is None:
            _model = CrossEncoder()
        return _model


def rerank(query: str, hits: list) -> list:
    """``hits`` with the best match for ``query`` first; none are dropped."""
    from memor.recall import excerpt

    if len(hits) < 2:
        return hits
    try:
        scores = load().score(query[:2000], [
            excerpt(h.artifact.text, query, _READ_CHARS) for h in hits])
    except Exception as exc:
        # To stderr: an MCP server's stdout is the protocol.
        print(f"memor: reranking skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
        return hits
    return [hit for _, hit in sorted(zip(scores, hits), key=lambda pair: -pair[0])]
