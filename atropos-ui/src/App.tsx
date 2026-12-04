import { useCallback, useEffect, useRef, useState } from "react";
import { convertFileSrc } from "@tauri-apps/api/core";
import { ask, message, open } from "@tauri-apps/plugin-dialog";
import { api, envStatus, getPaths, job, loadSettings, onLog, saveSettings, setupStep } from "./api";
import type { DerushData, Env, FileRow, Media, Paths, Project, Settings, VersionDetail, Versions } from "./api";
import "./App.css";

type Tab = "accueil" | "projets" | "derush" | "autocut" | "export" | "parametres";
type Exec = (label: string, args: string[], env?: Record<string, string>) => Promise<boolean>;
type Ctx = { s: Settings; root: string; proj: Project | null; exec: Exec; tick: number; busy: string; apiKey: string };

const TABS: [Tab, string][] = [["accueil", "Accueil"], ["projets", "Projets"], ["derush", "Derush"], ["autocut", "Auto Cut"], ["export", "Export"], ["parametres", "Paramètres"]];
const MEDIA_EXT = ["mp4", "mov", "mkv", "avi", "wav", "mp3", "aac"];
const tc = (t: number) => `${String(Math.floor(t / 60)).padStart(2, "0")}:${(t % 60).toFixed(1).padStart(4, "0")}`;
const sep = "\\";
const whisper = (s: Settings) => s.model || "small";

export default function App() {
  const [s, setS] = useState<Settings>(loadSettings);
  const [P, setP] = useState<Paths | null>(null);
  const [env, setEnv] = useState<Env | null>(null);
  const [repair, setRepair] = useState(false);
  const [tab, setTab] = useState<Tab>("accueil");
  const [proj, setProj] = useState<Project | null>(null);
  const [log, setLog] = useState<string[]>([]);
  const [busy, setBusy] = useState("");
  const [pct, setPct] = useState(0);
  const [step, setStep] = useState("");
  const [tick, setTick] = useState(0);
  const [apiKey, setApiKey] = useState(""); // clé API : gardée en mémoire seulement, jamais enregistrée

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
      const st = l.match(/=== (\d+)\/(\d+) (.*) ===/);
      if (st) { setStep(`Étape ${st[1]}/${st[2]} : ${st[3]}`); setPct(0); return; }
      const m = l.match(/(\d{1,3}) ?%/);
      if (m) setPct(Math.min(100, Number(m[1])));
    }).then((f) => { un = f; });
    return () => un?.();
  }, [push]);

  const exec: Exec = useCallback(async (label, args, extraEnv = {}) => {
    setBusy(label); setPct(0); setStep(""); push(`▶ ${label}`);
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

  const root = s.root || P?.root || "";
  const ready = !!env && env.scripts && env.python && env.venv && env.packages && env.ffmpeg;
  if (!env || !P) return <div className="center-screen"><h1>ATROPOS</h1><p>Vérification de l'installation…</p></div>;
  if (!ready || repair) return <Setup env={env} setEnv={setEnv} push={push} log={log} onDone={() => setRepair(false)} />;

  const ctx: Ctx = { s, root, proj, exec, tick, busy, apiKey };
  return (
    <div className="app">
      <header>
        <div className="brand"><b>ATROPOS</b><span>Cut the noise. Keep the story.</span></div>
        <nav>{TABS.map(([k, label]) => <button key={k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}>{label}</button>)}</nav>
        <div className="proj">{proj ? `Projet : ${proj.name}` : "Aucun projet ouvert"}</div>
      </header>
      <main>
        {tab === "accueil" && <Home {...ctx} go={setTab} />}
        {tab === "projets" && <Projects {...ctx} onOpen={(p) => { setProj(p); setTab("derush"); }} />}
        {tab === "derush" && <Derush {...ctx} />}
        {tab === "autocut" && <AutoCut {...ctx} />}
        {tab === "export" && <Export {...ctx} />}
        {tab === "parametres" && <SettingsView {...ctx} setS={setS} apiKey={apiKey} setApiKey={setApiKey} onRepair={() => setRepair(true)} />}
      </main>
      <footer>
        <div className="status">
          <span>{busy ? `⏳ ${busy}${step ? ` — ${step}` : ""}` : "Prêt"}</span>
          <button onClick={() => setLog([])}>Effacer</button>
        </div>
        {busy && <div className="progress"><div style={{ width: `${pct}%` }} /></div>}
        <pre>{log.length ? log.join("\n") : "Journal des opérations."}</pre>
      </footer>
    </div>
  );
}

/* ---------- Installation guidée (premier lancement) ---------- */
function Setup({ env, setEnv, push, log, onDone }: { env: Env; setEnv: (e: Env) => void; push: (l: string) => void; log: string[]; onDone: () => void }) {
  const [busy, setBusy] = useState("");
  const rows: [string, boolean][] = [
    ["Modules ATROPOS", env.scripts], ["Python 3.10 à 3.12", env.python], ["Environnement isolé d'ATROPOS", env.venv],
    ["Bibliothèques d'analyse (Whisper, OpenCV, Silero…)", env.packages], ["FFmpeg (traitement vidéo)", env.ffmpeg],
  ];
  const all = rows.every(([, ok]) => ok);
  const installAll = async () => {
    const order: [string, keyof Env, string][] = [["python", "python", "Installation de Python"], ["venv", "venv", "Création de l'environnement"],
      ["packages", "packages", "Installation des bibliothèques (plusieurs minutes)"], ["ffmpeg", "ffmpeg", "Installation de FFmpeg"]];
    let e = env;
    for (const [stepName, key, label] of order) {
      if (e[key]) continue;
      setBusy(label); push(`▶ ${label}`);
      try { await setupStep(stepName); } catch (err) { push(`✘ ${String(err)}`); }
      e = await envStatus(); setEnv(e);
      if (!e[key]) {
        push(`⚠ « ${label} » n'est pas détecté. Ferme puis rouvre ATROPOS (Windows doit parfois recharger ses chemins), puis relance l'installation.`);
        break;
      }
    }
    setBusy("");
  };
  return (
    <div className="center-screen">
      <h1>ATROPOS</h1>
      <p>Première installation : ATROPOS prépare tout seul son environnement d'analyse. Une connexion Internet est nécessaire, et Windows peut demander une autorisation.</p>
      <ul className="checks">{rows.map(([label, ok]) => <li key={label} className={ok ? "ok" : "ko"}>{ok ? "✔" : "○"} {label}</li>)}</ul>
      <div className="row">
        <button disabled={!!busy || all} onClick={installAll}>{busy ? `⏳ ${busy}…` : "Installer automatiquement ce qui manque"}</button>
        <button disabled={!!busy} onClick={() => envStatus().then(setEnv)}>Revérifier</button>
        {all && <button onClick={onDone}>Continuer</button>}
      </div>
      <pre className="setup-log">{log.slice(-60).join("\n")}</pre>
    </div>
  );
}

/* ---------- Accueil ---------- */
function Home({ s, proj, exec, busy, go }: Ctx & { go: (t: Tab) => void }) {
  const analyze = async () => {
    if (!proj) return;
    await exec("Derush audio", ["atropos_derush.py", "analyze", proj.dir, "--model", whisper(s), "--lang", s.lang]);
    await exec("Analyse vidéo", ["atropos_video.py", "analyze", proj.dir]);
    await exec("Sélection des passages", ["atropos_select.py", "analyze", proj.dir]);
  };
  return (
    <section className="card">
      <h2>Du rush brut à une première timeline</h2>
      <p>L'intelligence artificielle propose, vous décidez. Les rushs originaux ne sont jamais modifiés.</p>
      <ol>
        <li>Dans Projets : donnez un nom, choisissez vos rushs, lancez « Importer et tout analyser ».</li>
        <li>Dans Derush : relisez la transcription et validez les suggestions.</li>
        <li>Dans Auto Cut : générez le montage, prévisualisez-le, ajustez.</li>
        <li>Dans Export : récupérez la timeline pour DaVinci Resolve.</li>
      </ol>
      <div className="row">
        <button onClick={() => go("projets")}>Projets</button>
        <button disabled={!proj || !!busy} onClick={analyze}>Relancer l'analyse du projet ouvert</button>
      </div>
    </section>
  );
}

/* ---------- Projets ---------- */
function Projects({ s, root, exec, tick, busy, onOpen }: Ctx & { onOpen: (p: Project) => void }) {
  const [list, setList] = useState<Project[]>([]);
  const [name, setName] = useState("");
  const [preset, setPreset] = useState(s.preset);
  const [err, setErr] = useState("");
  useEffect(() => {
    api<Project[]>(["projects", root]).then(setList).catch((e) => setErr(String(e)));
  }, [root, tick]);
  const start = async (full: boolean) => {
    if (!name.trim()) return;
    const files = await open({ multiple: true, filters: [{ name: "Médias", extensions: MEDIA_EXT }] });
    if (!files) return;
    const dir = `${root}${sep}${name.trim()}`;
    const picked = files as string[];
    if (full) {
      const model = s.model ? ["--model", s.model] : [];
      await exec("Import et analyse complète", ["atropos_all.py", ...picked, "--out", dir, "--preset", preset, "--lang", s.lang, ...model]);
    } else {
      await exec("Import des rushs", ["atropos_engine.py", ...picked, "--out", dir]);
    }
    setName("");
  };
  return (
    <section className="card">
      <h2>Projets</h2>
      <p className="dim">Dossier des projets : {root}</p>
      <div className="row">
        <input placeholder="Nom du nouveau projet" value={name} onChange={(e) => setName(e.target.value)} />
        <select value={preset} onChange={(e) => setPreset(e.target.value as Settings["preset"])}>
          <option value="normal">Réglages prudents</option>
          <option value="max">Maximum (plus lent, plus agressif)</option>
        </select>
      </div>
      <div className="row">
        <button disabled={!name.trim() || !!busy} onClick={() => start(true)}>Importer et tout analyser</button>
        <button disabled={!name.trim() || !!busy} onClick={() => start(false)}>Importer seulement</button>
      </div>
      {err && <p className="warn">{err}</p>}
      <div className="grid">
        {list.map((p) => (
          <div key={p.dir} className="tile" onClick={() => onOpen(p)}>
            <b>{p.name}</b>
            <span>{p.media} média(s) · {tc(p.duration)} de rushs</span>
            <span>Analyse : {p.analysed}/{p.media} · {p.versions} version(s) de montage</span>
          </div>
        ))}
        {!list.length && <p>Aucun projet pour l'instant.</p>}
      </div>
    </section>
  );
}

/* ---------- Derush ---------- */
function Derush({ s, proj, exec, tick, busy, apiKey }: Ctx) {
  const [media, setMedia] = useState<Media[]>([]);
  const [mid, setMid] = useState<number | null>(null);
  const [data, setData] = useState<DerushData | null>(null);
  const [panel, setPanel] = useState<"issues" | "passages">("issues");
  const [q, setQ] = useState("");
  const vref = useRef<HTMLVideoElement>(null);
  const cur = media.find((m) => m.id === mid) ?? null;

  const reload = useCallback(() => {
    if (!proj) return;
    api<Media[]>(["project", proj.dir]).then((m) => { setMedia(m); setMid((c) => c ?? m[0]?.id ?? null); });
    if (mid !== null) api<DerushData>(["derush", proj.dir, String(mid)]).then(setData);
  }, [proj, mid]);
  useEffect(reload, [reload, tick]);

  const seek = (t: number) => { if (vref.current) { vref.current.currentTime = t; void vref.current.play(); } };
  const decide = async (kind: "issue" | "passage", id: number, d: string) => {
    if (!proj) return;
    await api(["decide", proj.dir, kind, String(id), d]);
    reload();
  };
  const cloud = async () => {
    if (!proj) return;
    if (!apiKey) { await message("Saisissez d'abord votre clé API Anthropic dans l'onglet Paramètres.", { title: "Clé API manquante", kind: "info" }); return; }
    const ok = await ask("Seul le TEXTE des transcriptions sera envoyé à l'API Anthropic. Aucun fichier vidéo ou audio ne quitte l'ordinateur. Continuer ?",
      { title: "Envoi vers le cloud", kind: "warning", okLabel: "Envoyer", cancelLabel: "Annuler" });
    if (!ok) return;
    await exec("Autorisation du cloud", ["atropos_select.py", "consent", proj.dir, "on"]);
    await exec("Analyse sémantique (cloud)", ["atropos_select.py", "analyze", proj.dir, "--cloud", "--yes"], { ANTHROPIC_API_KEY: apiKey });
  };
  if (!proj) return <section className="card"><p>Ouvrez d'abord un projet (onglet Projets).</p></section>;
  const hits = (a: number, b: number) => data?.issues.filter((i) => i.start < b && i.end > a) ?? [];
  const ql = q.trim().toLowerCase();

  return (
    <div className="derush">
      <aside>
        <h3>Médias</h3>
        {media.map((m) => (
          <div key={m.id} className={`item ${m.id === mid ? "on" : ""}`} onClick={() => setMid(m.id)}>
            <b>{m.name}</b>
            <span>{tc(m.duration)} · {m.width ? `${m.width}×${m.height}` : "audio"} · {m.fps.toFixed(2)} i/s</span>
            <span>{m.words ? `${m.issues} défauts (${m.pending} à traiter)` : "non analysé"}</span>
          </div>
        ))}
        <button disabled={!!busy} onClick={() => exec("Derush audio", ["atropos_derush.py", "analyze", proj.dir, "--model", whisper(s), "--lang", s.lang])}>Analyser l'audio</button>
        <button disabled={!!busy} onClick={() => exec("Analyse vidéo", ["atropos_video.py", "analyze", proj.dir])}>Analyser la vidéo</button>
        <button disabled={!!busy} onClick={() => exec("Sélection des passages", ["atropos_select.py", "analyze", proj.dir])}>Sélectionner les passages</button>
        <button disabled={!!busy} onClick={cloud}>Analyse sémantique (cloud)</button>
        {!apiKey && <span className="dim">Cloud : saisissez votre clé API dans Paramètres.</span>}
      </aside>
      <section className="center">
        {cur?.width ? <video ref={vref} src={convertFileSrc(cur.path)} controls /> : <p>Pas d'image pour ce média.</p>}
        <input placeholder="Rechercher un mot dans la transcription" value={q} onChange={(e) => setQ(e.target.value)} />
        <div className="transcript">
          {data?.sentences.map((t, i) => {
            const h = hits(t.start, t.end);
            const match = ql && t.text.toLowerCase().includes(ql);
            return (
              <div key={i} className={`sent ${h.length ? "flag" : ""} ${match ? "match" : ""}`} onClick={() => seek(t.start)}>
                <code>{tc(t.start)}</code> {t.text}
                {h.map((x) => <em key={x.id} className={x.decision}>{x.type.replaceAll("_", " ")}</em>)}
              </div>
            );
          })}
          {data && !data.sentences.length && <p>Aucune transcription : lancez « Analyser l'audio ».</p>}
        </div>
      </section>
      <aside className="right">
        <div className="tabs">
          <button className={panel === "issues" ? "on" : ""} onClick={() => setPanel("issues")}>Défauts</button>
          <button className={panel === "passages" ? "on" : ""} onClick={() => setPanel("passages")}>Passages</button>
        </div>
        {panel === "issues" && data?.issues.map((i) => (
          <div key={i.id} className={`item ${i.decision}`}>
            <b onClick={() => seek(i.start)}>{tc(i.start)} · {i.type.replaceAll("_", " ")}</b>
            <span>{i.text.slice(0, 60)} (confiance {i.confidence.toFixed(2)}, suggestion : {i.suggestion})</span>
            <span>{i.reason}</span>
            <div className="row"><button onClick={() => decide("issue", i.id, "cut")}>Couper</button><button onClick={() => decide("issue", i.id, "keep")}>Garder</button><button onClick={() => decide("issue", i.id, "pending")}>↺</button></div>
          </div>
        ))}
        {panel === "passages" && data?.passages.map((p) => (
          <div key={p.id} className={`item ${p.decision}`}>
            <b onClick={() => seek(p.start)}>{tc(p.start)}→{tc(p.end)} · {p.category} · {p.suggestion}</b>
            <span>Indice {p.score.toFixed(2)} (confiance {p.confidence.toFixed(2)})</span>
            <span>{p.explanation}</span>
            <div className="row"><button onClick={() => decide("passage", p.id, "keep")}>Conserver</button><button onClick={() => decide("passage", p.id, "discard")}>Écarter</button><button onClick={() => decide("passage", p.id, "pending")}>↺</button></div>
          </div>
        ))}
      </aside>
    </div>
  );
}

/* ---------- Auto Cut ---------- */
function AutoCut({ proj, exec, tick, busy }: Ctx) {
  const [p, setP] = useState({ mode: "hybrid", intensity: 0.5, level: 1, minSil: 0.8, hes: 0.8, breath: 0.35, margin: 0.15 });
  const [vers, setVers] = useState<Versions | null>(null);
  const [sel, setSel] = useState<number | null>(null);
  const [det, setDet] = useState<VersionDetail | null>(null);
  const [src, setSrc] = useState("");
  const [ed, setEd] = useState({ media: "1", start: "0", end: "1" });

  useEffect(() => {
    if (!proj) return;
    api<Versions>(["versions", proj.dir]).then((v) => { setVers(v); setSel((c) => v.current ?? c); });
  }, [proj, tick]);
  useEffect(() => {
    if (!proj || sel === null) { setDet(null); return; }
    api<VersionDetail>(["version", proj.dir, String(sel)]).then(setDet).catch(() => setDet(null));
  }, [proj, sel, tick]);
  if (!proj) return <section className="card"><p>Ouvrez d'abord un projet (onglet Projets).</p></section>;

  const num = (k: keyof typeof p) => (e: React.ChangeEvent<HTMLInputElement>) => setP({ ...p, [k]: Number(e.target.value) });
  const generate = () => exec("Génération Auto Cut", ["atropos_autocut.py", "generate", proj.dir, "--mode", p.mode, "--intensity", String(p.intensity),
    "--select-level", String(p.level), "--min-silence", String(p.minSil), "--hesitation-tolerance", String(p.hes), "--breath", String(p.breath), "--margin", String(p.margin)]);
  const preview = async () => {
    if (sel === null || !(await exec("Prévisualisation", ["atropos_autocut.py", "preview", proj.dir, "--version", String(sel)]))) return;
    const f = await api<FileRow[]>(["files", proj.dir]);
    const hit = f.find((x) => x.name === `preview_v${sel}.mp4`);
    if (hit) setSrc(convertFileSrc(hit.path));
  };
  const edit = (kind: "cut" | "keep") => exec(kind === "cut" ? "Suppression d'un passage" : "Restauration d'un passage", ["atropos_autocut.py", kind, proj.dir, ed.media, ed.start, ed.end]);
  const move = (i: number, to: number) => exec("Réorganisation", ["atropos_autocut.py", "move", proj.dir, String(i), String(to)]);

  return (
    <div className="autocut">
      <section className="card">
        <h2>Paramètres de génération</h2>
        <label>Mode <select value={p.mode} onChange={(e) => setP({ ...p, mode: e.target.value })}><option value="hybrid">Hybrid (nettoyage + sélection)</option><option value="clean">Clean</option><option value="selects">Selects</option></select></label>
        <label>Intensité du nettoyage ({p.intensity}) <input type="range" min="0" max="1" step="0.1" value={p.intensity} onChange={num("intensity")} /></label>
        <label>Niveau de sélection ({p.level}) <input type="range" min="0" max="3" step="1" value={p.level} onChange={num("level")} /></label>
        <label>Silence minimal examiné (s) <input type="number" step="0.1" value={p.minSil} onChange={num("minSil")} /></label>
        <label>Tolérance aux hésitations (s) <input type="number" step="0.1" value={p.hes} onChange={num("hes")} /></label>
        <label>Respiration conservée (s) <input type="number" step="0.05" value={p.breath} onChange={num("breath")} /></label>
        <label>Marge de coupe (s) <input type="number" step="0.05" value={p.margin} onChange={num("margin")} /></label>
        <div className="row"><button disabled={!!busy} onClick={generate}>Générer une nouvelle version</button></div>
      </section>
      <section className="card">
        <h2>Versions</h2>
        <div className="row">
          <button disabled={!!busy} onClick={() => exec("Annuler", ["atropos_autocut.py", "undo", proj.dir])}>Annuler</button>
          <button disabled={!!busy} onClick={() => exec("Rétablir", ["atropos_autocut.py", "redo", proj.dir])}>Rétablir</button>
          <button disabled={!!busy || sel === null} onClick={() => exec("Restauration de version", ["atropos_autocut.py", "restore", proj.dir, String(sel)])}>Restaurer la sélection</button>
        </div>
        {vers?.versions.map((v) => (
          <div key={v.id} className={`item ${v.id === sel ? "on" : ""}`} onClick={() => setSel(v.id)}>
            <b>v{v.id}{v.id === vers.current ? " (courante)" : ""} · {v.label}</b>
            <span>{v.stats.kept ?? "?"}s conservées{v.stats.removed_pct !== undefined ? ` (−${v.stats.removed_pct} %)` : ""} · {v.stats.segments ?? "?"} segments</span>
          </div>
        ))}
        {!vers?.versions.length && <p>Aucune version : générez un montage.</p>}
      </section>
      <section className="card wide">
        <h2>Timeline {det ? `v${det.id}` : ""}</h2>
        <div className="row"><button disabled={!!busy || sel === null} onClick={preview}>Prévisualiser</button></div>
        {src && <video src={src} controls />}
        <div className="bar">{det?.segments.map((g, i) => <i key={i} className={g.video ? "" : "gap"} style={{ flexGrow: g.end - g.start }} title={`${g.name} ${tc(g.start)}→${tc(g.end)}`} />)}</div>
        {det?.warnings.map((w, i) => <p key={i} className="warn">⚠ {w}</p>)}
        <table><tbody>{det?.segments.map((g, i) => (
          <tr key={i}>
            <td>{i}</td><td>{g.name}</td><td>{tc(g.start)}→{tc(g.end)}</td><td>{g.video ? "A/V" : "A seul"}</td>
            <td><button disabled={!!busy || i === 0} onClick={() => move(i, i - 1)}>↑</button> <button disabled={!!busy || i === det.segments.length - 1} onClick={() => move(i, i + 1)}>↓</button></td>
          </tr>
        ))}</tbody></table>
        <h3>Modifier à la main (en secondes, média source)</h3>
        <div className="row">
          <input value={ed.media} onChange={(e) => setEd({ ...ed, media: e.target.value })} placeholder="id média" />
          <input value={ed.start} onChange={(e) => setEd({ ...ed, start: e.target.value })} placeholder="début" />
          <input value={ed.end} onChange={(e) => setEd({ ...ed, end: e.target.value })} placeholder="fin" />
          <button disabled={!!busy} onClick={() => edit("cut")}>Supprimer ce passage</button>
          <button disabled={!!busy} onClick={() => edit("keep")}>Restaurer ce passage</button>
        </div>
      </section>
    </div>
  );
}

/* ---------- Export ---------- */
function Export({ proj, exec, tick, busy }: Ctx) {
  const [fades, setFades] = useState(true);
  const [files, setFiles] = useState<FileRow[]>([]);
  useEffect(() => { if (proj) api<FileRow[]>(["files", proj.dir]).then(setFiles); }, [proj, tick]);
  if (!proj) return <section className="card"><p>Ouvrez d'abord un projet (onglet Projets).</p></section>;
  return (
    <section className="card">
      <h2>Export vers DaVinci Resolve</h2>
      <p>La timeline exportée est indépendante : aucun projet Resolve n'est modifié, aucun rush n'est touché.</p>
      <label><input type="checkbox" checked={fades} onChange={(e) => setFades(e.target.checked)} /> Inclure les fondus audio (FCPXML)</label>
      <div className="row"><button disabled={!!busy} onClick={() => exec("Export Resolve", ["atropos_export.py", "export", proj.dir, ...(fades ? ["--fades"] : [])])}>Exporter la version courante</button></div>
      <h3>Fichiers générés</h3>
      <ul>{files.map((f) => <li key={f.path}><b>{f.name}</b> <code>{f.path}</code></li>)}</ul>
      <p>Dans Resolve : File → Import → Timeline, puis sélectionnez le .fcpxml (ou le .edl). Les limites connues sont dans resolve_vN_compat.md.</p>
    </section>
  );
}

/* ---------- Paramètres ---------- */
function SettingsView({ s, setS, root, proj, exec, apiKey, setApiKey, onRepair }: Ctx & { setS: (s: Settings) => void; setApiKey: (k: string) => void; onRepair: () => void }) {
  const pick = async () => { const d = await open({ directory: true }); if (typeof d === "string") setS({ ...s, root: d }); };
  return (
    <section className="card">
      <h2>Paramètres</h2>
      <label>Dossier des projets<input value={root} onChange={(e) => setS({ ...s, root: e.target.value })} /></label>
      <div className="row"><button onClick={pick}>Parcourir…</button><button onClick={() => setS({ ...s, root: "" })}>Dossier par défaut</button></div>
      <label>Modèle Whisper (vide = selon le preset ; small, medium, large-v3)<input value={s.model} onChange={(e) => setS({ ...s, model: e.target.value })} /></label>
      <label>Langue des rushs (fr, en…)<input value={s.lang} onChange={(e) => setS({ ...s, lang: e.target.value })} /></label>
      <h3>Fonctions cloud (analyse sémantique)</h3>
      <p>Désactivées par défaut. Seul le texte des transcriptions peut être envoyé, jamais un média, après une confirmation à chaque envoi.</p>
      <label>Clé API Anthropic (gardée en mémoire jusqu'à la fermeture, jamais enregistrée)<input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} /></label>
      <div className="row">
        <button disabled={!proj} onClick={() => proj && exec("Désactiver le cloud", ["atropos_select.py", "consent", proj.dir, "off"])}>Désactiver le cloud pour ce projet</button>
      </div>
      <h3>Maintenance</h3>
      <div className="row"><button onClick={onRepair}>Vérifier / réparer l'installation</button></div>
    </section>
  );
}
