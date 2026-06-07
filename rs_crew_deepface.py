"""
DeepFace face analysis isolated in a subprocess.

TensorFlow requires AVX CPU instructions. When those aren't available the TF
import raises SIGILL and kills the process. Running analysis in a child process
lets the main server survive: if the child crashes we return None gracefully.
"""

import json
import logging
import os
import subprocess
import sys
import textwrap

_MODELS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")

_WORKER = textwrap.dedent("""
    import sys, json, os
    os.environ['TF_CPP_MIN_LOG_LEVEL'] = '3'
    os.environ['CUDA_VISIBLE_DEVICES'] = '-1'
    url = sys.argv[1]
    try:
        import requests
        from io import BytesIO
        import numpy as np
        from PIL import Image
        from deepface import DeepFace

        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        img = Image.open(BytesIO(resp.content)).convert('RGB')
        arr = np.array(img)

        results = DeepFace.analyze(
            img_path=arr,
            actions=['age', 'gender', 'emotion', 'race'],
            enforce_detection=False,
            detector_backend='opencv',
            silent=True,
        )
        r = results[0] if isinstance(results, list) else results

        def _cap(v):
            return v.capitalize() if v else None

        def _weights(d):
            return {k: round(float(v), 2) for k, v in d.items()} if d else None

        g = (r.get('dominant_gender') or '').lower()
        gender = {'man': 'Male', 'woman': 'Female', 'male': 'Male', 'female': 'Female'}.get(g) or _cap(g)

        print(json.dumps({
            'age':             int(r['age']) if r.get('age') is not None else None,
            'gender':          gender,
            'gender_weights':  _weights(r.get('gender')),
            'emotion':         _cap(r.get('dominant_emotion')),
            'emotion_weights': _weights(r.get('emotion')),
            'race':            (r.get('dominant_race') or '').title() or None,
            'race_weights':    _weights(r.get('race')),
        }))
    except Exception:
        import traceback; traceback.print_exc(file=sys.stderr)
        print('null')
""")


class DeepFaceAnalyzer:
    """Analyze a person photo URL and return age, gender, emotion, race.

    Runs deepface in an isolated subprocess so that a TensorFlow SIGILL crash
    (missing AVX support) does not bring down the main server process.
    """

    def analyze(self, image_url: str) -> dict | None:
        if not image_url:
            return None
        try:
            env = {**os.environ, "DEEPFACE_HOME": _MODELS_DIR}
            proc = subprocess.run(
                [sys.executable, "-c", _WORKER, image_url],
                capture_output=True,
                text=True,
                timeout=120,
                env=env,
            )
            if proc.returncode not in (0,):
                logging.warning(
                    "DeepFace subprocess exited %d for %s — stderr: %s",
                    proc.returncode, image_url, proc.stderr[:300],
                )
                return None
            stdout = proc.stdout.strip()
            if not stdout or stdout == "null":
                return None
            return json.loads(stdout)
        except subprocess.TimeoutExpired:
            logging.warning("DeepFace subprocess timed out for %s", image_url)
            return None
        except Exception as exc:
            logging.warning("DeepFace subprocess error: %s", exc)
            return None
