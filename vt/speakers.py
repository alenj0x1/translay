"""Diarización en línea: quién habla en cada frase, y su voz de referencia.

* `fbank`: banco de filtros mel tipo Kaldi (80 bandas, 25/10 ms), propio.
* `SpeakerEmbedder`: huella de voz de 256 dimensiones con WeSpeaker ResNet34
  (ONNX, CPU, ~10 ms por frase).
* `SpeakerTracker`: agrupa frases por persona de forma incremental (similitud
  coseno contra centroides) y junta, por persona, los mejores fragmentos de su
  voz original — los más largos y limpios — para clonarla en español.
"""

import numpy as np

from . import modelusage
from .audiofx import denoise, snr_estimate, trim_silence

SR = 16000


def _mel_banks(n_mels=80, n_fft=512, sr=SR, low=20.0, high=None):
    high = high or sr / 2
    mel = lambda f: 1127.0 * np.log(1 + f / 700.0)  # noqa: E731
    m_lo, m_hi = mel(low), mel(high)
    centers = np.linspace(m_lo, m_hi, n_mels + 2)
    fft_mel = mel(np.arange(n_fft // 2 + 1) * sr / n_fft)
    banks = np.zeros((n_mels, n_fft // 2 + 1))
    for i in range(n_mels):
        l, c, r = centers[i], centers[i + 1], centers[i + 2]
        up = (fft_mel - l) / (c - l)
        down = (r - fft_mel) / (r - c)
        banks[i] = np.maximum(0, np.minimum(up, down))
    return banks


_BANKS = _mel_banks()


def fbank(x: np.ndarray) -> np.ndarray:
    """Fbank Kaldi (snip_edges, hamming, preénfasis 0.97, potencia, log)."""
    x = x.astype(np.float64) * 32768.0
    win, hop, n_fft = 400, 160, 512
    if len(x) < win:
        return np.zeros((0, 80), np.float32)
    k = 1 + (len(x) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(k)[:, None]
    fr = x[idx]
    fr = fr - fr.mean(axis=1, keepdims=True)
    fr = np.concatenate([fr[:, :1] * (1 - 0.97), fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1)
    fr = fr * np.hamming(win)
    spec = np.abs(np.fft.rfft(fr, n=n_fft, axis=1)) ** 2
    feats = np.log(np.maximum(spec @ _BANKS.T, np.finfo(np.float32).eps))
    feats -= feats.mean(axis=0, keepdims=True)  # CMN
    return feats.astype(np.float32)


# Una referencia de voz larga vuelve lentísima la clonación cuando Whisper también
# ocupa la GPU (medido: 15 s → 61 s por frase; 9 s → 4 s). OmniVoice recomienda 3–10 s.
MAX_CLIP_S = 8.0


# Una referencia nunca se recorta: si el texto no coincide exactamente con el audio, el
# motor "continúa" la referencia y la voz generada arrastra las palabras sobrantes (se
# oía "and so" o "stands" en cada frase doblada). Solo se usan frases completas de hasta
# MAX_CLIP_S; una más larga (hasta MAX_FALLBACK_S) únicamente si la persona aún no tiene otra.
MAX_FALLBACK_S = 12.0


class SpeakerEmbedder:
    REPO = "onnx-community/wespeaker-voxceleb-resnet34-LM"

    def __init__(self):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download

        path = hf_hub_download(self.REPO, "onnx/model.onnx")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.sess = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])

    def embed(self, x: np.ndarray) -> np.ndarray | None:
        modelusage.mark(self.REPO)
        if len(x) < SR * 0.6:
            return None
        f = fbank(x)
        e = self.sess.run(None, {"input_features": f[None]})[0][0]
        return e / (np.linalg.norm(e) + 1e-9)


class SpeakerTracker:
    """Agrupamiento incremental. Estado serializable para persistirlo por video."""

    def __init__(self, threshold: float = 0.30, min_new_s: float = 1.6, short_new: float = 0.15,
                 max_ref_s: float = 9.0, state: dict | None = None):
        self.threshold = threshold
        self.short_new = short_new
        self.merge_th = 0.5
        self.alias: dict[int, int] = {}
        self.min_new_s = min_new_s
        self.max_ref_s = max_ref_s
        self.speakers: list[dict] = []  # {id, sum, n}
        if state:
            self.alias = {int(k): v for k, v in state.get("alias", {}).items()}
            for s in state.get("speakers", []):
                self.speakers.append({"id": s["id"], "sum": np.array(s["sum"], np.float32), "n": s["n"],
                                      "long": s.get("long", 1)})
        self.refs: dict[int, list[tuple[float, np.ndarray, str]]] = {}
        self._next = (state or {}).get("next", len(self.speakers))

    def state(self) -> dict:
        return {"speakers": [{"id": s["id"], "sum": s["sum"].round(5).tolist(), "n": s["n"],
                              "long": int(s.get("long", 0))}
                             for s in self.speakers],
                "alias": {str(k): v for k, v in self.alias.items()},
                "next": self._next}

    def assign(self, emb: np.ndarray | None, dur: float = 3.0) -> tuple[int | None, float]:
        """Devuelve (id de persona, similitud). Sin huella fiable: (None, 0).

        Las frases cortas (< `min_new_s`) dan huellas poco fiables: nunca crean
        una persona nueva salvo que no se parezcan a nadie (< `short_new`), y
        nunca modifican centroides: se asignan a la más parecida.
        Los centroides se ponderan por duración (las frases largas pesan más).
        """
        if emb is None:
            return None, 0.0
        best, sim = None, -1.0
        for s in self.speakers:
            c = s["sum"] / (np.linalg.norm(s["sum"]) + 1e-9)
            v = float(c @ emb)
            if v > sim:
                best, sim = s, v
        short = dur < self.min_new_s
        if short and best is not None and sim >= self.short_new:
            return best["id"], sim  # no toca el centroide
        if best is None or sim < (self.short_new if short else self.threshold):
            best = {"id": self._next, "sum": np.zeros_like(emb), "n": 0}
            self._next += 1
            self.speakers.append(best)
            sim = 1.0
        best["sum"] = best["sum"] + emb * min(dur, 6.0)
        best["n"] += 1
        best["long"] = int(best.get("long", 0)) + int(dur >= self.min_new_s)
        return self._merge(best)["id"], sim

    def confirmed(self) -> list[tuple[int, np.ndarray]]:
        """(id, centroide) de las personas con al menos una frase larga."""
        return [(s["id"], self._centroid(s)) for s in self.speakers if s.get("long", 0) > 0]

    def _centroid(self, s: dict) -> np.ndarray:
        return s["sum"] / (np.linalg.norm(s["sum"]) + 1e-9)

    def _merge(self, s: dict) -> dict:
        """Une `s` con otra persona si sus huellas ya son casi iguales."""
        c = self._centroid(s)
        for o in self.speakers:
            if o is not s and float(self._centroid(o) @ c) > self.merge_th:
                keep, drop = (o, s) if o["id"] < s["id"] else (s, o)
                keep["sum"] = keep["sum"] + drop["sum"]
                keep["n"] += drop["n"]
                keep["long"] = keep.get("long", 0) + drop.get("long", 0)
                self.speakers.remove(drop)
                self.alias[drop["id"]] = keep["id"]
                self.refs.setdefault(keep["id"], []).extend(self.refs.pop(drop["id"], []))
                return keep
        return s

    def resolve(self, spk: int | None) -> int | None:
        while spk in self.alias:
            spk = self.alias[spk]
        return spk

    def voice_for(self, spk: int | None) -> int | None:
        """Persona cuya referencia usar: la propia, o la más parecida con referencia."""
        spk = self.resolve(spk)
        if spk is None or self.refs.get(spk):
            return spk
        me = next((s for s in self.speakers if s["id"] == spk), None)
        cands = [s for s in self.speakers if self.refs.get(s["id"])]
        if me is None or not cands:
            return None
        c = self._centroid(me)
        return max(cands, key=lambda o: float(self._centroid(o) @ c))["id"]

    def add_reference(self, spk: int, x: np.ndarray, text: str = "") -> bool:
        """Guarda el fragmento si mejora la referencia. True si la referencia cambió."""
        x = trim_silence(x, SR)
        dur = len(x) / SR
        if dur < 1.0:
            return False
        refs = self.refs.setdefault(spk, [])
        if dur > MAX_CLIP_S:  # frase larga: solo como último recurso, entera
            if refs or dur > MAX_FALLBACK_S:
                return False
        else:  # una frase de largo normal reemplaza a la de último recurso
            refs[:] = [r for r in refs if len(r[1]) / SR <= MAX_CLIP_S]
        score = min(dur, 6.0) * float(np.clip(snr_estimate(x, SR) / 30.0, 0.2, 1.0))
        total = sum(len(r[1]) for r in refs) / SR
        # con la referencia ya completa solo se cambia por un fragmento claramente
        # mejor: cada cambio obliga al motor a recalcular la voz (1–2 s de GPU)
        # (con 0,75 la referencia caía por debajo al sacar el fragmento sobrante y volvía a cambiar: 203 versiones
        # en un video; desde la mitad del tope ya se pide un fragmento claramente mejor)
        if total >= self.max_ref_s * 0.5 and score <= min(r[0] for r in refs) * 1.3:
            return False
        refs.append((score, x, text))
        refs.sort(key=lambda r: -r[0])
        while sum(len(r[1]) for r in refs) / SR > self.max_ref_s and len(refs) > 1:
            refs.pop()
        return True

    def reference(self, spk: int, clean: bool = False) -> tuple[np.ndarray, str] | None:
        """(audio de referencia, su transcripción) de la persona."""
        refs = self.refs.get(spk)
        if not refs:
            return None
        gap = np.zeros(int(SR * 0.15), np.float32)
        parts = []
        for r in refs:
            parts += [r[1], gap]
        x = np.concatenate(parts[:-1])
        text = " ".join(r[2] for r in refs if r[2])
        # la limpieza fina (DeepFilterNet) la hace el proceso de voz; la compuerta
        # propia resta identidad, por eso queda desactivada por defecto
        return (denoise(x, SR) if clean and snr_estimate(x, SR) < 25 else x), text


# ------------------------------------------------------------ segunda pasada
# Al terminar un video, las personas se vuelven a agrupar con todas las frases a la vista (tools/lab/diarize.py):
# en línea, una persona que empieza con frases cortas o una huella mezclada junta a todos en uno (Databricks: 3
# personas → 1) o inventa una de una frase (poteto: 2 → 3). Enlace promedio sobre distancia coseno, corte en
# RECLUSTER_TH (0,5-0,7 dio lo mismo en 3 de 4 videos; 0,6 juntó a dos invitados en Databricks), y los grupos con
# menos de MIN_PERSON_S de voz van al grupo grande más parecido.
RECLUSTER_TH = 0.5
MIN_PERSON_S = 20.0
# o al menos tantas frases y segundos: un entrevistador que solo pregunta («¿Y el precio?») habla poco, pero en varias
# frases; una persona de más por error suele ser una sola frase (tools/lab/diarize.py)
MIN_PERSON_N, MIN_PERSON_N_S, MIN_PERSON_SIM = 3, 8.0, 0.5


def embed_long(emb: SpeakerEmbedder, a: np.ndarray) -> np.ndarray | None:
    """Huella de una frase: las largas, como promedio de ventanas de 3 s (una sola huella mezcla más)."""
    if len(a) <= 4.5 * SR:
        return emb.embed(a)
    w = [emb.embed(a[i:i + 3 * SR]) for i in range(0, len(a) - 2 * SR, 3 * SR)]
    w = [e for e in w if e is not None]
    if not w:
        return None
    e = np.mean(w, axis=0)
    return e / (np.linalg.norm(e) + 1e-9)


def recluster(E: np.ndarray, dur: np.ndarray, th: float = RECLUSTER_TH, min_s: float = MIN_PERSON_S) -> np.ndarray:
    """Grupo de cada huella (filas normalizadas de E). Agrupamiento aglomerativo de enlace promedio."""
    n = len(E)
    if n == 0:
        return np.zeros(0, int)
    groups = [[i] for i in range(n)]
    sim = (E @ E.T).astype(np.float64)
    np.fill_diagonal(sim, -9)
    size = np.ones(n)
    alive = np.ones(n, bool)
    while alive.sum() > 1:
        m = np.where(alive[:, None] & alive[None, :], sim, -9)
        i, j = np.unravel_index(np.argmax(m), m.shape)
        if 1 - m[i, j] >= th:
            break
        sim[i, :] = (sim[i, :] * size[i] + sim[j, :] * size[j]) / (size[i] + size[j])
        sim[:, i] = sim[i, :]
        sim[i, i] = -9
        size[i] += size[j]
        groups[i] += groups[j]
        alive[j] = False
        sim[j, :] = -9
        sim[:, j] = -9
    gs = [groups[k] for k in range(n) if alive[k]]
    secs = [float(dur[g].sum()) for g in gs]
    def unit(g):
        c = E[g].mean(0)
        return c / (np.linalg.norm(c) + 1e-9)
    big = [g for g, s in zip(gs, secs) if s >= min_s] or [gs[int(np.argmax(secs))]]
    # pocas frases, pero una voz claramente distinta de todas las grandes: también es una persona (el entrevistador
    # de CES: 0,04 de parecido; los pedazos sueltos de una misma persona se le parecen 0,65 a 0,76)
    for g, s in zip(gs, secs):
        if g not in big and len(g) >= MIN_PERSON_N and s >= MIN_PERSON_N_S and \
                max(float(unit(g) @ unit(b)) for b in big) < MIN_PERSON_SIM:
            big.append(g)
    big.sort(key=lambda g: min(g))  # la primera persona en hablar queda primero
    cents = [E[g].mean(0) / (np.linalg.norm(E[g].mean(0)) + 1e-9) for g in big]
    lab = np.zeros(n, int)
    for k, g in enumerate(big):
        lab[g] = k
    for g in gs:
        if g not in big:
            for i in g:
                lab[i] = int(np.argmax([float(c @ E[i]) for c in cents]))
    return lab


def pick_reference(clips: list[tuple[np.ndarray, str, np.ndarray | None]], centroid: np.ndarray,
                   max_s: float = 9.0) -> tuple[list[tuple[float, np.ndarray, str]], float]:
    """La referencia fija de una persona, elegida con todo el video a la vista: frases completas de 3-8 s (el
    texto coincide exacto con el audio), las más limpias y más parecidas a su huella promedio, hasta ~max_s.
    clips: (audio, texto, huella). Devuelve (fragmentos como en SpeakerTracker.refs, puntaje)."""
    scored = []
    for x, text, e in clips:
        x = trim_silence(x, SR)
        d = len(x) / SR
        if d < 3.0 or d > MAX_CLIP_S or e is None or not text:
            continue
        snr = snr_estimate(x, SR)
        sim = float(e @ centroid)
        score = sim * 2 + min(snr, 35) / 35 + min(d, 6) / 6
        scored.append((score, x, text))
    scored.sort(key=lambda r: -r[0])
    out, total = [], 0.0
    for r in scored:
        if total + len(r[1]) / SR > max_s and out:
            continue
        out.append(r)
        total += len(r[1]) / SR
        if total >= max_s * 0.7:
            break
    return out, (out[0][0] if out else 0.0)
