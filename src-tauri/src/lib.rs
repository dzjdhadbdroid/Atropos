use serde::Serialize;
use std::collections::HashMap;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use tauri::{AppHandle, Emitter, Manager};

#[derive(Serialize)]
struct Paths {
    scripts: String,
    data: String,
    root: String,
}

#[derive(Serialize)]
struct Env {
    scripts: bool,
    python: bool,
    venv: bool,
    packages: bool,
    ffmpeg: bool,
}

// ---------- Utilitaires ----------

fn clean(p: PathBuf) -> PathBuf {
    PathBuf::from(p.to_string_lossy().trim_start_matches(r"\\?\").to_string())
}

fn cmd(program: &str) -> Command {
    let mut c = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x08000000); // pas de fenêtre console
    }
    // winget ajoute ses liens (ffmpeg...) ici ; le PATH du processus courant ne les connaît pas encore.
    let extra = std::env::var("LOCALAPPDATA").map(|l| format!("{l}\\Microsoft\\WinGet\\Links")).unwrap_or_default();
    let path = std::env::var("PATH").unwrap_or_default();
    c.env("PATH", format!("{path};{extra}")).env("PYTHONUNBUFFERED", "1").env("PYTHONIOENCODING", "utf-8");
    c
}

fn scripts_dir(app: &AppHandle) -> Result<PathBuf, String> {
    let r = clean(app.path().resource_dir().map_err(|e| e.to_string())?);
    for c in [r.join("resources").join("py"), r.join("py"), r.clone()] {
        if c.join("atropos_engine.py").exists() {
            return Ok(c);
        }
    }
    Err("Modules Python introuvables dans les ressources de l'application.".into())
}

fn data_dir(app: &AppHandle) -> Result<PathBuf, String> {
    let d = clean(app.path().app_data_dir().map_err(|e| e.to_string())?);
    std::fs::create_dir_all(&d).map_err(|e| e.to_string())?;
    Ok(d)
}

fn venv_python(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(data_dir(app)?.join("venv").join("Scripts").join("python.exe"))
}

/// Cherche un Python 3.10 à 3.12 (les bibliothèques d'analyse n'ont pas toujours de versions pour 3.13+).
fn find_python() -> Option<Vec<String>> {
    let mut candidates: Vec<Vec<String>> = vec![
        vec!["py".into(), "-3.12".into()],
        vec!["py".into(), "-3.11".into()],
        vec!["py".into(), "-3.10".into()],
    ];
    if let Ok(l) = std::env::var("LOCALAPPDATA") {
        for v in ["312", "311", "310"] {
            candidates.push(vec![format!("{l}\\Programs\\Python\\Python{v}\\python.exe")]);
        }
    }
    candidates.push(vec!["python".into()]);
    for c in candidates {
        let mut k = cmd(&c[0]);
        k.args(&c[1..]).arg("--version");
        if let Ok(o) = k.output() {
            let v = format!("{}{}", String::from_utf8_lossy(&o.stdout), String::from_utf8_lossy(&o.stderr));
            if o.status.success() {
                if let Some(minor) = v.trim().strip_prefix("Python 3.").and_then(|r| r.split('.').next()).and_then(|m| m.parse::<u32>().ok()) {
                    if (10..=12).contains(&minor) {
                        return Some(c);
                    }
                }
            }
        }
    }
    None
}

/// Exécute une commande en renvoyant chaque ligne de sortie à l'interface (événement « atropos-log »).
fn stream(app: &AppHandle, mut c: Command) -> Result<String, String> {
    c.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = c.spawn().map_err(|e| format!("Impossible de lancer la commande : {e}"))?;
    let out = child.stdout.take().ok_or("stdout indisponible")?;
    let err = child.stderr.take().ok_or("stderr indisponible")?;
    let a2 = app.clone();
    let t = std::thread::spawn(move || {
        for l in BufReader::new(err).split(b'\n').flatten() {
            let _ = a2.emit("atropos-log", String::from_utf8_lossy(&l).trim_end_matches('\r').to_string());
        }
    });
    let mut collected = String::new();
    for l in BufReader::new(out).split(b'\n').flatten() {
        let line = String::from_utf8_lossy(&l).trim_end_matches('\r').to_string();
        let _ = app.emit("atropos-log", line.clone());
        collected.push_str(&line);
        collected.push('\n');
    }
    let _ = t.join();
    let st = child.wait().map_err(|e| e.to_string())?;
    if st.success() {
        Ok(collected)
    } else {
        Err(format!("La commande s'est terminée avec le code {:?}", st.code()))
    }
}

// ---------- Commandes exposées à l'interface ----------

#[tauri::command]
fn paths(app: AppHandle) -> Result<Paths, String> {
    let root = app.path().document_dir().map_err(|e| e.to_string())?.join("ATROPOS");
    let root = clean(root);
    std::fs::create_dir_all(&root).map_err(|e| e.to_string())?;
    Ok(Paths {
        scripts: scripts_dir(&app).map(|p| p.to_string_lossy().to_string()).unwrap_or_default(),
        data: data_dir(&app)?.to_string_lossy().to_string(),
        root: root.to_string_lossy().to_string(),
    })
}

#[tauri::command]
async fn env_status(app: AppHandle) -> Result<Env, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let vp = venv_python(&app)?;
        let venv = vp.exists();
        let packages = venv
            && cmd(&vp.to_string_lossy())
                .args(["-c", "import cv2, scenedetect, faster_whisper, silero_vad"])
                .output()
                .map(|o| o.status.success())
                .unwrap_or(false);
        let ffmpeg = cmd("ffmpeg").arg("-version").output().map(|o| o.status.success()).unwrap_or(false);
        Ok(Env { scripts: scripts_dir(&app).is_ok(), python: find_python().is_some(), venv, packages, ffmpeg })
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Étapes d'installation : "python", "venv", "packages", "ffmpeg".
#[tauri::command]
async fn setup_step(app: AppHandle, step: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let winget = |id: &str| {
            let mut c = cmd("winget");
            c.args(["install", "-e", "--id", id, "--silent", "--accept-package-agreements", "--accept-source-agreements"]);
            c
        };
        match step.as_str() {
            "python" => stream(&app, winget("Python.Python.3.12")).map(|_| ()),
            "ffmpeg" => stream(&app, winget("Gyan.FFmpeg")).map(|_| ()),
            "venv" => {
                let py = find_python().ok_or("Python 3.10 à 3.12 introuvable : installe-le d'abord.")?;
                let mut c = cmd(&py[0]);
                c.args(&py[1..]).args(["-m", "venv"]).arg(data_dir(&app)?.join("venv"));
                stream(&app, c).map(|_| ())
            }
            "packages" => {
                let vp = venv_python(&app)?.to_string_lossy().to_string();
                let mut up = cmd(&vp);
                up.args(["-m", "pip", "install", "--upgrade", "pip"]);
                stream(&app, up)?;
                let mut c = cmd(&vp);
                c.args(["-m", "pip", "install", "opencv-python<5", "numpy", "scenedetect", "faster-whisper", "silero-vad", "anthropic"]);
                stream(&app, c).map(|_| ())
            }
            s => Err(format!("Étape inconnue : {s}")),
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Appel rapide d'atropos_api.py : renvoie le JSON (sans diffusion en direct).
#[tauri::command]
async fn run_api(app: AppHandle, args: Vec<String>) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut c = cmd(&venv_python(&app)?.to_string_lossy());
        c.current_dir(scripts_dir(&app)?).arg("atropos_api.py").args(&args);
        let o = c.output().map_err(|e| format!("Impossible de lancer Python : {e}"))?;
        if o.status.success() {
            Ok(String::from_utf8_lossy(&o.stdout).to_string())
        } else {
            Err(String::from_utf8_lossy(&o.stderr).trim().to_string())
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Tâche longue (analyse, montage, export) : la sortie est diffusée ligne à ligne à l'interface.
#[tauri::command]
async fn run_job(app: AppHandle, args: Vec<String>, env: HashMap<String, String>) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut c = cmd(&venv_python(&app)?.to_string_lossy());
        c.current_dir(scripts_dir(&app)?).args(&args).envs(env);
        stream(&app, c)
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Ouvre l'explorateur Windows en sélectionnant le fichier.
#[tauri::command]
fn reveal(path: String) -> Result<(), String> {
    #[cfg(windows)]
    {
        let mut c = cmd("explorer");
        c.arg(format!("/select,{}", path));
        c.spawn().map_err(|e| e.to_string())?;
    }
    #[cfg(not(windows))]
    {
        let _ = path;
    }
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![paths, env_status, setup_step, run_api, run_job, reveal])
        .run(tauri::generate_context!())
        .expect("erreur au lancement d'ATROPOS");
}
