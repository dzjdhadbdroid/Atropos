import { useCallback, useEffect, useRef, useState } from "react";
import { convertFileSrc } from "@tauri-apps/api/core";
import { ask, message, open } from "@tauri-apps/plugin-dialog";
import { api, envStatus, getPaths, job, loadSettings, onLog, reveal, saveSettings, setupStep } from "./api";
import type { Env, FileRow, Media, Paths, Project, ReviewData, ReviewItem, Settings, VersionDetail, Versions } from "./api";
import "./App.css";

type Exec = (label: string, args: string[], env?: Record<string, string>) => Promise<boolean>;
type Ctx = { s: Settings; root: string; exec: Exec; busy: string; tick: number; step: number; pct: number; apiKey: string; analyze: (files: string[], dir: string) => Promise<void> };
type StyleKey = "naturel" | "equilibre" | "serre";

const PIPE = "Analyse de vos vidéos";
const MEDIA_EXT = ["mp4", "mov", "mkv", "avi", "wav", "mp3", "aac"];
const PHASES = ["Lecture des vidéos", "Écoute et transcription", "Analyse des images", "Choix des meilleurs passages", "Repérage des coupes", "Montage automatique", "Finalisation", "Préparation de l'export"];
const STYLES: Record<StyleKey, { label: string; hint: string; args: string[] }> = {
  naturel: { label: "Naturel", hint: "Garde les respirations et les pauses", args: ["--intensity", "0.3", "--select-level", "0", "--min-silence", "1.0", "--hesitation-tolerance", "1.2", "--breath", "0.45", "--margin", "0.2"] },
  equilibre: { label: "Équilibré", hint: "Retire les longueurs évidentes", args: ["--intensity", "0.5", "--select-level", "1", "--min-silence", "0.8", "--hesitation-tolerance", "0.8", "--breath", "0.35", "--margin", "0.15"] },
  serre: { label: "Serré", hint: "Montage dynamique, coupe davantage", args: ["--intensity", "0.9", "--select-level", "2", "--min-silence", "0.5", "--hesitation-tolerance", "0.5", "--breath", "0.25", "--margin", "0.1"] },
};
const sep = "\\";
const tc = (t: number) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
const baseName = (p: string) => p.split(/[\\/]/).pop() ?? p;

export default function App() {
  const [s, setS] = useState<Settings>(loadSettings);
  const [P, setP] = useState<Paths | null>(null);
  const [env, setEnv] = useState<Env | null>(null);
  const [repair, setRepair] = useState(false);
  const [proj, setProj] = useState<Project | null>(null);
  const [log, setLog] = useState<string[]>([]);
  const [busy, setBusy] = useState("");
  const [pct, setPct] = useState(0);
  const [step, setStep] = useState(0);
  const [tick, setTick] = useState(0);
  const [apiKey, setApiKey] = useState(""); // gardée en mémoire seulement
  const [panel, setPanel] = useState<"" | "settings" | "log">("");

  const push = useCallback((l: string) => setLog((p) => [...p.slice(-300), l]), []);
  useEffect(() => saveSettings(s), [s]);
  useEffect(() => {
    getPaths().then(setP).catch((e) => push(String(e)));
    envStatus().then(setEnv).catch((e) => push(String(e)));
  }, [push]);
  useEffect(() => {
    let un: (() => void) | undefined;
    onLog((l) => {
      push(l);
      const st = l.match(/=== (\d+)\/(\d+) /);
      if (st) { setStep(Number(st[1])); setPct(0); return; }
      const m = l.match(/(\d{1,3}) ?%/);
      if (m) setPct(Math.min(100, Number(m[1])));
    }).then((f) => { un = f; });
    return () => un?.();
  }, [push]);

  const exec: Exec = useCallback(async (label, args, extraEnv = {}) => {
    setBusy(label); setPct(0); setStep(0); push(`▶ ${label}`);
    try {
      await job(args, extraEnv);
      push("✔ terminé");
      return true;
    } catch (e) {
      push(`✘ ${String(e)}`);
      return false;
    } finally {
      setBusy(""); setTick((t) => t + 1);
    }
  }, [push]);

  const analyze = useCallback(async (files: string[], dir: string) => {
    const model = s.model ? ["--model", s.model] : [];
    const ok = await exec(PIPE, ["atropos_all.py", ...files, "--out", dir, "--preset", "normal", "--lang", s.lang, ...model]);
    if (ok) await exec("Préparation de l'aperçu", ["atropos_autocut.py", "preview", dir]);
  }, [exec, s.model, s.lang]);

  const root = s.root || P?.root || "";
  const ready = !!env && env.scripts && env.python && env.venv && env.packages && env.ffmpeg;
  if (!env || !P) return <div className="center-screen"><h1>ATROPOS</h1><p>Un instant…</p></div>;
  if (!ready || repair) return <Setup env={env} setEnv={setEnv} push={push} log={log} onDone={() => setRepair(false)} />;

  const ctx: Ctx = { s, root, exec, busy, tick, step, pct, apiKey, analyze };
  return (
    <div className="app">
      <header>
        <b className="logo" onClick={() => setProj(null)}>ATROPOS</b>
        <span className="tag">Cut the noise. Keep the story.</span>
        <button className="ghost" title="Paramètres" onClick={() => setPanel("settings")}>⚙</button>
      </header>
      <main>
        {proj ? <ProjectView {...ctx} proj={proj} onBack={() => setProj(null)} /> : <Home {...ctx} onOpen={setProj} />}
      </main>
      {busy && (
        <div className="statusbar">
          <span>⏳ {busy}…</span>
          <button className="ghost" onClick={() => setPanel(panel === "log" ? "" : "log")}>Détails</button>
        </div>
      )}
      {panel === "log" && <pre className="logpanel">{log.join("\n") || "Aucun détail pour l'instant."}</pre>}
      {panel === "settings" && (
        <Settings_ s={s} setS={setS} root={root} apiKey={apiKey} setApiKey={setApiKey} onClose={() => setPanel("")} onRepair={() => { setPanel(""); setRepair(true); }} />
      )}
    </div>
  );
}

/* ---------- Première installation ---------- */
function Setup({ env, setEnv, push, log, onDone }: { env: Env; setEnv: (e: Env) => void; push: (l: string) => void; log: string[]; onDone: () => void }) {
  const [busy, setBusy] = useState("");
  const rows: [string, boolean][] = [["Modules ATROPOS", env.scripts], ["Python", env.python], ["Environnement d'analyse", env.venv], ["Outils d'analyse (transcription, images)", env.packages], ["FFmpeg (vidéo)", env.ffmpeg]];
  const all = rows.every(([, ok]) => ok);
  const installAll = async () => {
    const order: [string, keyof Env, string][] = [["python", "python", "Installation de Python"], ["venv", "venv", "Création de l'environnement"],
      ["packages", "packages", "Installation des outils d'analyse (plusieurs minutes)"], ["ffmpeg", "ffmpeg", "Installation de FFmpeg"]];
    let e = env;
    for (const [stepName, key, label] of order) {
      if (e[key]) continue;
      setBusy(label); push(`▶ ${label}`);
      try { await setupStep(stepName); } catch (err) { push(`✘ ${String(err)}`); }
      e = await envStatus(); setEnv(e);
      if (!e[key]) { push(`⚠ « ${label} » n'est pas détecté. Fermez puis rouvrez ATROPOS, et relancez la préparation.`); break; }
    }
    setBusy("");
  };
  return (
    <div className="center-screen">
      <h1>ATROPOS</h1>
      <h2>Préparation (une seule fois)</h2>
      <p>ATROPOS installe tout seul ce dont il a besoin. Il faut une connexion Internet, et Windows peut demander une autorisation.</p>
      <ul className="checks">{rows.map(([label, ok]) => <li key={label} className={ok ? "ok" : ""}>{ok ? "✔" : "○"} {label}</li>)}</ul>
      {all ? <button className="primary" onClick={onDone}>Commencer</button>
        : <button className="primary" disabled={!!busy} onClick={installAll}>{busy ? `⏳ ${busy}…` : "Préparer ATROPOS"}</button>}
      {!all && !busy && <button className="ghost" onClick={() => envStatus().then(setEnv)}>Vérifier à nouveau</button>}
      <details><summary>Détails techniques</summary><pre className="setup-log">{log.slice(-60).join("\n")}</pre></details>
    </div>
  );
}

/* ---------- Accueil ---------- */
function Home({ s, root, busy, tick, analyze, onOpen }: Ctx & { onOpen: (p: Project) => void }) {
  const [list, setList] = useState<Project[]>([]);
  useEffect(() => { api<Project[]>(["projects", root]).then(setList).catch(() => setList([])); }, [root, tick]);
  const create = async () => {
    const files = await open({ multiple: true, filters: [{ name: "Vidéos et audios", extensions: MEDIA_EXT }] });
    if (!files || !(files as string[]).length) return;
    const picked = files as string[];
    const stem = baseName(picked[0]).replace(/\.[^.]+$/, "");
    const stamp = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "");
    const dir = `${root}${sep}${stem}_${stamp}`;
    onOpen({ name: stem, dir, media: picked.length, duration: 0, analysed: 0, versions: 0 });
    await analyze(picked, dir);
  };
  const status = (p: Project) => (p.versions > 0 ? "Montage prêt" : p.analysed > 0 ? "Analyse terminée" : "À terminer");
  return (
    <div className="home">
      <div className="hero">
        <h1>Du rush brut à un premier montage</h1>
        <p>Choisissez vos vidéos : ATROPOS les écoute, les regarde, retire les longueurs et vous propose un montage à vérifier. Vos fichiers d'origine ne sont jamais modifiés.</p>
        <button className="primary big" disabled={!!busy} onClick={create}>＋ Nouveau montage</button>
        <p className="dim">Choisissez une ou plusieurs vidéos (MP4, MOV, MKV…) ou fichiers audio.</p>
      </div>
      {s.lang !== "fr" && <p className="dim">Langue des vidéos : {s.lang}</p>}
      {list.length > 0 && <h3>Mes montages</h3>}
      <div className="grid">
        {list.map((p) => (
          <div key={p.dir} className="tile" onClick={() => onOpen(p)}>
            <b>{p.name}</b>
            <span>{p.media} fichier(s) · {tc(p.duration)}</span>
            <span className={`chip ${p.versions > 0 ? "ok" : ""}`}>{status(p)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ---------- Projet : progression, puis résultat ---------- */
function ProjectView(c: Ctx & { proj: Project; onBack: () => void }) {
  const { proj, busy, step, pct, tick, s, exec, analyze, apiKey, onBack } = c;
  const dir = proj.dir;
  const [vers, setVers] = useState<Versions | null>(null);
  const [det, setDet] = useState<VersionDetail | null>(null);
  const [media, setMedia] = useState<Media[]>([]);
  const [files, setFiles] = useState<FileRow[]>([]);
  const [review, setReview] = useState<ReviewData | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [style, setStyle] = useState<StyleKey>("equilibre");
  const [dirty, setDirty] = useState(false);
  const [mode, setMode] = useState<"montage" | "original">("montage");
  const [origId, setOrigId] = useState<number | null>(null);
  const [exported, setExported] = useState("");
  const vref = useRef<HTMLVideoElement>(null);
  const seekTo = useRef<number | null>(null);
  const cur = vers?.current ?? null;

  useEffect(() => {
    if (busy === PIPE) return;
    let dead = false;
    Promise.all([api<Versions>(["versions", dir]), api<Media[]>(["project", dir]), api<FileRow[]>(["files", dir]), api<ReviewData>(["review", dir])])
      .then(([v, m, f, r]) => { if (!dead) { setVers(v); setMedia(m); setFiles(f); setReview(r); setLoaded(true); } })
      .catch(() => { if (!dead) setLoaded(true); });
    return () => { dead = true; };
  }, [dir, tick, busy]);
  useEffect(() => {
    if (cur === null) { setDet(null); return; }
    api<VersionDetail>(["version", dir, String(cur)]).then((d) => {
      setDet(d);
      if (d.label.startsWith("style ")) setStyle((d.label.slice(6) as StyleKey) in STYLES ? (d.label.slice(6) as StyleKey) : "equilibre");
    }).catch(() => setDet(null));
  }, [dir, cur, tick]);

  if (busy === PIPE) return <Progress step={step} pct={pct} />;
  if (!loaded) return <div className="center-screen"><p>Chargement…</p></div>;

  const model = s.model ? ["--model", s.model] : [];
  if (cur === null) {
    return (
      <div className="center-screen">
        <button className="ghost back" onClick={onBack}>← Mes montages</button>
        <h2>{proj.name}</h2>
        {media.length ? (
          <>
            <p>L'analyse n'est pas terminée.</p>
            <button className="primary" disabled={!!busy} onClick={() => analyze(media.map((m) => m.path), dir)}>Reprendre l'analyse</button>
            <span className="dim">{model.length ? "" : "Les parties déjà analysées ne sont pas refaites."}</span>
          </>
        ) : <p>L'import n'a pas abouti. Retournez à l'accueil et choisissez à nouveau vos vidéos.</p>}
      </div>
    );
  }

  const prev = files.find((f) => f.name === `preview_v${cur}.mp4`);
  const orig = media.find((m) => m.id === origId) ?? media[0];
  const src = mode === "montage" ? (prev ? convertFileSrc(prev.path) : "") : orig ? convertFileSrc(orig.path) : "";
  const st = det?.stats;

  const goTo = (it: ReviewItem) => {
    seekTo.current = Math.max(0, it.start - 1);
    if (mode === "original" && orig?.id === it.media_id && vref.current) { vref.current.currentTime = seekTo.current; seekTo.current = null; void vref.current.play(); return; }
    setOrigId(it.media_id); setMode("original");
  };
  const decide = async (it: ReviewItem, d: "cut" | "keep") => {
    await api(["decide", dir, "issue", String(it.id), d]);
    setReview((r) => (r ? { ...r, items: r.items.filter((x) => x.id !== it.id) } : r));
    setDirty(true);
  };
  const update = async () => {
    if (await exec("Mise à jour du montage", ["atropos_autocut.py", "generate", dir, ...STYLES[style].args, "--label", `style ${style}`]))
      await exec("Préparation de l'aperçu", ["atropos_autocut.py", "preview", dir]);
    setDirty(false); setMode("montage");
  };
  const makePreview = () => exec("Préparation de l'aperçu", ["atropos_autocut.py", "preview", dir]);
  const undo = async () => { await exec("Retour en arrière", ["atropos_autocut.py", "undo", dir]); setDirty(false); };
  const doExport = async () => {
    if (!(await exec("Export pour DaVinci Resolve", ["atropos_export.py", "export", dir, "--fades"]))) return;
    const f = await api<FileRow[]>(["files", dir]);
    const hit = f.find((x) => x.name === `resolve_v${cur}.fcpxml`) ?? f.find((x) => x.name.startsWith("resolve_v") && x.name.endsWith(".fcpxml"));
    setExported(hit?.path ?? "");
  };
  const cloud = async () => {
    if (!apiKey) { await message("Ajoutez d'abord votre clé API dans les paramètres (⚙).", { title: "Clé API manquante", kind: "info" }); return; }
    const ok = await ask("Seul le TEXTE des transcriptions sera envoyé à l'API Anthropic. Aucune vidéo ni aucun son ne quitte votre ordinateur. Continuer ?",
      { title: "Envoi vers le cloud", kind: "warning", okLabel: "Envoyer", cancelLabel: "Annuler" });
    if (!ok) return;
    await exec("Autorisation du cloud", ["atropos_select.py", "consent", dir, "on"]);
    if (await exec("Analyse du contenu (cloud)", ["atropos_select.py", "analyze", dir, "--cloud", "--yes"], { ANTHROPIC_API_KEY: apiKey })) setDirty(true);
  };

  const items = review?.items ?? [];
  return (
    <div className="project">
      <div className="topline">
        <button className="ghost" onClick={onBack}>← Mes montages</button>
        <h2>{proj.name}</h2>
      </div>
      <div className="cols">
        <section className="left">
          <div className="seg">
            <button className={mode === "montage" ? "on" : ""} onClick={() => setMode("montage")}>Montage proposé</button>
            <button className={mode === "original" ? "on" : ""} onClick={() => setMode("original")}>Vidéo d'origine</button>
          </div>
          {src ? <video ref={vref} key={src} src={src} controls onLoadedMetadata={() => { if (seekTo.current !== null && vref.current) { vref.current.currentTime = seekTo.current; seekTo.current = null; void vref.current.play(); } }} />
            : <div className="noprev"><p>L'aperçu du montage n'est pas encore prêt.</p><button className="primary" disabled={!!busy} onClick={makePreview}>Préparer l'aperçu</button></div>}
          {st?.original !== undefined && (
            <p className="summary"><b>{tc(st.original)}</b> d'origine → <b>{tc(st.kept)}</b> après montage <span className="chip ok">−{st.removed_pct} %</span></p>
          )}
          <h3>Style du montage</h3>
          <div className="styles">
            {(Object.keys(STYLES) as StyleKey[]).map((k) => (
              <button key={k} className={style === k ? "on" : ""} onClick={() => { setStyle(k); setDirty(true); }}>
                <b>{STYLES[k].label}</b><span>{STYLES[k].hint}</span>
              </button>
            ))}
          </div>
          {dirty && <button className="primary" disabled={!!busy} onClick={update}>Mettre à jour le montage</button>}
        </section>
        <section className="right">
          <h3>À vérifier {items.length > 0 && <span className="chip">{review?.total}</span>}</h3>
          {items.length === 0 && <p className="dim">Rien à vérifier : ATROPOS a pu trancher seul. Regardez le montage, puis exportez.</p>}
          <div className="reviews">
            {items.map((it) => (
              <div key={it.id} className="rev">
                <div onClick={() => goTo(it)} className="revbody">
                  <b>{it.label}</b>
                  <span>{it.media} · {tc(it.start)}</span>
                  {it.text && !it.text.startsWith("[") && <em>« {it.text.slice(0, 80)} »</em>}
                </div>
                <div className="row">
                  <button onClick={() => decide(it, "keep")}>Garder</button>
                  <button onClick={() => decide(it, "cut")}>Couper</button>
                </div>
              </div>
            ))}
          </div>
          <h3>Exporter</h3>
          <button className="primary big" disabled={!!busy || dirty} onClick={doExport}>Exporter pour DaVinci Resolve</button>
          {dirty && <p className="dim">Mettez d'abord le montage à jour pour exporter vos derniers changements.</p>}
          {exported && (
            <div className="done">
              <b>✔ Fichier prêt</b>
              <ol><li>Ouvrez DaVinci Resolve.</li><li>Menu <i>Fichier → Importer → Timeline</i>.</li><li>Choisissez le fichier exporté.</li></ol>
              <button onClick={() => reveal(exported)}>Afficher le fichier</button>
            </div>
          )}
          <details>
            <summary>Options avancées</summary>
            <div className="row">
              <button disabled={!!busy} onClick={undo}>Annuler le dernier changement</button>
              <button disabled={!!busy} onClick={cloud}>Analyser le contenu avec le cloud</button>
            </div>
            {det && det.warnings.length > 0 && <ul className="warns">{det.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>}
          </details>
        </section>
      </div>
    </div>
  );
}

function Progress({ step, pct }: { step: number; pct: number }) {
  const overall = Math.min(100, Math.round((((Math.max(step, 1) - 1) + pct / 100) / PHASES.length) * 100));
  return (
    <div className="center-screen">
      <h2>ATROPOS prépare votre montage</h2>
      <p>Cela prend quelques minutes. Vous pouvez laisser la fenêtre ouverte.</p>
      <div className="bigbar"><div style={{ width: `${overall}%` }} /></div>
      <b>{overall} %</b>
      <ol className="phases">
        {PHASES.map((p, i) => <li key={p} className={i + 1 < step ? "done" : i + 1 === step ? "now" : ""}>{i + 1 < step ? "✔" : i + 1 === step ? "⏳" : "○"} {p}</li>)}
      </ol>
    </div>
  );
}

/* ---------- Paramètres ---------- */
function Settings_({ s, setS, root, apiKey, setApiKey, onClose, onRepair }: { s: Settings; setS: (s: Settings) => void; root: string; apiKey: string; setApiKey: (k: string) => void; onClose: () => void; onRepair: () => void }) {
  const pick = async () => { const d = await open({ directory: true }); if (typeof d === "string") setS({ ...s, root: d }); };
  return (
    <div className="modal" onClick={onClose}>
      <div className="dialog" onClick={(e) => e.stopPropagation()}>
        <h2>Paramètres</h2>
        <label>Langue parlée dans les vidéos<select value={s.lang} onChange={(e) => setS({ ...s, lang: e.target.value })}><option value="fr">Français</option><option value="en">Anglais</option><option value="es">Espagnol</option><option value="de">Allemand</option></select></label>
        <label>Précision de la transcription
          <select value={s.model} onChange={(e) => setS({ ...s, model: e.target.value })}>
            <option value="">Standard (recommandé)</option><option value="medium">Élevée (plus lent)</option><option value="large-v3">Maximale (très lent, gros téléchargement)</option>
          </select>
        </label>
        <label>Dossier des montages<input value={root} onChange={(e) => setS({ ...s, root: e.target.value })} /></label>
        <div className="row"><button onClick={pick}>Parcourir…</button><button onClick={() => setS({ ...s, root: "" })}>Dossier par défaut</button></div>
        <label>Clé API Anthropic (facultatif, analyse du contenu ; gardée en mémoire jusqu'à la fermeture)<input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} /></label>
        <div className="row"><button onClick={onRepair}>Vérifier l'installation</button><button className="primary" onClick={onClose}>Fermer</button></div>
      </div>
    </div>
  );
}
