#!/usr/bin/env python
"""
Run Amy's test suites.

    python tests/run_tests.py             offline suites only (fast, no network)
    python tests/run_tests.py --network   also the ones that hit YouTube/FFmpeg
    python tests/run_tests.py --live      also start the real bot against Discord
    python tests/run_tests.py --all       everything

Offline suites need nothing but the venv, so they are safe to run anywhere. The network
and live tiers are opt-in because they are slow and depend on services being reachable.
"""
import io
import os
import subprocess
import sys
import tempfile
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

TESTS = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(TESTS)

OFFLINE = [
    "test_music.py",
    "test_voice.py",
    "test_ui.py",
    "test_queue_mgmt.py",
    "test_lyrics.py",
    "test_queue_cmds.py",
    "test_autoplay.py",
    "test_filters.py",
    "test_access.py",
    "test_voice_cmds.py",
    "test_regression.py",
    "test_security.py",
    "test_dashboard.py",
    "test_commands_audit.py",
    "test_slash.py",
    "test_websearch.py",
    "test_llm.py",
    "test_config.py",
    "test_schema.py",
    "test_logs.py",
    "test_failure_logging.py",
    "test_speech.py",
    "test_piper_worker.py",
    "test_elevenlabs.py",
    "test_mixer.py",
    "test_voicelines.py",
    "test_docs_audit.py",
]
NETWORK = [
    "test_websearch_live.py",
    "test_model_live.py",    # needs Ollama, not Discord
    "test_speech_live.py",   # needs requirements-tts.txt + speech.py download
    "test_piper_live.py",    # needs requirements-piper.txt + speech.py download-piper
    "test_resolve.py",       # yt-dlp against YouTube
    "test_search.py",        # yt-dlp search
    "test_audio_path.py",    # yt-dlp + FFmpeg decoding
    "test_scenarios.py",     # whole flows: YouTube, SoundCloud, FFmpeg, Ollama, Piper
]
LIVE = [
    "smoke_start.py",        # connects to Discord with the real token
]


def choose_interpreter(executable: str, in_venv: bool, proj: str = PROJ) -> str:
    """
    The Python to run the suites with. One started from a venv is used as is, so another venv
    (the no-TTS CI stand-in) really tests itself. A bare system Python usually lacks the
    dependencies, so it hands over to the project's .venv when there is one.
    """
    if in_venv:
        return executable
    for venv in (os.path.join(proj, ".venv", "Scripts", "python.exe"),
                 os.path.join(proj, ".venv", "bin", "python")):
        if os.path.isfile(venv):
            return venv
    return executable


def interpreter() -> str:
    return choose_interpreter(sys.executable, sys.prefix != sys.base_prefix)


def failure_lines(output: str, most: int = 20) -> list:
    lines = output.splitlines()
    failed = [i for i, line in enumerate(lines) if "FAIL" in line]
    shown = sorted({j for i in failed[:most] for j in range(i, min(i + 3, len(lines)))})
    more = [f"... and {len(failed) - most} more failed checks"] if len(failed) > most else []
    return [lines[j] for j in shown] + more


SKIPPED = 77                    # exit code a suite uses to say "could not run here"
RESULTS: dict = {}


def run(name: str, py: str) -> bool:
    t0 = time.time()
    # A fresh database per suite. The bot reads settings and restores saved queues from its
    # database, so a suite sharing the operator's amy_memory.db could rewrite their /model
    # choice - and the live smoke test could restore a real saved queue and rejoin voice.
    db_path = tempfile.mktemp(prefix="amy_test_%s_" % name.replace(".py", ""), suffix=".db")
    env = dict(os.environ, AMY_DB_PATH=db_path)
    try:
        proc = subprocess.run([py, os.path.join(TESTS, name)], cwd=PROJ,
                              capture_output=True, text=True, env=env,
                              encoding="utf-8", errors="replace")
    finally:
        for leftover in (db_path, db_path + "-journal", db_path + "-wal", db_path + "-shm"):
            try:
                os.remove(leftover)
            except OSError:
                pass
    # Exit code 77 is the conventional "skipped" code: a suite whose dependency is missing
    # (Ollama not running, say) uses it instead of exiting 0, which the runner used to
    # report as a pass even though nothing had been tested.
    status = "PASS" if proc.returncode == 0 else ("SKIP" if proc.returncode == SKIPPED else "FAIL")
    ok = status != "FAIL"
    dt = time.time() - t0
    # Show the suite's own last line - each one ends with its summary
    tail = [l for l in (proc.stdout or "").strip().splitlines() if l.strip()]
    summary = tail[-1].strip() if tail else "(no output)"
    print("  %s %-26s %6.1fs  %s" % (status, name, dt, summary if status == "SKIP" else summary[:70]))
    RESULTS[name] = status
    if status == "FAIL":
        for line in failure_lines(proc.stdout or ""):
            print("        " + line)
        print("        ... the end of its output:")
        for line in (proc.stdout or "").splitlines()[-15:]:
            print("        " + line)
        for line in (proc.stderr or "").splitlines()[-15:]:
            print("        " + line)
    return ok


def main() -> int:
    args = set(sys.argv[1:])
    selected = list(OFFLINE)
    if args & {"--network", "--all"}:
        selected += NETWORK
    if args & {"--live", "--all"}:
        selected += LIVE

    py = interpreter()
    print("interpreter:", py)
    print("running %d suite(s)" % len(selected))
    print()

    results = [(n, run(n, py)) for n in selected]
    failed = [n for n, ok in results if not ok]

    skipped = [n for n, s in RESULTS.items() if s == "SKIP"]
    passed = len(results) - len(failed) - len(skipped)

    print()
    if failed:
        print("%d of %d FAILED: %s" % (len(failed), len(results), ", ".join(failed)))
        return 1
    if skipped:
        print("%d suite(s) passed, %d SKIPPED (not tested): %s"
              % (passed, len(skipped), ", ".join(skipped)))
        return 0
    print("all %d suite(s) passed" % len(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
