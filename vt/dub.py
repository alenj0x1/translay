"""Doblaje: voz en español con la voz de cada persona del video.

Por frase:
  1. huella de voz → persona (SpeakerTracker); su audio mejora su referencia
  2. TTS clonando la referencia de esa persona (o la más parecida)
  3. a su ritmo natural; si no cabe hasta la frase siguiente, algo más rápido y luego WSOLA (hasta ×1.25)
  4. sonoridad igualada a la voz original
  5. WAV en data/audio/<video>/<frase>.wav — al repetir, suena sincronizado

Las referencias se guardan en <biblioteca>/voices/<video>/ para reabrir el video y
seguir con las mismas voces (la carpeta sale de la transcripción: <biblioteca>/transcripts/).
"""

import re
import threading
from pathlib import Path

import numpy as np

from . import clean, jsonio
from .jsonio import write_json
from .audiofx import active_rms_db, fade, match_loudness, read_wav, time_stretch, trim_silence, trim_tail, write_wav
from .speakers import SR, SpeakerEmbedder, SpeakerTracker

# cuánto puede acelerar el motor una frase que no cabe (más rápido se nota apurado; lo que sigue faltando lo
# comprime WSOLA hasta Dubber.max_rate). Las que no caben a ritmo natural las acorta vt/fit.py al terminar el video.
MAX_SPEEDUP = 1.15


def speakable(text: str) -> str:
    """El texto como se dice: sin marcas de formato (el modelo a veces escribe *prompt* o `código`: la voz leía los
    asteriscos o se trababa) y con las cifras pegadas a letras separadas («Llama2» → «Llama 2»)."""
    t = re.sub(r"(?<=\w)_(?=\w)", " ", text)  # snake_case se dice «snake case»
    t = re.sub(r"[*_`]+", "", t)
    t = re.sub(r"(?<=[A-Za-zÁÉÍÓÚáéíóúñ])(?=\d)", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class VideoVoices:
    """Personas y referencias de un video, persistidas en disco."""

    def __init__(self, root: Path, vid: str, state: dict | None):
        self.dir = root / vid
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tracker = SpeakerTracker(state=state)
        self.short: list[tuple[int, np.ndarray]] = []
        self.meta_path = self.dir / "voices.json"
        self.meta: dict[str, dict] = {}
        # dañado y sin copia buena: queda aparte y las voces se vuelven a elegir (vt/jsonio.py)
        # tomado por otro programa: Unreadable (la voz de este video espera) en vez de elegir voces nuevas encima
        self.meta = clean.voices(jsonio.load_or_fail(self.meta_path, {}, check=lambda d: isinstance(d, dict))[0])
        if self.meta:
            for k, v in self.meta.items():
                wav = jsonio.inside(self.dir, v["file"])
                if wav and wav.exists():  # la referencia guardada vuelve como un solo fragmento
                    try:
                        x, _ = read_wav(wav)
                    except Exception as e:  # noqa: BLE001  dañado: esa persona vuelve a elegir su voz al oírla
                        print(f"[voz] {vid}: {wav.name} no se pudo leer ({type(e).__name__})", flush=True)
                        continue
                    self.tracker.refs[self.tracker.resolve(int(k))] = [(v.get("score", 3.0), x, v.get("text", ""))]

    def add(self, spk: int, audio: np.ndarray, text: str) -> bool:
        if not self.tracker.add_reference(spk, audio, text):
            return False
        self.save_reference(spk)
        return True

    def save_reference(self, spk: int) -> str:
        """Escribe la referencia actual de la persona en un archivo nuevo (el motor no reutiliza la voz vieja)."""
        spk = int(spk)  # va en el nombre del archivo, y las personas fusionadas vienen de la transcripción
        x, ref_text = self.tracker.reference(spk)
        version = int(self.meta.get(str(spk), {}).get("version", 0)) + 1
        name = f"spk{spk}_v{version}.wav"  # nombre nuevo: el motor no reutiliza la voz vieja
        write_wav(self.dir / name, x, SR)
        # la versión anterior se conserva: el proceso de voz puede estar leyéndola ahora mismo
        keep = {name, f"spk{spk}_v{version - 1}.wav"}
        for old in self.dir.glob(f"spk{spk}_v*.wav"):
            if old.name not in keep:
                try:
                    old.unlink(missing_ok=True)
                except OSError:  # en uso (Windows): se borra en la próxima versión
                    pass
        self.meta[str(spk)] = {"file": name, "version": version, "text": ref_text,
                               "score": float(max(r[0] for r in self.tracker.refs[spk]))}
        write_json(self.meta_path, self.meta)
        return name

    def ref_for(self, spk: int | None) -> tuple[str | None, str | None]:
        v = self.tracker.voice_for(spk)
        m = self.meta.get(str(v)) if v is not None else None
        if not m and v is not None:  # personas fusionadas: la referencia puede estar bajo el id absorbido
            m = next((x for k, x in self.meta.items() if k.isdigit() and self.tracker.voice_for(int(k)) == v), None)
        wav = jsonio.inside(self.dir, m["file"]) if m else None
        if not wav:
            return None, None
        return str(wav), m["text"]


class Dubber:
    def __init__(self, tts, data_root: Path, max_rate: float = 1.25):
        self.tts = tts
        self.embedder = SpeakerEmbedder()
        self.audio_root = data_root / "audio"
        self.voice_root = data_root / "voices"
        self.max_rate = max_rate
        # una persona que habla lento: a la frase que le sobra tiempo se le pide hasta un 45 % más (sin pasar de lo que
        # la persona habla). En las 40 frases con más silencio de dos videos, la voz original sin doblar bajó de 35 % a
        # 19 % y la naturalidad no bajó (UTMOS 2,97 → 3,08; Whisper sin palabras de más; tools/lab/follow_pauses.py)
        self.max_slowdown = 1.45
        # parámetros de la voz (los perfiles de rendimiento bajan los pasos en equipos chicos)
        self.tts_params = {"num_step": 16}
        self.timing = "natural"  # "fixed": la duración de la frase original (la política anterior, para el lab)
        self._videos: dict[str, VideoVoices] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _root(tr) -> Path:
        """Carpeta de la biblioteca del video (la de su transcripción)."""
        return Path(tr.path).parent.parent

    def voices(self, tr) -> VideoVoices:
        vid = tr.data["id"]
        if vid not in self._videos:
            self._videos[vid] = VideoVoices(self._root(tr) / "voices", vid, tr.data.get("speakers"))
        return self._videos[vid]

    def forget(self, vid: str):
        """El video cambió de biblioteca (sus voces están en otra carpeta)."""
        self._videos.pop(vid, None)

    def _person(self, tr, pid: str) -> tuple[str | None, str | None]:
        """Voz de una persona guardada en la biblioteca (vt/vaults.py)."""
        d = self._root(tr) / "people"
        try:
            items = jsonio.parse((d / "people.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        p = next((x for x in items if x.get("id") == pid), None)
        f = jsonio.inside(d, p.get("file")) if p else None
        return (str(f), p.get("text", "")) if f and f.exists() else (None, None)

    def identify(self, tr, seg: dict, audio: np.ndarray | None) -> int | None:
        """Asigna persona a la frase (CPU, ~10 ms) y mejora su referencia."""
        with self._lock:
            vv = self.voices(tr)
            if audio is None:
                return seg.get("speaker")
            dur = seg["end"] - seg["start"]
            emb = self.embedder.embed(audio)
            spk, _ = vv.tracker.assign(emb, dur)
            if emb is not None and dur < vv.tracker.min_new_s:
                vv.short.append((seg["id"], emb))  # se revisa cuando las huellas maduren
                vv.short = vv.short[-40:]
            if spk is None:  # demasiado corta para una huella: misma persona que antes
                prev = [x for x in tr.segments if x["start"] < seg["start"] and x.get("speaker") is not None]
                return prev[-1]["speaker"] if prev else None
            if spk is not None and dur >= vv.tracker.min_new_s and not tr.data.get("people_pass"):
                vv.add(spk, audio, seg["text"])  # tras la pasada final (vt/finish.py) la voz de cada persona queda fija
            tr.data["speakers"] = vv.tracker.state()
            return vv.tracker.resolve(spk)

    def relabel(self, tr) -> list[dict]:
        """Revisa las frases cortas recientes contra las huellas actuales.

        Una persona que empieza con frases cortas ("Good evening.") queda asignada
        a otra hasta que dice algo largo; entonces sus frases cortas se corrigen.
        Devuelve las frases que cambiaron de persona (hay que volver a doblarlas)."""
        with self._lock:
            vv = self.voices(tr)
            tk = vv.tracker
            cents = tk.confirmed()  # las personas solo con frases cortas son provisionales
            if not cents or not vv.short:
                return []
            by_id = {x["id"]: x for x in tr.segments}
            changed = []
            for sid, e in vv.short:
                seg = by_id.get(sid)
                if seg is None:
                    continue
                sims = sorted(((float(c @ e), i) for i, c in cents), reverse=True)
                best, cur = sims[0][1], tk.resolve(seg.get("speaker"))
                cur_sim = next((v for v, i in sims if i == cur), -1.0)
                if best != cur and sims[0][0] - cur_sim > 0.08:
                    seg["speaker"] = best
                    changed.append(seg)
            return changed

    def slot(self, tr, seg: dict) -> float:
        """Espacio disponible: hasta el inicio de la frase siguiente (si ya existe)."""
        nxt = min((x["start"] for x in tr.segments if x["start"] > seg["start"] + 0.05), default=None)
        if nxt is not None:
            return max(0.4, nxt - seg["start"] - 0.08)
        return (seg["end"] - seg["start"]) + 0.3

    def target_duration(self, seg: dict, slot: float) -> float:
        """Política anterior (timing="fixed", solo para comparar en tools/lab/timed_dub.py): la duración de la
        frase original (+5 %), sin pasar de ~20 caracteres/s y sin salirse del espacio disponible."""
        text = seg.get("translation") or ""
        base = (seg["end"] - seg["start"]) * 1.05
        need = len(text) / 20.0
        return round(float(np.clip(max(base, need), 0.5, max(slot, 0.5))), 2)

    def max_duration(self, slot: float) -> float:
        """Tope que se le da al motor: el espacio hasta la frase siguiente. A su ritmo natural, si cabe; si no, habla
        más rápido hasta MAX_SPEEDUP y lo que falte lo comprime WSOLA (hasta max_rate)."""
        return round(max(slot, 0.4), 2)

    def synthesize(self, tr, seg: dict, orig_db: float | None = None, slot: float | None = None,
                   ref_override: tuple[str, str] | None = None, name_suffix: str = "") -> dict | None:
        """Genera el audio de la frase en el idioma de destino. Devuelve la info para guardar, con el texto que dijo: si la
        frase cambió mientras tanto, no coincide con el suyo y se vuelve a doblar.
        ref_override: (wav, texto) que reemplaza la referencia de la persona (p. ej. la misma frase original, para
        llevar su entonación; tools/lab/dub_quality.py lo mide). name_suffix: otro archivo para la misma frase (las tomas
        del editor de frases, «.t1», «.t2»…), sin pisar la voz que suena."""
        text = seg.get("translation")
        if not text:
            return None
        vv = self.voices(tr)
        spk, target = seg.get("speaker"), tr.target  # como el texto: pueden cambiar mientras se genera
        chosen = (tr.data.get("voice_map") or {}).get(str(spk))  # «Personas»: usar la voz de otra persona
        ref = None
        if isinstance(chosen, str) and chosen.startswith("p:"):  # una persona guardada en la biblioteca
            ref, ref_text = self._person(tr, chosen[2:])
        if ref_override:
            ref, ref_text = ref_override
        if ref is None:
            ref, ref_text = vv.ref_for(int(chosen) if chosen not in (None, "") and str(chosen).isdigit() else spk)
        slot = slot or self.slot(tr, seg)
        timing = {}
        if self.timing == "fixed":
            timing["duration"] = self.target_duration(seg, slot)
        elif self.tts.engine == "omnivoice":
            timing = {"max_duration": self.max_duration(slot), "max_speedup": MAX_SPEEDUP}
            if self.max_slowdown > 1:
                timing["max_slowdown"] = self.max_slowdown
                timing["speech"] = round(seg["end"] - seg["start"], 2)
        else:  # motores sin estimador de duración: el tope de antes
            timing["duration"] = self.target_duration(seg, slot)
        y, sr, gpu = self.tts.synth(speakable(text), ref=ref, ref_text=ref_text, lang=target, clean_ref="auto",
                                    **timing, **self.tts_params)
        natural = (getattr(self.tts, "last", None) or {}).get("natural")
        y = trim_tail(trim_silence(y, sr, pad_s=0.03), sr)  # y el ruido de sala que la voz clonada deja al final
        room = slot
        dur = len(y) / sr
        rate = 1.0
        if dur > room * 1.02:  # la traducción no cupo: se comprime sin cambiar el tono
            rate = min(dur / room, self.max_rate)
            y = time_stretch(y, sr, rate)
        level = float(np.clip(orig_db if orig_db is not None else -20.0, -26.0, -14.0))
        y = fade(match_loudness(y, sr, level), sr)
        out = self._root(tr) / "audio" / tr.data["id"]
        out.mkdir(parents=True, exist_ok=True)
        name = f"{int(seg['id'])}.{target}{name_suffix}.wav"  # una por idioma de destino (las de otro idioma se guardan)
        write_wav(out / name, y, sr)
        info = {"file": f"{tr.data['id']}/{name}", "dur": round(len(y) / sr, 3), "rate": round(rate, 3),
                "gpu": round(gpu, 2), "engine": self.tts.engine, "text": text, "voice": spk, "slot": round(slot, 2),
                "ref": Path(ref).name if ref else None}  # la pasada final redobla lo que se hizo con otra referencia
        if natural:  # a su ritmo habría durado esto: >1 = se aceleró para caber (vt/fit.py acorta esas frases)
            info["natural"] = natural
        return info

    @staticmethod
    def loudness(audio: np.ndarray | None) -> float | None:
        return active_rms_db(audio, SR) if audio is not None and len(audio) > SR * 0.3 else None
