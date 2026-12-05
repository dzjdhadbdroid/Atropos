#!/usr/bin/env python3
"""ATROPOS - Phase 2 : moteur Derush (à placer à côté de atropos_engine.py).

Dépendances : pip install faster-whisper silero-vad   (+ FFmpeg dans le PATH)

Flux :
  python atropos_derush.py analyze  projet            # VAD + transcription mot à mot + défauts
  python atropos_derush.py list     projet [--pending]
  python atropos_derush.py decide   projet 12 cut|keep [--comment "..."]
  python atropos_derush.py auto     projet --min-confidence 0.8   # cas sûrs uniquement
  python atropos_derush.py search   projet "mot"
  python atropos_derush.py srt      projet
  python atropos_derush.py timeline projet            # nouvelle version, EDL + FCPXML

Principe : le moteur PROPOSE (decision='pending'), l'utilisateur DÉCIDE (cut/keep).
Rien n'est supprimé sans décision, et les rushs ne sont jamais modifiés.
"""
import argparse, difflib, json, re, sqlite3, subprocess, sys, tempfile
from pathlib import Path
from atropos_engine import SCHEMA as ENGINE_SCHEMA, build_keep_segments, export_edl, export_fcpxml

FILLERS = {"euh", "heu", "hum", "hmm", "mmh", "mh", "bah", "ben", "euhh", "eh"}
SENT_END = (".", "?", "!", "…")
# Types qu'une commande `auto` a le droit de couper. Le reste exige une vérification humaine
# (erreurs orales, répétitions, phrases abandonnées, prises répétées...).
SAFE_AUTO = {"silence_excessif", "mot_de_remplissage", "bégaiement", "faux_départ"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS speech(media_id INT, start REAL, end REAL);
CREATE TABLE IF NOT EXISTS words(media_id INT, idx INT, start REAL, end REAL, word TEXT, prob REAL);
CREATE TABLE IF NOT EXISTS issues(id INTEGER PRIMARY KEY, media_id INT, type TEXT, start REAL, end REAL,
  text TEXT, confidence REAL, suggestion TEXT, reason TEXT, decision TEXT DEFAULT 'pending', comment TEXT);
"""

norm = lambda w: re.sub(r"[^\w'-]", "", w.lower()).strip("-'")
def ts(s): return f"{int(s // 3600):02d}:{int(s // 60 % 60):02d}:{s % 60:06.3f}"

# ---------- Audio, VAD, transcription ----------

def extract_audio(path, out, track=0):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", path, "-map", f"0:a:{track}", "-vn", "-ac", "1",
                    "-ar", "16000", out], check=True)

def run_vad(wav):
    from silero_vad import load_silero_vad, read_audio, get_speech_timestamps
    ts_ = get_speech_timestamps(read_audio(wav, sampling_rate=16000), load_silero_vad(),
                                sampling_rate=16000, return_seconds=True,
                                min_silence_duration_ms=300, speech_pad_ms=80)
    return [(t["start"], t["end"]) for t in ts_]

def transcribe_words(wav, size, lang, total=None):
    from faster_whisper import WhisperModel
    print(f"   chargement du modèle Whisper « {size} » (téléchargement au premier usage)...", flush=True)
    segs, _ = WhisperModel(size, compute_type="int8").transcribe(
        wav, language=lang, word_timestamps=True, condition_on_previous_text=False,
        initial_prompt="Euh, alors, hum... ben, je, je veux dire, euh, voilà.")  # incite Whisper à garder les euh
    words = []
    for s in segs:
        words += [{"start": w.start, "end": w.end, "word": w.word.strip(), "prob": w.probability} for w in (s.words or [])]
        if total:
            print(f"   transcription {min(100, int(100 * s.end / total))} %", flush=True)
    return words

# ---------- Détecteurs (chacun renvoie des dicts "issue") ----------

def issue(t, s, e, text, conf, sug, reason):
    return dict(type=t, start=s, end=e, text=text, confidence=round(conf, 2), suggestion=sug, reason=reason)

def sentences(words):
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        if nxt is None or w["word"].endswith(SENT_END) or nxt["start"] - w["end"] >= 1.0:
            out.append(cur); cur = []
    return out

def detect_pauses(words, min_pause, keep=0.35):
    """Distingue respiration (ignorée), pause naturelle (conservée), hésitation, silence excessif.
    On ne coupe que l'excédent : `keep` secondes de respiration restent."""
    res = []
    for a, b in zip(words, words[1:]):
        gap = b["start"] - a["end"]
        if gap < min_pause:
            continue
        cut = (a["end"] + keep / 2, b["start"] - keep / 2)
        after_sentence = a["word"].endswith(SENT_END)
        if gap >= 2.5:
            res.append(issue("silence_excessif", *cut, f"[{gap:.1f}s de silence]", 0.85, "cut",
                             "Silence très long, quelle que soit la position."))
        elif after_sentence and gap <= 1.5:
            res.append(issue("pause_naturelle", a["end"], b["start"], f"[pause {gap:.1f}s]", 0.6, "keep",
                             "Pause après une phrase terminée : probablement expressive."))
        else:
            res.append(issue("hésitation_longue", *cut, f"[pause {gap:.1f}s en milieu de phrase]",
                             min(0.8, 0.45 + gap / 5), "cut", "Pause au milieu d'une phrase."))
    return res

def detect_fillers(words):
    return [issue("mot_de_remplissage", w["start"], w["end"], w["word"], min(0.95, w["prob"] + 0.1),
                  "cut" if w["prob"] > 0.6 else "check", "Mot de remplissage (euh, hum...).")
            for w in words if norm(w["word"]) in FILLERS]

def detect_stutters(words):
    res = []
    for a, b in zip(words, words[1:]):
        na, nb = norm(a["word"]), norm(b["word"])
        gap = b["start"] - a["end"]
        if na and na == nb and gap < 0.6:
            res.append(issue("bégaiement", a["start"], b["start"], f"{a['word']} {b['word']}", 0.8, "cut",
                             "Mot répété consécutivement : on garde la dernière occurrence."))
        elif na and nb.startswith(na) and len(nb) >= len(na) + 2 and gap < 0.3 and (a["word"].endswith("-") or len(na) >= 2):
            res.append(issue("bégaiement", a["start"], b["start"], f"{a['word']} {b['word']}", 0.5, "check",
                             "Début de mot suivi du mot complet (faux départ possible)."))
    return res

def detect_repetitions(words):
    res = []
    for n in (3, 2):
        for i in range(len(words) - 2 * n + 1):
            x = [norm(w["word"]) for w in words[i:i + n]]
            y = [norm(w["word"]) for w in words[i + n:i + 2 * n]]
            if x == y and all(x) and len(set(x)) > 1:
                res.append(issue("répétition", words[i]["start"], words[i + n]["start"],
                                 " ".join(w["word"] for w in words[i:i + n]), 0.6, "check",
                                 "Groupe de mots répété : involontaire ou volontaire (insistance) ?"))
    return res

def detect_false_starts(words):
    res, sents = [], sentences(words)
    for s, nxt in zip(sents, sents[1:]):
        if s[-1]["word"].endswith(SENT_END):
            continue
        gap = nxt[0]["start"] - s[-1]["end"]
        text = " ".join(w["word"] for w in s)
        if gap < 2.5 and len(s) >= 2 and len(nxt) >= 2 and [norm(w["word"]) for w in s[:2]] == [norm(w["word"]) for w in nxt[:2]]:
            res.append(issue("faux_départ", s[0]["start"], nxt[0]["start"], text, 0.75, "cut",
                             "Phrase recommencée juste après : on garde la reprise."))
        elif len(s) <= 6 and gap >= 1.0:
            res.append(issue("phrase_abandonnée", s[0]["start"], s[-1]["end"], text, 0.45, "check",
                             "Phrase courte non terminée suivie d'une pause."))
    return res

def detect_retakes(db, threshold=0.85):
    """Prises répétées (même phrase redite) : toutes les occurrences sauf la dernière sont signalées."""
    db.execute("DELETE FROM issues WHERE type='prise_répétée' AND decision='pending'")
    items = []
    for (mid,) in db.execute("SELECT DISTINCT media_id FROM words ORDER BY media_id").fetchall():
        ws = [dict(start=r[0], end=r[1], word=r[2], prob=r[3]) for r in
              db.execute("SELECT start,end,word,prob FROM words WHERE media_id=? ORDER BY idx", (mid,))]
        for s in sentences(ws):
            if len(s) >= 4:
                items.append((mid, s[0]["start"], s[-1]["end"], " ".join(w["word"] for w in s),
                              " ".join(norm(w["word"]) for w in s)))
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            if a[0] == b[0] and b[1] - a[2] > 180:
                continue
            r = difflib.SequenceMatcher(None, a[4], b[4]).ratio()
            if r >= threshold:
                db.execute("INSERT INTO issues(media_id,type,start,end,text,confidence,suggestion,reason) VALUES(?,?,?,?,?,?,?,?)",
                           (a[0], "prise_répétée", a[1], a[2], a[3], round(r, 2), "check",
                            f"Redite en {ts(b[1])} (média {b[0]}). La dernière prise est souvent la meilleure, à vérifier."))
                break

# ---------- Commandes ----------

def open_db(proj):
    if not Path(proj).is_dir():
        sys.exit(f"Dossier de projet introuvable : {proj}\n"
                 f"Crée-le d'abord : python atropos_engine.py <ton_rush.mp4> --out {proj}")
    db = sqlite3.connect(Path(proj) / "project.sqlite")
    db.executescript(ENGINE_SCHEMA + SCHEMA)
    return db

def cmd_analyze(a):
    db = open_db(a.project)
    for mid, path, info in db.execute("SELECT id,path,info FROM media").fetchall():
        name = json.loads(info)["name"]
        if (json.loads(info).get("audio_tracks") or 0) == 0:
            print(f"[derush] {name} : pas de piste audio, ignoré"); continue
        if db.execute("SELECT 1 FROM words WHERE media_id=?", (mid,)).fetchone() and not a.force:
            print(f"[cache] {name}"); continue
        print(f"[derush] {name}")
        with tempfile.TemporaryDirectory() as tmp:
            wav = str(Path(tmp) / "a.wav")
            extract_audio(path, wav, a.track)
            speech, words = run_vad(wav), transcribe_words(wav, a.model, a.lang, json.loads(info)["duration"])
        decided = db.execute("SELECT type,start,end FROM issues WHERE media_id=? AND decision!='pending'", (mid,)).fetchall()
        for t in ("speech", "words", "issues"):
            db.execute(f"DELETE FROM {t} WHERE media_id=?" + (" AND decision='pending'" if t == "issues" else ""), (mid,))
        db.executemany("INSERT INTO speech VALUES(?,?,?)", [(mid, s, e) for s, e in speech])
        db.executemany("INSERT INTO words VALUES(?,?,?,?,?,?)",
                       [(mid, i, w["start"], w["end"], w["word"], w["prob"]) for i, w in enumerate(words)])
        found = (detect_pauses(words, a.min_pause) + detect_fillers(words) + detect_stutters(words)
                 + detect_repetitions(words) + detect_false_starts(words))
        # une nouvelle analyse ne recrée pas une suggestion déjà tranchée par l'utilisateur (même type, mêmes temps)
        found = [i for i in found if not any(t == i["type"] and min(e, i["end"]) - max(s, i["start"]) > 0 for t, s, e in decided)]
        db.executemany("INSERT INTO issues(media_id,type,start,end,text,confidence,suggestion,reason) VALUES(?,?,?,?,?,?,?,?)",
                       [(mid, i["type"], i["start"], i["end"], i["text"], i["confidence"], i["suggestion"], i["reason"]) for i in found])
        db.commit()
        print(f"   {len(words)} mots, {len(found)} suggestions")
    detect_retakes(db); db.commit()

def cmd_list(a):
    db = open_db(a.project)
    q = "SELECT id,media_id,type,start,end,text,confidence,suggestion,decision FROM issues"
    q += " WHERE decision='pending'" if a.pending else ""
    for r in db.execute(q + " ORDER BY media_id,start"):
        print(f"#{r[0]:<4} m{r[1]} {ts(r[3])}→{ts(r[4])} {r[2]:<19} conf={r[6]:.2f} sug={r[7]:<5} [{r[8]}]  {r[5][:50]}")

def cmd_decide(a):
    db = open_db(a.project)
    db.execute("UPDATE issues SET decision=?, comment=COALESCE(?,comment) WHERE id=?", (a.decision, a.comment, a.id))
    db.commit()

def cmd_auto(a):
    db = open_db(a.project)
    ph = ",".join("?" * len(SAFE_AUTO))
    n = db.execute(f"UPDATE issues SET decision='cut' WHERE decision='pending' AND suggestion='cut' "
                   f"AND confidence>=? AND type IN ({ph})", (a.min_confidence, *SAFE_AUTO)).rowcount
    db.commit(); print(f"{n} suggestions sûres passées en 'cut'. Le reste attend ta validation.")

def cmd_search(a):
    db = open_db(a.project)
    for mid, s, w in db.execute("SELECT media_id,start,word FROM words WHERE lower(word) LIKE ? ORDER BY media_id,start",
                                (f"%{a.query.lower()}%",)):
        print(f"m{mid} {ts(s)}  {w}")

def cmd_srt(a):
    db = open_db(a.project)
    for mid, info in db.execute("SELECT id,info FROM media").fetchall():
        ws = [dict(start=r[0], end=r[1], word=r[2]) for r in
              db.execute("SELECT start,end,word FROM words WHERE media_id=? ORDER BY idx", (mid,))]
        fmt = lambda s: ts(s).replace(".", ",")
        lines = [f"{n}\n{fmt(s[0]['start'])} --> {fmt(s[-1]['end'])}\n{' '.join(w['word'] for w in s)}\n"
                 for n, s in enumerate(sentences(ws), 1)]
        out = Path(a.project) / (Path(json.loads(info)["name"]).stem + ".srt")
        out.write_text("\n".join(lines), encoding="utf-8"); print(out)

def subtract(keeps, cuts, pad=0.05):
    """Retire les coupes validées des segments conservés. `pad` protège les phonèmes aux bords."""
    cuts = sorted((s + pad, e - pad) for s, e in cuts if e - s > 2 * pad)
    out = []
    for a, b in keeps:
        cur = a
        for s, e in cuts:
            if e <= cur or s >= b:
                continue
            if s > cur:
                out.append([cur, s])
            cur = max(cur, e)
        if cur < b:
            out.append([cur, b])
    return [x for x in out if x[1] - x[0] > 0.15]

def cmd_timeline(a):
    db = open_db(a.project)
    medias = {mid: json.loads(info) for mid, info in db.execute("SELECT id,info FROM media")}
    clips = []
    for mid, m in medias.items():
        sil = db.execute("SELECT start,end FROM silences WHERE media_id=?", (mid,)).fetchall()
        keeps = build_keep_segments(m["duration"], sil, a.margin)
        cuts = db.execute("SELECT start,end FROM issues WHERE media_id=? AND decision='cut'", (mid,)).fetchall()
        clips += [(mid, s, e) for s, e in subtract(keeps, cuts, a.pad)]
    v = db.execute("INSERT INTO timeline_versions(params,clips) VALUES(?,?)", (json.dumps(vars(a)), json.dumps(clips))).lastrowid
    first = medias[clips[0][0]]
    export_edl(clips, medias, first["fps"], Path(a.project) / f"timeline_v{v}.edl")
    export_fcpxml(clips, medias, first["fps_frac"], Path(a.project) / f"timeline_v{v}.fcpxml")
    db.commit()
    print(f"Version {v} : {sum(e - s for _, s, e in clips):.1f}s conservées, {len(clips)} clips.")

def main():
    p = argparse.ArgumentParser(); sp = p.add_subparsers(dest="cmd", required=True)
    def add(name, fn, *args):
        s = sp.add_parser(name); s.add_argument("project"); s.set_defaults(fn=fn); return s
    s = add("analyze", cmd_analyze)
    s.add_argument("--model", default="small"); s.add_argument("--lang", default="fr")
    s.add_argument("--min-pause", type=float, default=0.8); s.add_argument("--track", type=int, default=0)
    s.add_argument("--force", action="store_true")
    s = add("list", cmd_list); s.add_argument("--pending", action="store_true")
    s = add("decide", cmd_decide); s.add_argument("id", type=int); s.add_argument("decision", choices=["cut", "keep", "pending"])
    s.add_argument("--comment")
    s = add("auto", cmd_auto); s.add_argument("--min-confidence", type=float, default=0.8)
    s = add("search", cmd_search); s.add_argument("query")
    add("srt", cmd_srt)
    s = add("timeline", cmd_timeline)
    s.add_argument("--margin", type=float, default=0.15); s.add_argument("--pad", type=float, default=0.05)
    a = p.parse_args(); a.fn(a)

if __name__ == "__main__":
    sys.exit(main())
