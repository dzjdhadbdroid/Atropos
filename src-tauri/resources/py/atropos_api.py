#!/usr/bin/env python3
"""ATROPOS - pont JSON entre les modules Python et l'interface Tauri (à placer avec les autres modules).

Chaque commande affiche UN objet JSON sur stdout. Les écritures passent par `decide` (décisions utilisateur).

    python atropos_api.py projects  <dossier_racine_des_projets>
    python atropos_api.py project   <dossier_projet>              # médias + compteurs
    python atropos_api.py derush    <dossier_projet> <media_id>   # phrases, défauts, passages
    python atropos_api.py decide    <dossier_projet> issue|passage <id> <cut|keep|discard|pending>
    python atropos_api.py versions  <dossier_projet>
    python atropos_api.py version   <dossier_projet> <id>
    python atropos_api.py files     <dossier_projet>              # exports et prévisualisations
"""
import json, sys
from pathlib import Path
from atropos_derush import open_db, sentences
from atropos_select import SCHEMA as SEL_SCHEMA
from atropos_autocut import SCHEMA as AC_SCHEMA

def out(o):
    print(json.dumps(o, ensure_ascii=True))

def db_of(d):
    db = open_db(d); db.executescript(SEL_SCHEMA + AC_SCHEMA)
    return db

def rows(db, q, a=()):
    cur = db.execute(q, a)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]

def count(db, q, a=()):
    return db.execute(q, a).fetchone()[0]

def projects(root):
    res = []
    for p in sorted(Path(root).glob("*/project.sqlite")):
        db = db_of(str(p.parent))
        dur = sum(json.loads(r["info"])["duration"] for r in rows(db, "SELECT info FROM media"))
        res.append(dict(name=p.parent.name, dir=str(p.parent), media=count(db, "SELECT COUNT(*) FROM media"), duration=round(dur, 1),
                        analysed=count(db, "SELECT COUNT(DISTINCT media_id) FROM words"), versions=count(db, "SELECT COUNT(*) FROM autocut")))
    out(res)

def project(d):
    db, res = db_of(d), []
    for r in rows(db, "SELECT id,path,info FROM media ORDER BY id"):
        m, mid = json.loads(r["info"]), r["id"]
        res.append(dict(id=mid, name=m["name"], path=r["path"], duration=m["duration"], width=m.get("width"), height=m.get("height"),
                        fps=m["fps"], words=count(db, "SELECT COUNT(*) FROM words WHERE media_id=?", (mid,)),
                        scenes=count(db, "SELECT COUNT(*) FROM scenes WHERE media_id=?", (mid,)),
                        issues=count(db, "SELECT COUNT(*) FROM issues WHERE media_id=?", (mid,)),
                        pending=count(db, "SELECT COUNT(*) FROM issues WHERE media_id=? AND decision='pending'", (mid,))))
    out(res)

def derush(d, mid):
    db = db_of(d)
    words = rows(db, "SELECT start,end,word,prob FROM words WHERE media_id=? ORDER BY idx", (mid,))
    sents = [dict(start=s[0]["start"], end=s[-1]["end"], text=" ".join(w["word"] for w in s)) for s in sentences(words)]
    out(dict(sentences=sents,
             issues=rows(db, "SELECT id,type,start,end,text,confidence,suggestion,reason,decision FROM issues WHERE media_id=? ORDER BY start", (mid,)),
             passages=rows(db, "SELECT id,start,end,text,category,score,confidence,suggestion,explanation,decision FROM passages WHERE media_id=? ORDER BY start", (mid,))))

def decide(d, kind, rid, decision):
    db = db_of(d)
    table = {"issue": "issues", "passage": "passages"}[kind]
    allowed = {"issue": {"cut", "keep", "pending"}, "passage": {"keep", "discard", "pending"}}[kind]
    if decision not in allowed:
        sys.exit(f"Décision invalide pour {kind} : {decision}")
    db.execute(f"UPDATE {table} SET decision=? WHERE id=?", (decision, int(rid))); db.commit()
    out(dict(ok=True))

def versions(d):
    db = db_of(d)
    cur = db.execute("SELECT value FROM settings WHERE key='autocut_current'").fetchone()
    out(dict(current=int(cur[0]) if cur else None,
             versions=[dict(id=r["id"], created=r["created"], label=r["label"], stats=json.loads(r["stats"]))
                       for r in rows(db, "SELECT id,created,label,stats FROM autocut ORDER BY id DESC")]))

def version(d, vid):
    db = db_of(d)
    r = rows(db, "SELECT id,label,params,segments,stats,warnings FROM autocut WHERE id=?", (int(vid),))
    if not r:
        sys.exit("Version introuvable")
    r = r[0]
    names = {m["id"]: json.loads(m["info"])["name"] for m in rows(db, "SELECT id,info FROM media")}
    out(dict(id=r["id"], label=r["label"], params=json.loads(r["params"]), stats=json.loads(r["stats"]), warnings=json.loads(r["warnings"]),
             segments=[dict(media=s[0], name=names.get(s[0], "?"), start=s[1], end=s[2], video=s[3]) for s in json.loads(r["segments"])]))

FRIENDLY = {
    "mot_de_remplissage": "Hésitation (« euh »)", "bégaiement": "Mot répété", "répétition": "Expression répétée",
    "faux_départ": "Phrase recommencée", "phrase_abandonnée": "Phrase abandonnée", "hésitation_longue": "Longue pause en milieu de phrase",
    "silence_excessif": "Long silence", "prise_répétée": "Même phrase dite plusieurs fois", "plan_similaire": "Plan très proche d'un autre",
    "plan_flou": "Image floue", "écran_noir": "Écran noir", "image_figée": "Image figée", "surexposé": "Image trop claire",
    "sous-exposé": "Image trop sombre", "mouvement_excessif": "Caméra qui bouge beaucoup",
    "début_de_prise_inutilisable": "Début de prise inutilisable", "fin_de_prise_inutilisable": "Fin de prise inutilisable",
}

def review(d):
    """Points que le montage automatique n'a pas tranchés : à relire par l'utilisateur (ordre chronologique)."""
    db = db_of(d)
    media = {m["id"]: (json.loads(m["info"])["name"], m["path"]) for m in rows(db, "SELECT id,path,info FROM media")}
    items = []
    for r in rows(db, "SELECT id,media_id,type,start,end,text,confidence,reason FROM issues "
                      "WHERE decision='pending' AND suggestion='check' ORDER BY media_id,start"):
        if r["type"] in FRIENDLY and r["media_id"] in media:
            items.append(dict(r, label=FRIENDLY[r["type"]], media=media[r["media_id"]][0], path=media[r["media_id"]][1]))
    out(dict(items=items[:100], total=len(items)))

def files(d):
    p = Path(d)
    pats = ["resolve_v*", "autocut_v*", "preview_v*.mp4", "TESTS_RESOLVE.md"]
    out([dict(name=f.name, path=str(f.resolve())) for pat in pats for f in sorted(p.glob(pat)) if f.suffix != ".filter"])

COMMANDS = dict(review=review, projects=projects, project=project, derush=derush, decide=decide, versions=versions, version=version, files=files)

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    COMMANDS[sys.argv[1]](*sys.argv[2:])
