import argparse
import importlib
import json
import os
import struct
import sys
import threading
import time
import traceback
from typing import Any, Callable, Optional, Sequence

HEADER = struct.Struct("<i")


def handle(synth: Callable[[str], bytes], line: bytes) -> bytes:
    try:
        text = json.loads(line)["text"]
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        pcm = synth(text) if text.strip() else b""
        return HEADER.pack(len(pcm)) + pcm
    except Exception as e:      # boundary: any failure becomes an error frame, the worker lives on
        traceback.print_exc(file=sys.stderr)
        message = type(e).__name__.encode("utf-8")
        return HEADER.pack(-len(message)) + message


def serve(synth: Callable[[str], bytes], inp: Any, out: Any) -> None:
    while True:
        line = inp.readline()
        if not line:
            return
        if not line.strip():
            continue
        try:
            out.write(handle(synth, line))
            out.flush()
        except OSError:
            return


def watch_parent(original: int, get_parent: Callable[[], int], on_gone: Callable[[], Any],
                 interval: float = 2.0) -> threading.Thread:
    def run() -> None:
        while True:
            time.sleep(interval)
            if get_parent() != original:
                on_gone()
                return

    thread = threading.Thread(target=run, name="parent-watch", daemon=True)
    thread.start()
    return thread


def load_synth(model: str, threads: int, length: float, noise: float, noise_w: float):
    piper = importlib.import_module("piper")
    ort = importlib.import_module("onnxruntime")
    with open(model + ".json", encoding="utf-8") as f:
        config = piper.PiperConfig.from_dict(json.load(f))
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(model, sess_options=options, providers=["CPUExecutionProvider"])
    voice = piper.PiperVoice(config=config, session=session)
    cfg = piper.SynthesisConfig(length_scale=length, noise_scale=noise, noise_w_scale=noise_w)

    def synth(text: str) -> bytes:
        return b"".join(chunk.audio_int16_bytes for chunk in voice.synthesize(text, cfg))

    return synth, int(config.sample_rate), int(session.get_session_options().intra_op_num_threads)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Piper worker for Amy (talks to Amy over stdin/stdout)")
    ap.add_argument("--model", required=True)
    ap.add_argument("--threads", type=int, required=True)
    ap.add_argument("--length", type=float, required=True)
    ap.add_argument("--noise", type=float, required=True)
    ap.add_argument("--noise-w", type=float, required=True)
    args = ap.parse_args(argv)
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    out = os.fdopen(protocol_fd, "wb")
    inp = sys.stdin.buffer
    if os.name != "nt":
        watch_parent(os.getppid(), os.getppid, lambda: os._exit(0))
    try:
        synth, rate, threads = load_synth(args.model, args.threads, args.length, args.noise, args.noise_w)
    except Exception:           # boundary: the traceback is for Amy's log (she reads our stderr)
        traceback.print_exc(file=sys.stderr)
        return 1
    out.write((json.dumps({"ready": True, "rate": rate, "threads": threads}) + "\n").encode("ascii"))
    out.flush()
    serve(synth, inp, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
