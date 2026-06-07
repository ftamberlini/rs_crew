"""
Batch DeepFace gender + race analysis from ./data/cast_image.tsv.

Usage:
    uv run python rs_crew_gender_race.py [--workers N]

Output: crew_df_gender_race.json  (dict keyed by nconst)

Resume-safe: existing results are loaded first; already-processed nconsts are
skipped so the script can be re-run safely after interruptions.

Performance: uses NUM_WORKERS persistent deepface subprocesses (models loaded
once per worker) communicating via stdin/stdout, instead of spawning a new
subprocess per URL.
"""

import argparse
import csv
import json
import logging
import os
import queue
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)

TSV_FILE   = Path(__file__).parent / "data" / "cast_image.tsv"
OUT_FILE   = Path("crew_df_gender_race.json")
SAVE_EVERY = 200
MODELS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")

# ---------------------------------------------------------------------------
# Persistent worker — loaded once, reads URLs from stdin line by line
# ---------------------------------------------------------------------------

_WORKER = textwrap.dedent("""
    import sys, json, os
    os.environ['TF_CPP_MIN_LOG_LEVEL'] = '3'
    os.environ['CUDA_VISIBLE_DEVICES'] = '-1'

    import requests
    from io import BytesIO
    import numpy as np
    from PIL import Image
    from deepface import DeepFace

    def _weights(d):
        return {k: round(float(v), 2) for k, v in d.items()} if d else None

    sys.stdout.write('ready\\n')
    sys.stdout.flush()

    for line in sys.stdin:
        url = line.strip()
        if not url:
            continue
        try:
            resp = requests.get(url, timeout=15)
            resp.raise_for_status()
            img = Image.open(BytesIO(resp.content)).convert('RGB')
            arr = np.array(img)

            results = DeepFace.analyze(
                img_path=arr,
                actions=['gender', 'race'],
                enforce_detection=False,
                detector_backend='opencv',
                silent=True,
            )
            r = results[0] if isinstance(results, list) else results

            g = (r.get('dominant_gender') or '').lower()
            gender = {'man': 'Male', 'woman': 'Female', 'male': 'Male', 'female': 'Female'}.get(g) or g.capitalize() or None

            sys.stdout.write(json.dumps({
                'gender':         gender,
                'gender_weights': _weights(r.get('gender')),
                'race':           (r.get('dominant_race') or '').title() or None,
                'race_weights':   _weights(r.get('race')),
            }) + '\\n')
        except Exception:
            import traceback; traceback.print_exc(file=sys.stderr)
            sys.stdout.write('null\\n')
        sys.stdout.flush()
""")


class _DeepFaceProcess:
    """One persistent deepface subprocess. Not thread-safe on its own."""

    def __init__(self):
        env = {**os.environ, "DEEPFACE_HOME": MODELS_DIR}
        self._proc = subprocess.Popen(
            [sys.executable, "-c", _WORKER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,  # evita deadlock: buffer de stderr enchendo bloqueia o worker
            text=True,
            bufsize=1,
            env=env,
        )
        # wait for "ready" signal (models loaded)
        ready = self._proc.stdout.readline().strip()
        if ready != "ready":
            raise RuntimeError(f"Worker did not signal ready; got: {ready!r}")

    def analyze(self, url: str) -> dict | None:
        self._proc.stdin.write(url + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline().strip()
        if not line or line == "null":
            return None
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None

    def close(self):
        try:
            self._proc.stdin.close()
            self._proc.wait(timeout=5)
        except Exception:
            self._proc.kill()


# ---------------------------------------------------------------------------
# Data source
# ---------------------------------------------------------------------------

def _load_tsv() -> list[dict]:
    rows = []
    with TSV_FILE.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            nconst = row.get("NCONST", "").strip().strip('"')
            url    = row.get("PRIMARYIMAGEURL", "").strip().strip('"')
            if nconst and url:
                rows.append({"NCONST": nconst, "PRIMARYIMAGEURL": url})
    return rows


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

_save_lock = threading.Lock()


def _load_existing() -> dict:
    if OUT_FILE.exists():
        try:
            data = json.loads(OUT_FILE.read_text(encoding="utf-8"))
            logging.info("Loaded %d existing results from %s", len(data), OUT_FILE)
            return data
        except Exception as exc:
            logging.warning("Could not load %s: %s — starting fresh", OUT_FILE, exc)
    return {}


def _save(results: dict) -> None:
    with _save_lock:
        OUT_FILE.write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# Worker thread
# ---------------------------------------------------------------------------

def _worker_thread(
    work_queue: queue.Queue,
    results: dict,
    counters: dict,
    total: int,
    skipped: int,
):
    try:
        proc = _DeepFaceProcess()
    except Exception as exc:
        logging.error("Failed to start deepface process: %s", exc)
        return

    try:
        while True:
            try:
                nconst, url = work_queue.get(timeout=2)
            except queue.Empty:
                break

            df = proc.analyze(url)

            with _save_lock:
                if df is None:
                    counters["failures"] += 1
                    results[nconst] = {
                        "nconst": nconst,
                        "gender": None, "gender_weights": None,
                        "race":   None, "race_weights":   None,
                    }
                else:
                    results[nconst] = {
                        "nconst":         nconst,
                        "gender":         df.get("gender"),
                        "gender_weights": df.get("gender_weights"),
                        "race":           df.get("race"),
                        "race_weights":   df.get("race_weights"),
                    }
                counters["done"] += 1
                done = counters["done"]

            if done % SAVE_EVERY == 0:
                _save(results)

            elapsed  = time.monotonic() - counters["t_start"]
            avg_s    = elapsed / done if done else 0
            remaining = avg_s * (total - skipped - done)
            logging.info(
                "[%d/%d] %s  gender: %-6s  race: %-22s  eta %dh%02dm",
                skipped + done, total, nconst,
                df.get("gender") if df else "—",
                df.get("race")   if df else "—",
                int(remaining) // 3600, (int(remaining) % 3600) // 60,
            )

            work_queue.task_done()
    finally:
        proc.close()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=2,
                        help="Number of parallel deepface processes (default: 2)")
    args = parser.parse_args()

    results = _load_existing()

    logging.info("Lendo %s…", TSV_FILE)
    rows = _load_tsv()

    total   = len(rows)
    pending = [r for r in rows if r["NCONST"] not in results]
    skipped = total - len(pending)

    logging.info(
        "TSV: %d  |  já processados: %d  |  a processar: %d  |  workers: %d",
        total, skipped, len(pending), args.workers,
    )

    if not pending:
        logging.info("Nada a processar.")
        return

    work_queue = queue.Queue()
    for row in pending:
        work_queue.put((row["NCONST"], row["PRIMARYIMAGEURL"]))

    counters = {"done": 0, "failures": 0, "t_start": time.monotonic()}

    threads = [
        threading.Thread(
            target=_worker_thread,
            args=(work_queue, results, counters, total, skipped),
            daemon=True,
        )
        for _ in range(args.workers)
    ]

    logging.info("Iniciando %d worker(s) — aguardando modelos carregarem…", args.workers)
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    _save(results)

    elapsed = time.monotonic() - counters["t_start"]
    logging.info(
        "Concluído. Processados: %d  |  falhas: %d  |  total no arquivo: %d  |  tempo: %dh%02dm",
        counters["done"], counters["failures"], len(results),
        int(elapsed) // 3600, (int(elapsed) % 3600) // 60,
    )
    logging.info("Salvo em %s", OUT_FILE.resolve())


if __name__ == "__main__":
    main()
