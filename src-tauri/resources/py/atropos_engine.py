#!/usr/bin/env python3
"""ATROPOS - noyau du moteur (V0 : parcours import -> analyse -> timeline -> export).

Dépendances : Python 3.10+, FFmpeg/ffprobe dans le PATH.
Optionnel (transcription) : pip install faster-whisper

Usage :
    python atropos_engine.py rush1.mp4 rush2.mp4 --out projet --noise-db -35 --min-silence 0.8

Produit dans le dossier de sortie :
    project.sqlite   analyses + décisions + versions
    timeline_vN.edl  export CMX3600 (import simple dans Resolve Free)
    timeline_vN.fcpxml  export XML (à tester dans Resolve Free)
Les fichiers sources ne sont jamais modifiés.
"""
import argparse, json, re, sqlite3, subprocess, sys
from fractions import Fraction
from pathlib import Path
from xml.sax.saxutils import quoteattr

# ---------- 1. Import / infos techniques ----------

def probe(path: Path) -> dict:
    if not Path(path).is_file():
        sys.exit(f"Fichier introuvable : {path}\nVérifie le nom exact (dir rushs) et l'extension.")
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"ffprobe n'a pas pu lire {path} :\n{r.stderr.strip()}")
    d = json.loads(r.stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), None)
    a = [s for s in d["streams"] if s["codec_type"] == "audio"]
    fps = Fraction(v["r_frame_rate"]) if v else Fraction(25)
    return {
        "path": str(path.resolve()), "name": path.name,
        "duration": float(d["format"]["duration"]),
        "width": v and v["width"], "height": v and v["height"],
        "fps": float(fps), "fps_frac": [fps.numerator, fps.denominator],
        "vcodec": v and v["codec_name"],
        "acodec": a[0]["codec_name"] if a else None,
        "audio_tracks": len(a), "size": int(d["format"]["size"]),
    }

# ---------- 2. Analyse audio : silences ----------

def detect_silences(path: str, noise_db: float, min_silence: float):
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af",
         f"silencedetect=noise={noise_db}dB:d={min_silence}", "-vn", "-f", "null", "-"],
        capture_output=True, text=True)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    if len(starts) > len(ends):  # silence jusqu'à la fin du fichier
        ends.append(None)
    return list(zip(starts, ends))

def transcribe(path: str, model_size="small", lang="fr"):
    """Transcription locale (faster-whisper). Retourne [] si non installé."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("  (faster-whisper absent : transcription ignorée)")
        return []
    model = WhisperModel(model_size, compute_type="int8")
    segs, _ = model.transcribe(path, language=lang, vad_filter=True)
    return [{"start": s.start, "end": s.end, "text": s.text.strip(),
             "confidence": round(2.718 ** s.avg_logprob, 3)} for s in segs]

# ---------- 3. Segments CLEAN (suggestions, jamais destructifs) ----------

def build_keep_segments(duration, silences, margin=0.15, breath_keep=0.35):
    """Inverse des silences. Chaque silence long est réduit à `breath_keep` s
    (respiration conservée) et on garde une marge autour de chaque coupe."""
    keeps, cursor = [], 0.0
    for s, e in silences:
        e = duration if e is None else e
        if e - s <= breath_keep + 2 * margin:
            continue  # trop court pour être coupé proprement
        cut_in, cut_out = s + breath_keep / 2 + margin / 2, e - breath_keep / 2 - margin / 2
        if cut_in > cursor:
            keeps.append([cursor, cut_in])
        cursor = max(cursor, cut_out)
    if cursor < duration:
        keeps.append([cursor, duration])
    return [k for k in keeps if k[1] - k[0] > 0.2]

# ---------- 4. Base SQLite ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS media(id INTEGER PRIMARY KEY, path TEXT UNIQUE, info TEXT);
CREATE TABLE IF NOT EXISTS silences(media_id INT, start REAL, end REAL, decision TEXT DEFAULT 'suggest_cut');
CREATE TABLE IF NOT EXISTS transcript(media_id INT, start REAL, end REAL, text TEXT, confidence REAL);
CREATE TABLE IF NOT EXISTS timeline_versions(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, params TEXT, clips TEXT);
"""

# ---------- 5. Export ----------

def tc(frames, fps):
    fps = round(fps)
    f = int(frames)
    return f"{f // (fps*3600):02d}:{f // (fps*60) % 60:02d}:{f // fps % 60:02d}:{f % fps:02d}"

def export_edl(clips, medias, fps, path):
    """clips = [(media_id, src_in_s, src_out_s)]. CMX3600, non drop-frame."""
    lines, rec = ["TITLE: ATROPOS", "FCM: NON-DROP FRAME", ""], 3600 * round(fps)  # démarre à 01:00:00:00
    for i, (mid, a, b) in enumerate(clips, 1):
        si, so = round(a * fps), round(b * fps)
        ri, ro = rec, rec + (so - si)
        lines += [f"{i:03d}  AX       AA/V  C        {tc(si,fps)} {tc(so,fps)} {tc(ri,fps)} {tc(ro,fps)}",
                  f"* FROM CLIP NAME: {medias[mid]['name']}", ""]
        rec = ro
    Path(path).write_text("\n".join(lines), encoding="utf-8")

def export_fcpxml(clips, medias, fps_frac, path):
    n, d = fps_frac
    fd = f"{d}/{n}s"
    t = lambda sec: f"{round(sec * n / d) * d}/{n}s"  # arrondi à l'image
    m0 = next(iter(medias.values()))
    res = [f'<format id="r0" frameDuration="{fd}" width="{m0["width"]}" height="{m0["height"]}"/>']
    for mid, m in medias.items():
        res.append(f'<asset id="a{mid}" name={quoteattr(m["name"])} start="0s" duration="{t(m["duration"])}" '
                   f'hasVideo="1" hasAudio="1" format="r0"><media-rep kind="original-media" '
                   f'src={quoteattr(Path(m["path"]).as_uri())}/></asset>')
    spine, off = [], 0.0
    for mid, a, b in clips:
        spine.append(f'<asset-clip ref="a{mid}" name={quoteattr(medias[mid]["name"])} offset="{t(off)}" '
                     f'start="{t(a)}" duration="{t(b - a)}" format="r0"/>')
        off += b - a
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n<fcpxml version="1.9">\n<resources>\n' + "\n".join(res) +
           f'\n</resources>\n<library><event name="ATROPOS"><project name="ATROPOS Hybrid">'
           f'<sequence format="r0" duration="{t(off)}" tcStart="0s" tcFormat="NDF"><spine>\n' + "\n".join(spine) +
           '\n</spine></sequence></project></event></library>\n</fcpxml>')
    Path(path).write_text(xml, encoding="utf-8")

# ---------- CLI ----------

def main():
    p = argparse.ArgumentParser(description="ATROPOS - noyau moteur")
    p.add_argument("files", nargs="+")
    p.add_argument("--out", default="atropos_project")
    p.add_argument("--noise-db", type=float, default=-35)
    p.add_argument("--min-silence", type=float, default=0.8)
    p.add_argument("--margin", type=float, default=0.15)
    p.add_argument("--transcribe", action="store_true")
    p.add_argument("--export", action="store_true", help="écrit aussi timeline_vN.edl/.fcpxml (ancien export)")
    a = p.parse_args()

    out = Path(a.out); out.mkdir(exist_ok=True)
    db = sqlite3.connect(out / "project.sqlite"); db.executescript(SCHEMA)
    medias, clips = {}, []

    for f in a.files:
        info = probe(Path(f))
        row = db.execute("SELECT id FROM media WHERE path=?", (info["path"],)).fetchone()
        if row:  # analyse déjà faite : on réutilise
            mid = row[0]
            sil = [(s, e) for s, e in db.execute("SELECT start,end FROM silences WHERE media_id=?", (mid,))]
            print(f"[cache] {info['name']}")
        else:
            mid = db.execute("INSERT INTO media(path,info) VALUES(?,?)", (info["path"], json.dumps(info))).lastrowid
            print(f"[analyse] {info['name']} ({info['duration']:.1f}s)")
            sil = detect_silences(info["path"], a.noise_db, a.min_silence)
            db.executemany("INSERT INTO silences(media_id,start,end) VALUES(?,?,?)", [(mid, s, e) for s, e in sil])
            if a.transcribe:
                db.executemany("INSERT INTO transcript VALUES(?,?,?,?,?)",
                               [(mid, t["start"], t["end"], t["text"], t["confidence"]) for t in transcribe(info["path"])])
            db.commit()
        medias[mid] = info
        clips += [(mid, s, e) for s, e in build_keep_segments(info["duration"], sil, a.margin)]

    v = db.execute("INSERT INTO timeline_versions(params,clips) VALUES(?,?)",
                   (json.dumps(vars(a)), json.dumps(clips))).lastrowid
    if a.export and clips:  # export historique de la V0 : facultatif (l'export Resolve est dans atropos_export.py)
        export_edl(clips, medias, medias[clips[0][0]]["fps"], out / f"timeline_v{v}.edl")
        export_fcpxml(clips, medias, medias[clips[0][0]]["fps_frac"], out / f"timeline_v{v}.fcpxml")
    db.commit()
    kept = sum(b - x for _, x, b in clips); total = sum(m["duration"] for m in medias.values())
    print(f"Version {v} : {kept:.1f}s conservées sur {total:.1f}s ({len(clips)} clips) -> {out}/")

if __name__ == "__main__":
    sys.exit(main())
