#!/usr/bin/env python3
"""ATROPOS - Phase 5 : Auto Cut (à placer avec les autres modules ; aucune dépendance en plus).

    python atropos_autocut.py generate projet [--mode hybrid|clean|selects] [--intensity 0.5] [--select-level 1] ...
    python atropos_autocut.py show     projet [--version N]
    python atropos_autocut.py history  projet
    python atropos_autocut.py cut      projet MEDIA DEBUT FIN     # supprime un passage conservé (secondes)
    python atropos_autocut.py keep     projet MEDIA DEBUT FIN     # restaure un passage supprimé
    python atropos_autocut.py move     projet DE VERS             # réorganise (index de segments, 0-based)
    python atropos_autocut.py undo | redo | restore N  projet
    python atropos_autocut.py preview  projet [--version N]       # MP4 basse définition (FFmpeg)
    python atropos_autocut.py export   projet [--version N]       # EDL + FCPXML

HYBRID = CLEAN (silences, défauts de parole confirmés ou sûrs) puis SELECTS (passages écartés).
Les décisions de l'utilisateur (Derush et Phase 4) l'emportent toujours sur les règles automatiques.
Chaque génération crée une NOUVELLE version : rien n'est jamais écrasé. Ordre chronologique par défaut.
"""
import argparse, json, subprocess, sys
from pathlib import Path
from atropos_derush import open_db, ts, subtract, SAFE_AUTO
from atropos_engine import build_keep_segments, export_fcpxml, tc
from atropos_select import SCHEMA as SEL_SCHEMA

SCHEMA = """
CREATE TABLE IF NOT EXISTS overrides(id INTEGER PRIMARY KEY, media_id INT, start REAL, end REAL, action TEXT);
CREATE TABLE IF NOT EXISTS autocut(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, label TEXT,
  params TEXT, segments TEXT, stats TEXT, warnings TEXT);
"""
AUDIO_TYPES = SAFE_AUTO | {"répétition", "phrase_abandonnée", "hésitation_longue", "pause_naturelle"}
VIDEO_DEFECTS = {"écran_noir", "image_figée", "plan_flou", "surexposé", "sous-exposé", "mouvement_excessif",
                 "début_de_prise_inutilisable", "fin_de_prise_inutilisable"}
BOTH_TRACKS = {"début_de_prise_inutilisable", "fin_de_prise_inutilisable"}  # coupent image ET son
PARAM_KEYS = ["mode", "intensity", "min_silence", "select_level", "hesitation_tolerance", "breath",
              "expressive_keep", "margin", "pad", "fade", "video_defects", "min_keep"]
_ov = lambda a, b, c, d: max(0.0, min(b, d) - max(a, c))

def merge(ranges):
    out = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out

# ---------- Règles CLEAN / SELECTS ----------

def audio_region(i, p):
    t, s, e, c, sug, dec = i
    if t not in AUDIO_TYPES or dec == "keep":
        return None
    if t == "pause_naturelle":  # pause expressive : raccourcie seulement si elle dépasse la durée à conserver
        if dec == "cut":
            return (s + p.breath / 2, e - p.breath / 2)
        return (s + p.expressive_keep / 2, e - p.expressive_keep / 2) if p.intensity > 0 and e - s > p.expressive_keep else None
    if dec == "cut":
        return (s, e)
    if p.intensity <= 0 or sug != "cut":
        return None
    safe = SAFE_AUTO | ({"hésitation_longue"} if p.intensity >= 0.7 else set())
    if t not in safe or c < (0.8 if p.intensity < 0.7 else 0.65):
        return None
    if t in ("hésitation_longue", "silence_excessif") and (e - s) + p.breath < p.hesitation_tolerance:
        return None  # pause dans la tolérance aux hésitations
    return (s, e)

def video_region(i, p):
    t, s, e, c, sug, dec = i
    if t not in VIDEO_DEFECTS or dec == "keep":
        return None
    if dec == "cut" or (dec == "pending" and t == "écran_noir" and c >= 0.9 and p.intensity >= 0.5):
        return (s, e)
    return None

def drops(pas, level):
    s, e, score, conf, sug, dec = pas
    if dec == "keep":
        return False
    if dec == "discard":
        return True
    return {0: False, 1: sug == "écarter" and (conf or 0) >= 0.6,
            2: sug == "écarter" or (sug == "vérifier" and (score or 0) < 0.55)}.get(level, sug != "conserver")

# ---------- Génération de la timeline ----------

def split_video(a, b, vcuts):
    out, cur = [], a
    for s, e in vcuts:
        if e <= cur or s >= b:
            continue
        s, e = max(s, a), min(e, b)
        if s > cur:
            out.append((cur, s, True))
        out.append((s, e, False)); cur = e
    if cur < b:
        out.append((cur, b, True))
    return out

def snap_to_words(segs, words, tol=0.15):
    """Évite de couper un mot : un bord tombant dans un mot est décalé à son bord s'il est proche."""
    n = 0
    for sg in segs:
        for w_s, w_e in words:
            if w_s < sg[0] < w_e and sg[0] - w_s <= tol:
                sg[0] = w_s; n += 1
            if w_s < sg[1] < w_e and w_e - sg[1] <= tol:
                sg[1] = w_e; n += 1
    return n

def generate(db, p):
    segs, warns, stats = [], [], dict(audio_cuts=0, passages_dropped=0, snapped=0)
    medias = {}
    for mid, info in db.execute("SELECT id,info FROM media ORDER BY id").fetchall():
        m = medias[mid] = json.loads(info)
        dur = m["duration"]
        iss = db.execute("SELECT type,start,end,confidence,suggestion,decision FROM issues WHERE media_id=?", (mid,)).fetchall()
        pas = db.execute("SELECT start,end,score,confidence,suggestion,decision FROM passages WHERE media_id=?", (mid,)).fetchall()
        words = db.execute("SELECT start,end FROM words WHERE media_id=?", (mid,)).fetchall()
        ovr = db.execute("SELECT start,end,action FROM overrides WHERE media_id=?", (mid,)).fetchall()
        if p.mode == "selects":
            keeps = [[0.0, dur]]
        else:
            sil = [(s, e) for s, e in db.execute("SELECT start,end FROM silences WHERE media_id=?", (mid,))
                   if e is None or e - s >= p.min_silence]
            keeps = build_keep_segments(dur, sil, p.margin, p.breath)
        acuts, vcuts = [], []
        if p.mode != "selects":
            acuts = [r for r in (audio_region(i, p) for i in iss) if r]
            stats["audio_cuts"] += len(acuts)
            for i in iss:
                r = video_region(i, p)
                if r:
                    (acuts if i[0] in BOTH_TRACKS or p.video_defects == "both" else vcuts).append(r)
        if p.mode != "clean":
            dropped = [(x[0], x[1]) for x in pas if drops(x, p.select_level)]
            stats["passages_dropped"] += len(dropped); acuts += dropped
        acuts += [(s, e) for s, e, act in ovr if act == "cut"]
        kept_ovr = [(s, e) for s, e, act in ovr if act == "keep"]
        mseg = [list(x) for x in subtract(keeps, merge(acuts), p.pad)]
        # fragments parasites laissés entre deux coupes : trop courts et sans parole -> supprimés
        min_keep = getattr(p, "min_keep", 0.35)
        before = len(mseg)
        mseg = [x for x in mseg if x[1] - x[0] >= min_keep or sum(_ov(w0, w1, x[0], x[1]) for w0, w1 in words) >= 0.15]
        stats["slivers_dropped"] = stats.get("slivers_dropped", 0) + before - len(mseg)
        if kept_ovr:  # restauration manuelle : prioritaire sur toute coupe automatique
            mseg = merge(mseg + [list(x) for x in kept_ovr])
            vcuts = subtract(merge(vcuts), kept_ovr, 0.0) if vcuts else []
        stats["snapped"] += snap_to_words(mseg, words)
        for a, b in mseg:
            for s, e, v in split_video(a, b, merge(vcuts) if m.get("width") else []):
                segs.append([mid, round(s, 3), round(e, 3), v])
    fps = {round(m["fps"], 2) for m in medias.values() if m.get("width")}
    if len(fps) > 1:
        warns.append(f"Framerates différents ({sorted(fps)}) : l'export EDL utilise celui du premier média.")
    for k, (mid, s, e, v) in enumerate(segs):
        if e - s < 0.6:
            warns.append(f"Segment {k} très court ({e - s:.2f}s, m{mid} {ts(s)}) : raccord possiblement abrupt.")
        if not v and medias[mid].get("width"):
            warns.append(f"Segment {k} : trou vidéo (m{mid} {ts(s)}→{ts(e)}), son conservé. À combler par un plan de coupe.")
    total = sum(m["duration"] for m in medias.values())
    kept = sum(e - s for _, s, e, _ in segs)
    stats.update(original=round(total, 1), kept=round(kept, 1), removed_pct=round(100 * (1 - kept / total), 1) if total else 0,
                 segments=len(segs))
    return segs, stats, warns, medias

# ---------- Versions, undo / redo ----------

def save_version(db, label, params, segs, stats, warns):
    vid = db.execute("INSERT INTO autocut(label,params,segments,stats,warnings) VALUES(?,?,?,?,?)",
                     (label, json.dumps(params), json.dumps(segs), json.dumps(stats), json.dumps(warns, ensure_ascii=False))).lastrowid
    db.execute("INSERT OR REPLACE INTO settings VALUES('autocut_current',?)", (str(vid),)); db.commit()
    return vid

def current_id(db, a=None):
    if a is not None and getattr(a, "version", None):
        return a.version
    r = db.execute("SELECT value FROM settings WHERE key='autocut_current'").fetchone()
    return int(r[0]) if r else None

def load(db, vid):
    r = db.execute("SELECT params,segments,stats,warnings FROM autocut WHERE id=?", (vid,)).fetchone()
    if not r:
        sys.exit("Version introuvable. Lance d'abord : generate")
    return json.loads(r[0]), json.loads(r[1]), json.loads(r[2]), json.loads(r[3])

def regenerate(db, params, label):
    segs, stats, warns, _ = generate(db, argparse.Namespace(**params))
    vid = save_version(db, label, params, segs, stats, warns)
    print(f"Version {vid} : {stats['kept']}s conservées sur {stats['original']}s (-{stats['removed_pct']} %), "
          f"{stats['segments']} segments, {len(warns)} avertissement(s).")

# ---------- Export, preview ----------

def fades(segs, fade):
    out = []
    for k, (mid, s, e, v) in enumerate(segs):
        prev_ok = k > 0 and segs[k - 1][0] == mid and abs(segs[k - 1][2] - s) < 0.01
        next_ok = k + 1 < len(segs) and segs[k + 1][0] == mid and abs(segs[k + 1][1] - e) < 0.01
        out.append((0 if prev_ok else fade, 0 if next_ok else fade))
    return out

def export_edl_tracks(segs, medias, fps, path):
    """Événements V et A séparés : un trou vidéo = pas d'événement V pendant que l'audio continue."""
    rec, ev = 3600 * round(fps), []
    for mid, a, b, v in segs:
        si, so = round(a * fps), round(b * fps); ro = rec + so - si
        ev += ([("A", mid, si, so, rec, ro)] if (medias[mid].get("audio_tracks") or 0) > 0 else []) \
            + ([("V", mid, si, so, rec, ro)] if v and medias[mid].get("width") else [])
        rec = ro
    lines = ["TITLE: ATROPOS", "FCM: NON-DROP FRAME", ""]
    for n, (trk, mid, si, so, ri, ro) in enumerate(sorted(ev, key=lambda x: (x[0] != "V", x[4])), 1):
        lines += [f"{n:03d}  AX       {trk:<5} C        {tc(si, fps)} {tc(so, fps)} {tc(ri, fps)} {tc(ro, fps)}",
                  f"* FROM CLIP NAME: {medias[mid]['name']}", ""]
    Path(path).write_text("\n".join(lines), encoding="utf-8")

NORM = "scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=25,format=yuv420p"

def cmd_preview(a):
    db = open_db(a.project); vid = current_id(db, a)
    p, segs, _, _ = load(db, vid)
    medias = {mid: json.loads(i) for mid, i in db.execute("SELECT id,info FROM media")}
    used = sorted({s[0] for s in segs}); idx = {m: k for k, m in enumerate(used)}
    parts, labels = [], ""
    for k, ((mid, s, e, v), (fi, fo)) in enumerate(zip(segs, fades(segs, p["fade"]))):
        i, d = idx[mid], e - s
        parts.append(f"[{i}:v]trim={s:.3f}:{e:.3f},setpts=PTS-STARTPTS,{NORM}[v{k}]" if v and medias[mid].get("width")
                     else f"color=c=black:s=640x360:r=25:d={d:.3f},format=yuv420p,setsar=1[v{k}]")
        af = (f"[{i}:a]atrim={s:.3f}:{e:.3f},asetpts=PTS-STARTPTS" if (medias[mid].get("audio_tracks") or 0) > 0
              else f"anullsrc=r=48000:cl=stereo:d={d:.3f}")  # média sans son : silence de même durée
        af += ",aformat=sample_rates=48000:channel_layouts=stereo"
        af += f",afade=t=in:st=0:d={fi}" if fi else ""
        af += f",afade=t=out:st={max(d - fo, 0):.3f}:d={fo}" if fo else ""
        parts.append(af + f"[a{k}]"); labels += f"[v{k}][a{k}]"
    parts.append(f"{labels}concat=n={len(segs)}:v=1:a=1[v][a]")
    script, out = Path(a.project) / f"preview_v{vid}.filter", Path(a.project) / f"preview_v{vid}.mp4"
    script.write_text(";\n".join(parts), encoding="utf-8")
    cmd = ["ffmpeg", "-y", "-v", "error"] + sum([["-i", medias[m]["path"]] for m in used], []) + [
        "-filter_complex_script", str(script), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast",
        "-crf", "28", "-c:a", "aac", str(out)]
    subprocess.run(cmd, check=True); print(out)

def cmd_export(a):
    db = open_db(a.project); vid = current_id(db, a)
    p, segs, _, warns = load(db, vid)
    medias = {mid: json.loads(i) for mid, i in db.execute("SELECT id,info FROM media")}
    first = medias[segs[0][0]]
    export_edl_tracks(segs, medias, first["fps"], Path(a.project) / f"autocut_v{vid}.edl")
    if all(s[3] for s in segs):
        export_fcpxml([(m, s, e) for m, s, e, _ in segs], medias, first["fps_frac"], Path(a.project) / f"autocut_v{vid}.fcpxml")
    else:
        print("FCPXML non généré : la timeline contient des trous vidéo (pistes V/A désynchronisées). Utilise l'EDL.")
    print(f"Export de la version {vid} dans {a.project}/ ({len(warns)} avertissement(s) : voir `show`).")

# ---------- Commandes ----------

def cmd_generate(a):
    db = open_db(a.project); db.executescript(SEL_SCHEMA + SCHEMA)
    regenerate(db, {k: getattr(a, k) for k in PARAM_KEYS}, a.label or f"generate {a.mode}")

def cmd_edit(a):  # cut / keep : override manuel puis nouvelle version avec les mêmes paramètres
    db = open_db(a.project); db.executescript(SEL_SCHEMA + SCHEMA)
    db.execute("INSERT INTO overrides(media_id,start,end,action) VALUES(?,?,?,?)", (a.media, a.start, a.end, a.cmd))
    params, *_ = load(db, current_id(db))
    regenerate(db, params, f"{a.cmd} m{a.media} {ts(a.start)}→{ts(a.end)}")

def cmd_move(a):
    db = open_db(a.project); db.executescript(SEL_SCHEMA + SCHEMA)
    params, segs, _, _ = load(db, current_id(db))
    segs.insert(a.to, segs.pop(a.src))
    kept = sum(e - s for _, s, e, _ in segs)
    stats = dict(kept=round(kept, 1), segments=len(segs), reordered=True)
    save_version(db, f"réorganisation {a.src}→{a.to}", params, segs, stats, ["Ordre non chronologique (réorganisation manuelle)."])

def cmd_nav(a):
    db = open_db(a.project); db.executescript(SEL_SCHEMA + SCHEMA)
    ids = [r[0] for r in db.execute("SELECT id FROM autocut ORDER BY id")]
    cur = current_id(db)
    if a.cmd == "restore":
        params, segs, stats, warns = load(db, a.n)
        vid = save_version(db, f"restauration de v{a.n}", params, segs, stats, warns); print(f"Version {vid} créée (copie de v{a.n}).")
        return
    k = ids.index(cur) + (-1 if a.cmd == "undo" else 1)
    if not 0 <= k < len(ids):
        sys.exit("Rien à annuler/rétablir.")
    db.execute("INSERT OR REPLACE INTO settings VALUES('autocut_current',?)", (str(ids[k]),)); db.commit()
    print(f"Version courante : v{ids[k]}")

def cmd_history(a):
    db = open_db(a.project); cur = current_id(db)
    for vid, created, label, stats in db.execute("SELECT id,created,label,stats FROM autocut ORDER BY id"):
        s = json.loads(stats)
        print(f"{'*' if vid == cur else ' '} v{vid:<3} {created}  {s.get('kept', '?')}s  {label}")

def cmd_show(a):
    db = open_db(a.project); vid = current_id(db, a)
    _, segs, stats, warns = load(db, vid)
    print(f"Version {vid} : {stats}")
    for k, (mid, s, e, v) in enumerate(segs):
        print(f"{k:>3}  m{mid} {ts(s)}→{ts(e)} ({e - s:5.1f}s) {'A/V' if v else 'A  '}")
    for w in warns:
        print("  !", w)

def main():
    p = argparse.ArgumentParser(); sp = p.add_subparsers(dest="cmd", required=True)
    def add(n, fn):
        s = sp.add_parser(n); s.add_argument("project"); s.set_defaults(fn=fn); return s
    s = add("generate", cmd_generate); s.add_argument("--label")
    s.add_argument("--mode", choices=["hybrid", "clean", "selects"], default="hybrid")
    s.add_argument("--intensity", type=float, default=0.5, help="0 = décisions utilisateur seulement ... 1 = nettoyage maximal")
    s.add_argument("--min-silence", type=float, default=0.8); s.add_argument("--select-level", type=int, default=1, choices=[0, 1, 2, 3])
    s.add_argument("--hesitation-tolerance", type=float, default=0.8); s.add_argument("--breath", type=float, default=0.35)
    s.add_argument("--expressive-keep", type=float, default=1.5); s.add_argument("--margin", type=float, default=0.15)
    s.add_argument("--pad", type=float, default=0.05); s.add_argument("--fade", type=float, default=0.03)
    s.add_argument("--min-keep", type=float, default=0.35, help="durée minimale d'un fragment sans parole entre deux coupes")
    s.add_argument("--video-defects", choices=["video", "both"], default="video", help="video = coupe l'image, garde le son")
    for n in ("show", "preview", "export"):
        s = add(n, {"show": cmd_show, "preview": cmd_preview, "export": cmd_export}[n]); s.add_argument("--version", type=int)
    add("history", cmd_history)
    for n in ("cut", "keep"):
        s = add(n, cmd_edit); s.add_argument("media", type=int); s.add_argument("start", type=float); s.add_argument("end", type=float)
    s = add("move", cmd_move); s.add_argument("src", type=int); s.add_argument("to", type=int)
    for n in ("undo", "redo"):
        add(n, cmd_nav)
    s = add("restore", cmd_nav); s.add_argument("n", type=int)
    a = p.parse_args(); a.fn(a)

if __name__ == "__main__":
    sys.exit(main())
