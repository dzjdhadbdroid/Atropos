import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";

export type Settings = { root: string; model: string; lang: string };
export type Paths = { scripts: string; data: string; root: string };
export type Env = { scripts: boolean; python: boolean; venv: boolean; packages: boolean; ffmpeg: boolean };

const KEY = "atropos.settings.v2";
export const defaultSettings: Settings = { root: "", model: "", lang: "fr" };

export function loadSettings(): Settings {
  try {
    return { ...defaultSettings, ...JSON.parse(localStorage.getItem(KEY) ?? "{}") };
  } catch {
    return defaultSettings;
  }
}
export const saveSettings = (s: Settings) => localStorage.setItem(KEY, JSON.stringify(s));

export const getPaths = () => invoke<Paths>("paths");
export const envStatus = () => invoke<Env>("env_status");
export const reveal = (path: string) => invoke<void>("reveal", { path });
export const setupStep = (step: string) => invoke<void>("setup_step", { step });

/** Lecture rapide via le pont JSON (atropos_api.py). */
export async function api<T>(args: string[]): Promise<T> {
  return JSON.parse(await invoke<string>("run_api", { args })) as T;
}
/** Tâche longue : la sortie arrive en direct via onLog. args[0] est le script (ex. "atropos_all.py"). */
export const job = (args: string[], env: Record<string, string> = {}) => invoke<string>("run_job", { args, env });
export const onLog = (cb: (line: string) => void) => listen<string>("atropos-log", (e) => cb(e.payload));

export type Project = { name: string; dir: string; media: number; duration: number; analysed: number; versions: number };
export type Media = { id: number; name: string; path: string; duration: number; width: number | null; height: number | null; fps: number; words: number; scenes: number; issues: number; pending: number };
export type Sentence = { start: number; end: number; text: string };
export type Issue = { id: number; type: string; start: number; end: number; text: string; confidence: number; suggestion: string; reason: string; decision: string };
export type Passage = { id: number; start: number; end: number; text: string; category: string; score: number; confidence: number; suggestion: string; explanation: string; decision: string };
export type DerushData = { sentences: Sentence[]; issues: Issue[]; passages: Passage[] };
export type VersionRow = { id: number; created: string; label: string; stats: Record<string, number> };
export type Versions = { current: number | null; versions: VersionRow[] };
export type Segment = { media: number; name: string; start: number; end: number; video: boolean };
export type VersionDetail = { id: number; label: string; params: Record<string, unknown>; stats: Record<string, number>; warnings: string[]; segments: Segment[] };
export type FileRow = { name: string; path: string };
export type ReviewItem = { id: number; media_id: number; media: string; path: string; type: string; label: string; start: number; end: number; text: string; reason: string; confidence: number };
export type ReviewData = { items: ReviewItem[]; total: number };
