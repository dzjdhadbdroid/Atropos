#!/usr/bin/env python3
"""ATROPOS - lanceur de la chaîne complète en une commande (à placer avec les autres modules).

    python atropos_all.py rushs\\mon_rush.mp4 --out projet --preset max
    python atropos_all.py rushs\\a.mp4 rushs\\b.mp4 --out projet --preset normal --model medium

Preset "max"    : détection la plus fine (Whisper large-v3, pauses dès 0,5 s, échantillonnage vidéo 5 img/s),
                  nettoyage à intensité 1.0, sélection niveau 2, marges serrées. Pensé pour tout voir d'abord,
                  puis régler : rien n'est détruit, chaque génération crée une NOUVELLE version de montage.
Preset "normal" : valeurs par défaut prudentes de chaque module.
Chaque étape peut être relancée seule (voir l'en-tête de chaque module) pour affiner les réglages.
"""
import argparse, subprocess, sys, time
from pathlib import Path

PRESETS = {
    "normal": dict(model="small", noise_db=-35, min_silence=0.8, min_pause=0.8, fps=3, min_len=8, auto_conf=0.8,
                   intensity=0.5, select_level=1, margin=0.15, breath=0.35, hes_tol=0.8),
    "max":    dict(model="large-v3", noise_db=-32, min_silence=0.5, min_pause=0.5, fps=5, min_len=5, auto_conf=0.6,
                   intensity=1.0, select_level=2, margin=0.10, breath=0.25, hes_tol=0.5),
}

def run(label, args, optional=False):
    print(f"\n=== {label} ===", flush=True)
    t = time.time()
    r = subprocess.run([sys.executable, *args])
    print(f"--- {label} : {'ok' if r.returncode == 0 else 'ÉCHEC'} ({time.time() - t:.0f}s)")
    if r.returncode != 0:
        if optional:
            print("    Étape optionnelle ignorée, on continue.")
            return False
        sys.exit(f"Arrêt : l'étape « {label} » a échoué (voir le message ci-dessus).")
    return True

def main():
    p = argparse.ArgumentParser()
    p.add_argument("files", nargs="+"); p.add_argument("--out", default="projet")
    p.add_argument("--preset", choices=list(PRESETS), default="max")
    p.add_argument("--model", help="remplace le modèle Whisper du preset (ex. medium si large-v3 est trop lent)")
    p.add_argument("--lang", default="fr")
    a = p.parse_args()
    c = dict(PRESETS[a.preset]); c["model"] = a.model or c["model"]
    for f in a.files:
        if not Path(f).is_file():
            sys.exit(f"Fichier introuvable : {f}")
    proj = a.out
    run("1/8 Import + silences", ["atropos_engine.py", *a.files, "--out", proj, "--noise-db", str(c["noise_db"]),
                                  "--min-silence", str(c["min_silence"]), "--margin", str(c["margin"])])
    run("2/8 Derush audio (parole, défauts)", ["atropos_derush.py", "analyze", proj, "--model", c["model"], "--lang", a.lang,
                                              "--min-pause", str(c["min_pause"])])
    run("3/8 Analyse vidéo", ["atropos_video.py", "analyze", proj, "--sample-fps", str(c["fps"])], optional=True)
    run("4/8 Sélection des passages", ["atropos_select.py", "analyze", proj, "--min-len", str(c["min_len"])], optional=True)
    run("5/8 Décisions automatiques sûres", ["atropos_derush.py", "auto", proj, "--min-confidence", str(c["auto_conf"])])
    run("6/8 Auto Cut Hybrid", ["atropos_autocut.py", "generate", proj, "--mode", "hybrid", "--intensity", str(c["intensity"]),
                                "--select-level", str(c["select_level"]), "--margin", str(c["margin"]), "--breath", str(c["breath"]),
                                "--min-silence", str(c["min_silence"]), "--hesitation-tolerance", str(c["hes_tol"]),
                                "--label", f"preset {a.preset}"])
    run("7/8 Résumé du montage", ["atropos_autocut.py", "show", proj])
    run("8/8 Export Resolve", ["atropos_export.py", "export", proj, "--fades"])
    print(f"\nTerminé. Dans {proj}\\ : resolve_vN.fcpxml / .edl.")
    print(f"Pour voir le résultat : python atropos_autocut.py preview {proj}   (génère preview_vN.mp4)")
    print(f"Pour voir les suggestions : python atropos_derush.py list {proj}  /  python atropos_select.py list {proj} --sort score")

if __name__ == "__main__":
    sys.exit(main())
