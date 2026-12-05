#!/usr/bin/env python3
"""ATROPOS - Phase 6 : export vers DaVinci Resolve Free (à placer avec les autres modules).

    python atropos_export.py export   projet [--version N] [--formats fcpxml,edl,otio] [--fades]
    python atropos_export.py selftest dossier_de_test       # génère médias + timeline de référence connus

Sorties dans le dossier du projet : resolve_vN.fcpxml / .edl / .otio, resolve_vN_compat.md, TESTS_RESOLVE.md.
OpenTimelineIO est optionnel : pip install opentimelineio.

IMPORTANT : aucun de ces formats n'a été validé dans Resolve Free depuis ce code. Les points incertains
sont listés dans le rapport de compatibilité et dans TESTS_RESOLVE.md : le résultat des tests décide du format retenu.
ATROPOS n'écrit jamais dans un projet Resolve et ne modifie jamais les médias sources.
"""
import argparse, json, subprocess, sys
from pathlib import Path
from xml.sax.saxutils import quoteattr
from atropos_derush import open_db, ts
from atropos_engine import probe
from atropos_select import SCHEMA as SEL_SCHEMA
from atropos_autocut import SCHEMA as AC_SCHEMA, load, current_id, save_version, fades, export_edl_tracks

has_video = lambda m: bool(m.get("width"))
has_audio = lambda m: (m.get("audio_tracks") or 0) > 0
audio_rt = lambda s: f"{round(s * 48000)}/48000s"

def used_media(segs, medias):
    """Seuls les médias réellement présents dans les segments de la version exportée."""
    return {mid: medias[mid] for mid in dict.fromkeys(s[0] for s in segs)}

def timeline_ref(segs, medias):
    """Média de référence de la timeline : premier média vidéo UTILISÉ (ordre des segments), sinon premier média utilisé."""
    used = used_media(segs, medias)
    return next((m for m in used.values() if has_video(m)), next(iter(used.values())))

# ---------- Validation ----------

def validate(segs, medias, tl_fps):
    errs = []
    for k, (mid, a, b, v) in enumerate(segs):
        m = medias.get(mid)
        if not m:
            errs.append(f"segment {k} : média {mid} inconnu"); continue
        if not Path(m["path"]).exists():
            errs.append(f"segment {k} : fichier source introuvable ({m['path']})")
        if not 0 <= a < min(b, m["duration"]) or b > m["duration"] + 0.05:
            errs.append(f"segment {k} : bornes invalides {a:.3f}→{b:.3f} (durée du média {m['duration']:.3f}s)")
        if round((b - a) * tl_fps) < 1:
            errs.append(f"segment {k} : durée inférieure à une image")
    return errs

# ---------- FCPXML : pistes V/A séparées ----------

def export_fcpxml(segs, medias, path, fade, fades_on, name):
    if not segs:
        raise ValueError("timeline vide")
    ref = timeline_ref(segs, medias)
    n, d = ref.get("fps_frac", [25, 1])
    tl = n / d
    fr = lambda frames: f"{frames * d}/{n}s"
    used = sorted({s[0] for s in segs})
    res = [f'<format id="tl" frameDuration="{d}/{n}s" width="{ref.get("width") or 1920}" height="{ref.get("height") or 1080}"/>']
    for mid in used:
        m = medias[mid]
        if has_video(m):
            mn, md = m["fps_frac"]
            res.append(f'<format id="f{mid}" frameDuration="{md}/{mn}s" width="{m["width"]}" height="{m["height"]}"/>')
            dur, fmt = f"{int(m['duration'] * mn / md) * md}/{mn}s", f' format="f{mid}"'
        else:
            dur, fmt = audio_rt(m["duration"]), ""
        res.append(f'<asset id="a{mid}" name={quoteattr(m["name"])} start="0s" duration="{dur}" hasVideo="{int(has_video(m))}" '
                   f'hasAudio="{int(has_audio(m))}"{fmt}><media-rep kind="original-media" src={quoteattr(Path(m["path"]).as_uri())}/></asset>')
    spine, off = [], 0
    for k, ((mid, a, b, v), (fi, fo)) in enumerate(zip(segs, fades(segs, fade))):
        m = medias[mid]
        frames = max(1, round((min(b, m["duration"]) - a) * tl))
        if has_video(m):
            mn, md = m["fps_frac"]; start = f"{round(a * mn / md) * md}/{mn}s"
        else:
            start = audio_rt(a)
        adj = ""
        if fades_on and (fi or fo):
            adj = ('<adjust-volume amount="0dB"><param name="amount">'
                   + (f'<fadeIn type="linear" duration="{fr(max(1, round(fi * tl)))}"/>' if fi else "")
                   + (f'<fadeOut type="linear" duration="{fr(max(1, round(fo * tl)))}"/>' if fo else "")
                   + '</param></adjust-volume>')
        if v and has_video(m):
            spine.append(f'<asset-clip ref="a{mid}" name={quoteattr(m["name"])} offset="{fr(off)}" start="{start}" '
                         f'duration="{fr(frames)}" format="f{mid}" tcFormat="NDF">{adj}</asset-clip>')
        else:  # trou vidéo : le son continue sur une piste inférieure, l'image est vide
            mark = ('<marker start="0s" duration="' + fr(1) + '" value="Trou vidéo : combler avec un plan de coupe"/>') if has_video(m) else ""
            audio = (f'<audio ref="a{mid}" lane="-1" offset="0s" start="{start}" duration="{fr(frames)}" role="dialogue">{adj}</audio>'
                     if has_audio(m) else "")
            spine.append(f'<gap name="Trou vidéo" offset="{fr(off)}" duration="{fr(frames)}">{audio}{mark}</gap>')
        off += frames
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<fcpxml version="1.9">\n<resources>\n' + "\n".join(res) +
           f'\n</resources>\n<library><event name="ATROPOS"><project name={quoteattr(name)}>'
           f'<sequence format="tl" duration="{fr(off)}" tcStart="0s" tcFormat="NDF"><spine>\n' + "\n".join(spine) +
           '\n</spine></sequence></project></event></library>\n</fcpxml>')
    Path(path).write_text(xml, encoding="utf-8")

# ---------- OpenTimelineIO (optionnel) ----------

def export_otio(segs, medias, path):
    try:
        import opentimelineio as otio
    except ImportError:
        return False
    T, RT = otio.opentime.TimeRange, otio.opentime.RationalTime
    tl = otio.schema.Timeline(name="ATROPOS")
    vt, at = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video), otio.schema.Track(name="A1", kind=otio.schema.TrackKind.Audio)
    for mid, a, b, v in segs:
        m = medias[mid]; rate = m["fps"] if has_video(m) else 48000.0
        b = min(b, m["duration"])
        def clip():
            return otio.schema.Clip(name=m["name"], source_range=T(RT(round(a * rate), rate), RT(round((b - a) * rate), rate)),
                                    media_reference=otio.schema.ExternalReference(
                                        target_url=Path(m["path"]).as_uri(),
                                        available_range=T(RT(0, rate), RT(round(m["duration"] * rate), rate))))
        d = RT(round((b - a) * rate), rate)
        gap = lambda: otio.schema.Gap(source_range=T(RT(0, rate), d))
        at.append(clip() if has_audio(m) else gap())
        vt.append(clip() if v and has_video(m) else gap())
    tl.tracks.extend([vt, at])
    otio.adapters.write_to_file(tl, str(path))
    return True

# ---------- Rapport et protocole de test ----------

def compat_report(segs, medias, warns, fades_on, formats_done):
    gaps = sum(1 for s in segs if not (s[3] and has_video(medias[s[0]])))
    fps = sorted({round(m["fps"], 3) for m in medias.values() if has_video(m)})
    L = ["# Rapport de compatibilité Resolve", "", f"Formats générés : {', '.join(formats_done)}", "",
         "## Transféré (à confirmer par test)", "- Références aux fichiers sources (chemins absolus : relink manuel si les médias bougent)",
         "- Points d'entrée/sortie, durées, ordre des clips, pistes V et A distinctes", "", "## Limites connues"]
    if gaps:
        L.append(f"- {gaps} trou(s) vidéo : l'audio continue sans image. FCPXML : <gap> + <audio> en lane -1 (support par Resolve Free à VÉRIFIER) ; EDL : pas d'événement V.")
    if any(abs(f - round(f)) > 0.01 for f in fps):
        L.append(f"- Cadence fractionnaire {[f for f in fps if abs(f - round(f)) > 0.01]} (ex. 29,97) : l'EDL (non drop-frame) est approximatif, privilégie le FCPXML.")
    if len(fps) > 1:
        L.append(f"- Framerates mélangés {fps} : la timeline prend celui du premier média vidéo. Vérifier la synchro des clips d'un autre fps.")
    noaudio = [m["name"] for m in medias.values() if not has_audio(m)]
    if noaudio:
        L.append(f"- Médias sans piste audio : {', '.join(noaudio)} (aucun événement audio exporté pour eux).")
    L.append("- Fondus audio : " + ("écrits en FCPXML (<adjust-volume>) : import non garanti, à VÉRIFIER" if fades_on else "non exportés (option --fades) ; à ajouter dans Resolve")
             + ". Absents de l'EDL.")
    L += ["- Aucune transition vidéo, vitesse, étalonnage ni effet (hors périmètre V1).",
          "- Timecode de départ : FCPXML 00:00:00:00, EDL 01:00:00:00. À harmoniser selon le comportement observé de Resolve.",
          "- OTIO : écrit seulement si le module est installé ; l'import dans Resolve Free dépend de la version, à VÉRIFIER."]
    if warns:
        L += ["", "## Avertissements du montage"] + [f"- {w}" for w in warns]
    return "\n".join(L) + "\n"

TESTS = """# Protocole de test d'import — DaVinci Resolve Free
Note la version de Resolve et de Windows. Teste chaque format séparément (File > Import > Timeline), dans un projet vierge.

| Contrôle | FCPXML | EDL | OTIO |
|---|---|---|---|
| L'import réussit sans erreur | | | |
| Nombre de clips = attendu | | | |
| Timecode d'entrée/sortie de 3 clips = attendu (`selftest` donne les valeurs) | | | |
| Ordre et positions sur la timeline corrects | | | |
| Image et son synchronisés (bip + compteur du média de test) | | | |
| Trou vidéo : son continu, image vide | | | |
| Médias liés automatiquement (sinon : relink possible ?) | | | |
| Média à framerate différent bien synchronisé | | | |
| Marqueurs « Trou vidéo » présents (FCPXML) | | | |
| Fondus audio présents (FCPXML --fades) | | | |
| Timecode de départ de la timeline | | | |

Décision : retenir le format qui passe le plus de contrôles ; signaler les limites dans l'interface (cahier des charges 6.3).
"""

# ---------- Commandes ----------

def cmd_export(a):
    db = open_db(a.project); vid = current_id(db, a)
    p, segs, _, warns = load(db, vid)
    want = [f.strip() for f in a.formats.split(",") if f.strip()]
    bad = set(want) - {"fcpxml", "edl", "otio"}
    if bad or not want:
        sys.exit(f"Format(s) inconnu(s) : {', '.join(sorted(bad)) or '(aucun)'}. Valeurs possibles : fcpxml, edl, otio.")
    if not segs:
        sys.exit(f"La version {vid} ne contient aucun segment : rien à exporter.")
    all_media = {mid: json.loads(i) for mid, i in db.execute("SELECT id,info FROM media")}
    missing = {s[0] for s in segs} - set(all_media)
    if missing:
        sys.exit(f"Export annulé : média(s) {sorted(missing)} référencé(s) par la version {vid} mais absent(s) du projet.")
    medias = used_media(segs, all_media)  # tout le reste (validation, fps, rapport) ne concerne que le montage exporté
    ref = timeline_ref(segs, medias)
    errs = validate(segs, medias, ref["fps"])
    if errs:
        sys.exit("Export annulé, problèmes détectés :\n  - " + "\n  - ".join(errs))
    out, done = Path(a.project), []
    name = f"ATROPOS v{vid}"
    if "fcpxml" in want:
        export_fcpxml(segs, medias, out / f"resolve_v{vid}.fcpxml", p.get("fade", 0.03), a.fades, name); done.append("fcpxml")
    if "edl" in want:
        export_edl_tracks(segs, medias, ref["fps"], out / f"resolve_v{vid}.edl"); done.append("edl")
    if "otio" in want:
        if export_otio(segs, medias, out / f"resolve_v{vid}.otio"):
            done.append("otio")
        else:
            print("OTIO ignoré : pip install opentimelineio")
    (out / f"resolve_v{vid}_compat.md").write_text(compat_report(segs, medias, warns, a.fades, done), encoding="utf-8")
    if not (out / "TESTS_RESOLVE.md").exists():
        (out / "TESTS_RESOLVE.md").write_text(TESTS, encoding="utf-8")
    print(f"Version {vid} exportée ({', '.join(done)}) dans {out}/ — lis resolve_v{vid}_compat.md")

def cmd_selftest(a):
    """Médias synthétiques (compteur + bip) et timeline de référence : les timecodes attendus sont connus."""
    d = Path(a.dir); d.mkdir(parents=True, exist_ok=True)
    db = open_db(d); db.executescript(SEL_SCHEMA + AC_SCHEMA)
    ids = {}  # nom de fichier -> identifiant réellement attribué dans CETTE base (pas d'hypothèse sur 1 et 2)
    for name, fps, dur, f in [("test_25fps.mp4", 25, 30, 440), ("test_30fps.mp4", 30, 20, 660)]:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={fps}:duration={dur}",
                        "-f", "lavfi", "-i", f"sine=frequency={f}:beep_factor=4:duration={dur}", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / name)], check=True)
        info = probe(d / name)
        db.execute("INSERT INTO media(path,info) VALUES(?,?) ON CONFLICT(path) DO UPDATE SET info=excluded.info",
                   (info["path"], json.dumps(info)))
        ids[name] = db.execute("SELECT id FROM media WHERE path=?", (info["path"],)).fetchone()[0]
    db.commit()
    a25, a30 = ids["test_25fps.mp4"], ids["test_30fps.mp4"]
    names = {v: k for k, v in ids.items()}
    segs = [[a25, 2.0, 5.0, True], [a25, 8.0, 10.0, False], [a30, 4.0, 9.0, True], [a25, 20.0, 25.0, True]]
    save_version(db, "selftest", {"fade": 0.03}, segs, {"kept": 15.0, "segments": 4}, ["Trou vidéo volontaire (segment 1) pour le test."])
    print("Timeline de référence (position = depuis le début de la timeline) :")
    pos = 0.0
    for k, (mid, s, e, v) in enumerate(segs):
        print(f"  seg {k}: {names[mid]}  source {ts(s)}→{ts(e)}  timeline +{ts(pos)}  {'A/V' if v else 'A seul (trou vidéo)'}")
        pos += e - s
    print(f"Lance ensuite : python atropos_export.py export {d} --fades")

def main():
    p = argparse.ArgumentParser(); sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("export"); s.add_argument("project"); s.set_defaults(fn=cmd_export)
    s.add_argument("--version", type=int); s.add_argument("--formats", default="fcpxml,edl,otio"); s.add_argument("--fades", action="store_true")
    s = sp.add_parser("selftest"); s.add_argument("dir"); s.set_defaults(fn=cmd_selftest)
    a = p.parse_args(); a.fn(a)

if __name__ == "__main__":
    sys.exit(main())
