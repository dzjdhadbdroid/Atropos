#!/usr/bin/env python3
"""ATROPOS - Phase 3 : analyse vidéo (à placer avec atropos_engine.py et atropos_derush.py).

Dépendances : pip install opencv-python numpy "scenedetect[opencv]"

    python atropos_video.py analyze projet [--sample-fps 3] [--force]
    python atropos_video.py scenes  projet

Les défauts et regroupements sont écrits dans la même table `issues` que le Derush audio :
`atropos_derush.py list / decide / auto / timeline` fonctionnent donc directement dessus.
Tout reste en `pending` : le moteur propose, l'utilisateur décide.
"""
import argparse, json, sys
import cv2, numpy as np
from scenedetect import detect, ContentDetector
from atropos_derush import open_db, ts, issue

VIDEO_TYPES = ("écran_noir", "image_figée", "plan_flou", "surexposé", "sous-exposé", "mouvement_excessif",
               "début_de_prise_inutilisable", "fin_de_prise_inutilisable", "plan_similaire", "plan_de_coupe_possible")
EDGE_TYPES = {"écran_noir", "plan_flou", "surexposé", "sous-exposé", "mouvement_excessif"}
SCHEMA = """CREATE TABLE IF NOT EXISTS scenes(media_id INT, idx INT, start REAL, end REAL, faces REAL,
  sharp REAL, luma REAL, motion REAL, hist BLOB, desc TEXT);"""

# ---------- Échantillonnage des images ----------

def sample_frames(path, sample_fps):
    """Lit la vidéo séquentiellement (grab) et analyse ~sample_fps images par seconde."""
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    step = max(1, round(fps / sample_fps))
    try:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if cascade.empty():
            cascade = None
    except (AttributeError, cv2.error):
        cascade = None
    if cascade is None:
        print("   (détection de visages indisponible avec cette version d'OpenCV : visages ignorés. "
              'Installe opencv-python<5 pour la réactiver.)')
    out, prev, i = [], None, 0
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    while cap.grab():
        if i % step == 0:
            ok, fr = cap.retrieve()
            if not ok:
                break
            h, w = fr.shape[:2]
            small = cv2.resize(fr, (320, max(1, int(h * 320 / w))))
            g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            hist = cv2.calcHist([cv2.cvtColor(small, cv2.COLOR_BGR2HSV)], [0, 1, 2], None, [8, 4, 4],
                                [0, 180, 0, 256, 0, 256]).flatten()
            shift = diff = 0.0
            if prev is not None and prev.shape == g.shape:
                diff = float(cv2.absdiff(g, prev).mean())
                shift = float(np.hypot(*cv2.phaseCorrelate(prev.astype(np.float32), g.astype(np.float32))[0]))
            else:
                diff = 99.0
            out.append(dict(t=i / fps, mean=float(g.mean()), bright=float((g > 245).mean()),
                            lap=float(cv2.Laplacian(g, cv2.CV_64F).var()), diff=diff, shift=shift,
                            faces=len(cascade.detectMultiScale(g, 1.1, 5, minSize=(30, 30))) if cascade is not None else 0,
                            hist=(hist / max(hist.sum(), 1)).astype(np.float32)))
            prev = g
            if total and len(out) % 30 == 0:
                print(f"   analyse vidéo {min(100, int(100 * i / total))} %", flush=True)
        i += 1
    cap.release()
    return out, step / fps

def runs(samples, pred, min_dur, dt):
    res, start, last = [], None, None
    for s in samples:
        if pred(s):
            start = s["t"] if start is None else start
            last = s["t"]
        elif start is not None:
            res.append((start, last + dt)); start = None
    if start is not None:
        res.append((start, last + dt))
    return [(a, b) for a, b in res if b - a >= min_dur]

# ---------- Défauts visuels ----------

def detect_defects(samples, dt, duration):
    med = float(np.median([s["lap"] for s in samples])) or 1.0
    rules = [  # (type, condition, durée min, suggestion, confiance, raison)
        ("écran_noir", lambda s: s["mean"] < 14, 0.5, "cut", 0.9, "Image quasi noire."),
        ("image_figée", lambda s: s["diff"] < 0.2, 2.0, "check", 0.5,
         "Images quasi identiques : image figée (ou plan parfaitement statique)."),
        ("plan_flou", lambda s: s["mean"] >= 14 and (s["lap"] < 20 or s["lap"] < min(0.35 * med, 100)), 1.0, "check", 0.6,
         "Netteté très inférieure au reste du média."),
        ("surexposé", lambda s: s["mean"] > 205 and s["bright"] > 0.2, 1.0, "check", 0.6, "Image très lumineuse, hautes lumières brûlées."),
        ("sous-exposé", lambda s: 14 <= s["mean"] < 45, 1.5, "check", 0.5, "Image très sombre."),
        ("mouvement_excessif", lambda s: s["shift"] > 12, 1.0, "check", 0.4,
         "Déplacement global important : caméra instable (ou panoramique volontaire)."),
    ]
    res = []
    for typ, pred, min_dur, sug, conf, reason in rules:
        for a, b in runs(samples, pred, min_dur, dt):
            b = min(b, duration)
            t, why = typ, reason
            if typ in EDGE_TYPES and a <= 0.5:
                t, why = "début_de_prise_inutilisable", f"{typ.replace('_', ' ')} dès le début. {reason}"
            elif typ in EDGE_TYPES and b >= duration - 0.5:
                t, why = "fin_de_prise_inutilisable", f"{typ.replace('_', ' ')} jusqu'à la fin. {reason}"
            res.append(issue(t, a, b, f"[{typ}]", conf, sug, why))
    return res

# ---------- Scènes ----------

def describe(faces, sharp, med, luma):
    f = "aucun visage" if faces < 0.3 else ("1 visage" if faces < 1.5 else f"{faces:.0f} visages")
    return f"{f} · {'net' if sharp >= 0.6 * med else 'flou'} · {'sombre' if luma < 70 else 'lumineux' if luma > 190 else 'exposition normale'}"

def build_scenes(path, samples, duration):
    cuts = detect(path, ContentDetector(threshold=27.0))
    bounds = [(a.get_seconds(), b.get_seconds()) for a, b in cuts] or [(0.0, duration)]
    med = float(np.median([s["lap"] for s in samples])) or 1.0
    scenes = []
    for a, b in bounds:
        ss = [s for s in samples if a <= s["t"] < b] or samples[:1]
        h = np.mean([s["hist"] for s in ss], axis=0).astype(np.float32)
        faces, sharp = float(np.mean([s["faces"] for s in ss])), float(np.median([s["lap"] for s in ss]))
        luma, motion = float(np.mean([s["mean"] for s in ss])), float(np.mean([s["diff"] for s in ss if s["diff"] < 99] or [0]))
        scenes.append(dict(start=a, end=b, faces=faces, sharp=sharp, luma=luma, motion=motion, hist=h,
                           desc=describe(faces, sharp, med, luma)))
    return scenes, med

def cutaway_candidates(scenes, samples, med):
    """Plans sans visage, nets, de 2 à 12 s : utilisables comme plans de coupe.
    Ignoré si le média n'a presque aucun visage (probablement un média de b-roll complet)."""
    ratio = np.mean([s["faces"] > 0 for s in samples])
    if ratio < 0.15:
        return []
    return [issue("plan_de_coupe_possible", s["start"], s["end"], s["desc"], 0.5, "keep",
                  "Plan sans personne, net, de durée adaptée : plan de coupe possible.")
            for s in scenes if s["faces"] < 0.3 and s["sharp"] >= med and 2 <= s["end"] - s["start"] <= 12]

def detect_similar(db, threshold=0.93):
    """Regroupe les plans visuellement proches (histogrammes couleur) entre tous les médias.
    Tous les plans d'un groupe sauf le dernier sont signalés."""
    db.execute("DELETE FROM issues WHERE type='plan_similaire' AND decision='pending'")
    rows = db.execute("SELECT media_id,idx,start,end,hist FROM scenes WHERE end-start>=1.0 ORDER BY media_id,idx").fetchall()
    if len(rows) < 2:
        return
    H = np.stack([np.frombuffer(r[4], dtype=np.float32) for r in rows])
    H = H - H.mean(axis=1, keepdims=True)
    H = H / np.maximum(np.linalg.norm(H, axis=1, keepdims=True), 1e-9)
    C = H @ H.T
    parent = list(range(len(rows)))
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    best = [0.0] * len(rows)
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            if rows[i][0] == rows[j][0] and rows[j][1] - rows[i][1] <= 1:
                continue  # plans adjacents d'un même média : trop de faux positifs
            if C[i, j] >= threshold:
                parent[find(i)] = find(j); best[i] = max(best[i], C[i, j]); best[j] = max(best[j], C[i, j])
    groups = {}
    for i in range(len(rows)):
        groups.setdefault(find(i), []).append(i)
    for members in groups.values():
        if len(members) < 2:
            continue
        last = members[-1]
        for i in members[:-1]:
            db.execute("INSERT INTO issues(media_id,type,start,end,text,confidence,suggestion,reason) VALUES(?,?,?,?,?,?,?,?)",
                       (rows[i][0], "plan_similaire", rows[i][2], rows[i][3], f"[groupe de {len(members)} plans]",
                        round(float(best[i]), 2), "check",
                        f"Visuellement proche de m{rows[last][0]} {ts(rows[last][2])} : prise répétée ou plan redondant ?"))

# ---------- Commandes ----------

def cmd_analyze(a):
    db = open_db(a.project); db.executescript(SCHEMA)
    for mid, path, info in db.execute("SELECT id,path,info FROM media").fetchall():
        m = json.loads(info)
        if not m.get("width"):
            continue  # fichier audio seul
        if db.execute("SELECT 1 FROM scenes WHERE media_id=?", (mid,)).fetchone() and not a.force:
            print(f"[cache] {m['name']}"); continue
        print(f"[vidéo] {m['name']}")
        samples, dt = sample_frames(path, a.sample_fps)
        if not samples:
            print("   aucune image lisible"); continue
        scenes, med = build_scenes(path, samples, m["duration"])
        found = detect_defects(samples, dt, m["duration"]) + cutaway_candidates(scenes, samples, med)
        ph = ",".join("?" * len(VIDEO_TYPES))
        decided = db.execute(f"SELECT type,start,end FROM issues WHERE media_id=? AND decision!='pending' AND type IN ({ph})",
                             (mid, *VIDEO_TYPES)).fetchall()
        found = [i for i in found if not any(t == i["type"] and min(e, i["end"]) - max(s, i["start"]) > 0 for t, s, e in decided)]
        db.execute("DELETE FROM scenes WHERE media_id=?", (mid,))
        db.execute(f"DELETE FROM issues WHERE media_id=? AND decision='pending' AND type IN ({ph})", (mid, *VIDEO_TYPES))
        db.executemany("INSERT INTO scenes VALUES(?,?,?,?,?,?,?,?,?,?)",
                       [(mid, k, s["start"], s["end"], s["faces"], s["sharp"], s["luma"], s["motion"], s["hist"].tobytes(), s["desc"])
                        for k, s in enumerate(scenes)])
        db.executemany("INSERT INTO issues(media_id,type,start,end,text,confidence,suggestion,reason) VALUES(?,?,?,?,?,?,?,?)",
                       [(mid, i["type"], i["start"], i["end"], i["text"], i["confidence"], i["suggestion"], i["reason"]) for i in found])
        db.commit()
        print(f"   {len(scenes)} plans, {len(found)} suggestions")
    detect_similar(db); db.commit()

def cmd_scenes(a):
    db = open_db(a.project); db.executescript(SCHEMA)
    for r in db.execute("SELECT media_id,idx,start,end,desc FROM scenes ORDER BY media_id,idx"):
        print(f"m{r[0]} plan {r[1]:<3} {ts(r[2])}→{ts(r[3])}  {r[4]}")

def main():
    p = argparse.ArgumentParser(); sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("analyze"); s.add_argument("project"); s.set_defaults(fn=cmd_analyze)
    s.add_argument("--sample-fps", type=float, default=3); s.add_argument("--force", action="store_true")
    s = sp.add_parser("scenes"); s.add_argument("project"); s.set_defaults(fn=cmd_scenes)
    a = p.parse_args(); a.fn(a)

if __name__ == "__main__":
    sys.exit(main())
