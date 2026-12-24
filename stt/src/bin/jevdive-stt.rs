//! jevdive-stt — JevDive's headless speech-to-text sidecar (a fork of Handy).
//!
//! One JSON object per stdout line, flushed as it is produced:
//!
//! ```text
//! {"type":"partial","text":"...","model":"<id>","t":12.34}
//! {"type":"final","text":"...","model":"<id>","t":13.01}
//! ```
//!
//! `t` is seconds since the process started. stdin carries one command per
//! line: `stop` (end cleanly) and `select-model <id>` (swap models in place).
//! `--transcribe-file <wav> --model <id> --jsonl` is the batch path for a model
//! without streaming support: one `final` line, then exit.
//!
//! No Tauri window, no tray, no single-instance handling. Transcription runs
//! through the same worker-process `EngineSupervisor` the app uses, and
//! microphone capture runs through handy-recorder with Handy's VAD
//! (`audio_toolkit`'s `CaptureSink`/`CaptureVad`), the same pieces
//! `managers::audio::AudioRecordingManager` is built from.

use clap::Parser;
use handy_app_lib::audio_toolkit::audio::{AudioFrameCallback, LevelCallback};
use handy_app_lib::audio_toolkit::vad::{
    frames_for_duration_ms, SmoothedVad, VAD_OFFLINE_HANGOVER_MS, VAD_ONSET_MS, VAD_PREFILL_MS,
    VAD_STREAMING_HANGOVER_MS,
};
use handy_app_lib::audio_toolkit::{
    normalize_transcription_output, read_wav_samples, CaptureSink, CaptureVad, EarshotVad,
    VadPolicy, VoiceActivityDetector,
};
use handy_app_lib::engine_supervisor::{
    DeviceSelector, EngineError, EngineSupervisor, LoadSpec, StreamHandle, StreamProgress,
};
use handy_recorder::{AudioChunk, Channels, Recorder, RecorderConfig, Sink, StartError};
use std::collections::VecDeque;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};
use transcribe_cpp::{Backend, RunOptions, StreamOptions};

/// Handy's bundled model catalog (schema 2), compiled in at build time: the
/// same file `src/catalog/mod.rs` embeds as Handy's registry, so a model id
/// resolves to the same file names JevDive's `stt_catalog.py` downloads.
const CATALOG_JSON: &str = include_str!("../catalog/catalog.json");

const SAMPLE_RATE: u64 = 16_000;
/// Earshot VAD's soft threshold; the value `managers::audio` uses.
const VAD_THRESHOLD: f32 = 0.5;
/// No VAD-passed frame for this long ends the utterance: the stream is
/// finalized (or the utterance transcribed in batch) and a `final` line lands.
/// Frames flow every ~16 ms while speech or the VAD hangover lasts, so a gap
/// this long only happens after the tail has drained.
const UTTERANCE_IDLE: Duration = Duration::from_millis(350);
/// Loop wake-up when no utterance is running (microphone retry cadence).
const IDLE_TICK: Duration = Duration::from_millis(500);
/// Wait between microphone open attempts after a failure.
const MIC_RETRY: Duration = Duration::from_millis(2000);

#[derive(Parser, Debug, Clone)]
#[command(
    name = "jevdive-stt",
    about = "JevDive speech-to-text sidecar (Handy fork, headless)"
)]
struct Args {
    /// Live sidecar mode: microphone in; partial/final JSON lines out; `stop`
    /// and `select-model <id>` on stdin.
    #[arg(long)]
    stream_jsonl: bool,

    /// Model id from the bundled catalog (or a path to a GGUF file).
    #[arg(long, value_name = "ID")]
    model: Option<String>,

    /// Transcribe this 16 kHz mono 16-bit PCM WAV and exit (batch path; the
    /// model must already be installed, nothing is downloaded).
    #[arg(short = 'f', long, value_name = "WAV")]
    transcribe_file: Option<PathBuf>,

    /// Emit results as JSON lines (one `final` line for --transcribe-file).
    #[arg(long, alias = "json")]
    jsonl: bool,

    /// List the installed models (ids `--model` accepts) and exit.
    #[arg(long)]
    list_models: bool,

    /// Replay this 16 kHz mono WAV through the streaming path instead of the
    /// microphone (a harness for --stream-jsonl; stdin still carries commands).
    #[arg(long, value_name = "WAV")]
    audio_file: Option<PathBuf>,

    /// Input device name or id (default: JevDive's `microphone` setting, else
    /// the system default microphone).
    #[arg(long, value_name = "NAME")]
    device: Option<String>,

    /// Directory searched for model files (default: JevDive's
    /// `<data>/models/stt`, or config `stt_models_dir`).
    #[arg(long, value_name = "DIR")]
    models_dir: Option<PathBuf>,
}

// ───────────────────────────── process entry ───────────────────────────────

fn main() {
    // The transcription worker: the supervisor re-launches this executable
    // with --transcribe-worker. Checked before clap, Tauri or anything else,
    // and before our own logger (the worker installs its own).
    if handy_app_lib::engine_supervisor::is_worker_invocation() {
        std::process::exit(handy_app_lib::engine_supervisor::run_worker());
    }

    install_logger();
    // Portable mode (a `portable` marker next to the exe) — same as the app,
    // so a portable Handy/JevDive data dir's models are found.
    handy_app_lib::portable::init();

    let args = Args::parse();
    std::process::exit(run(args));
}

/// Minimal stderr logger so the engine supervisor's warnings and errors (the
/// only diagnostics a headless run has) are visible. stdout belongs to the
/// JSON-line protocol and is never used for logs.
struct StderrLogger;

impl log::Log for StderrLogger {
    fn enabled(&self, metadata: &log::Metadata) -> bool {
        metadata.level() <= log::max_level()
    }

    fn log(&self, record: &log::Record) {
        if self.enabled(record.metadata()) {
            let _ = writeln!(
                std::io::stderr(),
                "[jevdive-stt {}] {}",
                record.level(),
                record.args()
            );
        }
    }

    fn flush(&self) {}
}

fn install_logger() {
    static LOGGER: StderrLogger = StderrLogger;
    if log::set_logger(&LOGGER).is_err() {
        return;
    }
    let level = match std::env::var("RUST_LOG")
        .unwrap_or_default()
        .trim()
        .to_ascii_lowercase()
        .as_str()
    {
        "off" => log::LevelFilter::Off,
        "error" => log::LevelFilter::Error,
        "warn" => log::LevelFilter::Warn,
        "debug" => log::LevelFilter::Debug,
        "trace" => log::LevelFilter::Trace,
        _ => log::LevelFilter::Info,
    };
    log::set_max_level(level);
}

fn run(args: Args) -> i32 {
    let started = Instant::now();
    let config = JevConfig::load();
    let dirs = model_dirs(args.models_dir.as_deref(), &config);

    if args.list_models {
        return run_list_models(&args, &dirs);
    }
    if args.transcribe_file.is_some() {
        return run_transcribe_file(&args, &config, &dirs, started);
    }
    if args.stream_jsonl {
        return run_stream(&args, &config, dirs, started);
    }
    if args.audio_file.is_some() {
        eprintln!("error: --audio-file is only used with --stream-jsonl");
        return 2;
    }
    eprintln!(
        "usage: jevdive-stt --stream-jsonl --model <id> | \
         --transcribe-file <wav> --model <id> [--jsonl] | --list-models"
    );
    2
}

// ───────────────────────────── stdout protocol ─────────────────────────────

/// One JSON object per line, flushed. `t` is seconds since the process started.
fn emit_line(started: Instant, kind: &str, text: &str, model: &str) {
    let seconds = started.elapsed().as_secs_f64();
    let t = (seconds * 100.0).round() / 100.0;
    let line = serde_json::json!({
        "type": kind,
        "text": text,
        "model": model,
        "t": t,
    });
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "{line}");
    let _ = stdout.flush();
}

// ─────────────────────────── JevDive config + dirs ─────────────────────────

/// The JevDive settings the sidecar honours, read from
/// `$JEVDIVE_HOME/config.json` (default `~/.jevdive/config.json`).
struct JevConfig {
    /// `stt_models_dir` (empty in JevDive: `<data>/models/stt`).
    models_dir: Option<PathBuf>,
    /// `microphone`: an input device name; empty means the system default.
    microphone: Option<String>,
    /// `stt_model`: used when `--model` is omitted.
    selected_model: Option<String>,
}

impl JevConfig {
    fn load() -> Self {
        let mut config = JevConfig {
            models_dir: None,
            microphone: None,
            selected_model: None,
        };
        let Some(home) = jevdive_home() else {
            return config;
        };
        let Ok(text) = std::fs::read_to_string(home.join("config.json")) else {
            return config;
        };
        let Ok(value) = serde_json::from_str::<serde_json::Value>(&text) else {
            log::warn!("ignoring unreadable JevDive config.json");
            return config;
        };
        let field = |key: &str| {
            value
                .get(key)
                .and_then(serde_json::Value::as_str)
                .map(str::trim)
                .filter(|text| !text.is_empty())
                .map(str::to_string)
        };
        config.models_dir = field("stt_models_dir").map(|raw| expand_tilde(&raw));
        config.microphone = field("microphone");
        config.selected_model = field("stt_model");
        config
    }
}

fn env_path(name: &str) -> Option<PathBuf> {
    std::env::var_os(name)
        .map(PathBuf::from)
        .filter(|path| !path.as_os_str().is_empty())
}

fn home_dir() -> Option<PathBuf> {
    env_path("USERPROFILE").or_else(|| env_path("HOME"))
}

fn expand_tilde(raw: &str) -> PathBuf {
    if let Some(rest) = raw.strip_prefix("~/").or_else(|| raw.strip_prefix("~\\")) {
        if let Some(home) = home_dir() {
            return home.join(rest);
        }
    }
    PathBuf::from(raw)
}

fn jevdive_home() -> Option<PathBuf> {
    env_path("JEVDIVE_HOME").or_else(|| home_dir().map(|home| home.join(".jevdive")))
}

/// JevDive's data directory (where the engine downloads speech models):
/// `%LOCALAPPDATA%\JevDiveData`, the same `data_dir()` the Python engine uses.
fn jevdive_data_dir() -> Option<PathBuf> {
    if let Some(data) = env_path("JEVDIVE_DATA") {
        return Some(data);
    }
    let base = if cfg!(target_os = "windows") {
        env_path("LOCALAPPDATA")
    } else if cfg!(target_os = "macos") {
        home_dir().map(|home| home.join("Library").join("Application Support"))
    } else {
        env_path("XDG_DATA_HOME").or_else(|| home_dir().map(|home| home.join(".local").join("share")))
    };
    base.map(|base| base.join("JevDiveData"))
}

/// Directories searched for model files, in order. The first two mirror the
/// JevDive engine's `_stt_dir()` (`<data>/models/stt`, or config
/// `stt_models_dir`); the rest cover Handy's own models dir and files dropped
/// next to the executable.
fn model_dirs(args_dir: Option<&Path>, config: &JevConfig) -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = Vec::new();
    let mut push = |path: PathBuf| {
        if !dirs.contains(&path) {
            dirs.push(path);
        }
    };
    if let Some(dir) = args_dir {
        push(dir.to_path_buf());
    }
    if let Some(dir) = env_path("JEVDIVE_STT_MODELS_DIR") {
        push(dir);
    }
    if let Some(dir) = &config.models_dir {
        push(dir.clone());
    }
    if let Some(data) = jevdive_data_dir() {
        push(data.join("models").join("stt"));
    }
    if let Some(data) = handy_app_lib::portable::data_dir() {
        push(data.join("models").join("stt"));
        push(data.join("models"));
    }
    if cfg!(target_os = "windows") {
        if let Some(appdata) = env_path("APPDATA") {
            push(appdata.join("com.pais.handy").join("models"));
        }
    }
    if let Some(exe_dir) = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
    {
        push(exe_dir.join("models"));
        push(exe_dir);
    }
    dirs
}

fn dirs_text(dirs: &[PathBuf]) -> String {
    dirs.iter()
        .map(|dir| dir.display().to_string())
        .collect::<Vec<_>>()
        .join(", ")
}

// ───────────────────────────── model registry ──────────────────────────────

#[derive(Debug, Clone)]
struct CatalogFile {
    quant: String,
    filename: String,
    size: u64,
}

#[derive(Debug, Clone)]
struct CatalogModel {
    id: String,
    name: String,
    /// What the catalog advertises. Once a model is loaded its own
    /// capabilities (`LoadedInfo::capabilities`) are the runtime truth.
    streaming: bool,
    /// Default quant first, then the rest by size (JevDive's `stt_catalog.row`).
    files: Vec<CatalogFile>,
}

fn catalog() -> &'static [CatalogModel] {
    static CATALOG: OnceLock<Vec<CatalogModel>> = OnceLock::new();
    CATALOG.get_or_init(parse_catalog)
}

fn parse_catalog() -> Vec<CatalogModel> {
    let root: serde_json::Value = match serde_json::from_str(CATALOG_JSON) {
        Ok(value) => value,
        Err(error) => {
            eprintln!("warning: bundled model catalog did not parse: {error}");
            return Vec::new();
        }
    };
    let Some(entries) = root.get("models").and_then(serde_json::Value::as_array) else {
        return Vec::new();
    };
    let mut models = Vec::new();
    for entry in entries {
        let Some(id) = entry.get("id").and_then(serde_json::Value::as_str) else {
            continue;
        };
        let name = entry
            .get("name")
            .and_then(serde_json::Value::as_str)
            .unwrap_or(id);
        let streaming = entry
            .get("capabilities")
            .and_then(|caps| caps.get("streaming"))
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false);
        let default_quant = entry
            .get("quant")
            .and_then(serde_json::Value::as_str)
            .unwrap_or("");
        let mut files = Vec::new();
        if let Some(map) = entry.get("files").and_then(serde_json::Value::as_object) {
            for (quant, meta) in map {
                let Some(filename) = meta.get("filename").and_then(serde_json::Value::as_str)
                else {
                    continue;
                };
                let size = meta
                    .get("size")
                    .and_then(serde_json::Value::as_u64)
                    .unwrap_or(0);
                files.push(CatalogFile {
                    quant: quant.clone(),
                    filename: filename.to_string(),
                    size,
                });
            }
        }
        // The catalog default quant first, then every other quant smallest-first,
        // so whichever file JevDive downloaded for this model is found.
        files.sort_by_key(|file| file.size);
        if let Some(position) = files.iter().position(|file| file.quant == default_quant) {
            let default = files.remove(position);
            files.insert(0, default);
        }
        models.push(CatalogModel {
            id: id.to_string(),
            name: name.to_string(),
            streaming,
            files,
        });
    }
    models
}

/// The installed file for `id`: a catalog filename in the first models dir
/// that has one, else any matching `.gguf`/`.bin` (a custom model dropped in).
/// This is the same id -> file lookup the headless transcribe path performs
/// through `ModelManager::get_model_info`/`get_model_path`, done here so the
/// binary needs no Tauri `AppHandle`.
fn resolve_model_path(id: &str, dirs: &[PathBuf]) -> anyhow::Result<PathBuf> {
    let trimmed = id.trim();
    if trimmed.is_empty() {
        anyhow::bail!("no model id given");
    }
    let as_path = Path::new(trimmed);
    if as_path.is_file() {
        return Ok(as_path.to_path_buf());
    }
    let lowered = trimmed.to_ascii_lowercase();
    let mut wanted: Vec<String> = Vec::new();
    if let Some(model) = catalog()
        .iter()
        .find(|model| model.id.eq_ignore_ascii_case(trimmed))
    {
        for file in &model.files {
            for dir in dirs {
                let candidate = dir.join(&file.filename);
                if candidate.is_file() {
                    return Ok(candidate);
                }
            }
            wanted.push(file.filename.clone());
        }
    }
    for dir in dirs {
        let Ok(entries) = std::fs::read_dir(dir) else {
            continue;
        };
        let mut matches: Vec<PathBuf> = Vec::new();
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_file() {
                continue;
            }
            let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
                continue;
            };
            let lower = name.to_ascii_lowercase();
            if lower == lowered || lower == format!("{lowered}.gguf") || lower == format!("{lowered}.bin")
            {
                return Ok(path);
            }
            let is_model_file = matches!(
                path.extension()
                    .and_then(|ext| ext.to_str())
                    .map(|ext| ext.to_ascii_lowercase())
                    .as_deref(),
                Some("gguf") | Some("bin")
            );
            if is_model_file
                && (lower.starts_with(&format!("{lowered}-"))
                    || lower.starts_with(&format!("{lowered}."))
                    || lower.starts_with(&format!("{lowered}_")))
            {
                matches.push(path);
            }
        }
        matches.sort();
        if let Some(path) = matches.into_iter().next() {
            return Ok(path);
        }
    }
    anyhow::bail!(
        "model '{trimmed}' is not installed: no {} in [{}]",
        if wanted.is_empty() {
            format!("{trimmed}*.gguf")
        } else {
            wanted.join(" / ")
        },
        dirs_text(dirs)
    )
}

fn short(text: &str, max: usize) -> String {
    text.chars().take(max).collect()
}

fn run_list_models(args: &Args, dirs: &[PathBuf]) -> i32 {
    let mut rows: Vec<(&'static CatalogModel, &'static CatalogFile, PathBuf)> = Vec::new();
    for model in catalog() {
        for file in &model.files {
            let found = dirs
                .iter()
                .map(|dir| dir.join(&file.filename))
                .find(|path| path.is_file());
            if let Some(path) = found {
                rows.push((model, file, path));
                break;
            }
        }
    }
    if args.jsonl {
        for (model, file, path) in &rows {
            let line = serde_json::json!({
                "id": model.id,
                "name": model.name,
                "file": file.filename,
                "path": path.display().to_string(),
                "streaming": model.streaming,
                "size_bytes": file.size,
            });
            println!("{line}");
        }
        return 0;
    }
    if rows.is_empty() {
        println!("No models installed in: {}", dirs_text(dirs));
        return 0;
    }
    println!("Installed models ({}):", dirs_text(dirs));
    for (model, file, path) in &rows {
        println!(
            "  {:<36}  {:<28}  {:>8.1} MB  {:<9}  {}",
            model.id,
            short(&model.name, 28),
            file.size as f64 / 1_048_576.0,
            if model.streaming { "streaming" } else { "batch" },
            path.display()
        );
    }
    0
}

// ─────────────────────────────── WAV input ─────────────────────────────────

/// Read a WAV the way the app's `--transcribe-file` path does: 16 kHz mono
/// 16-bit PCM integer only (handy-recorder's recorder format).
fn read_wav_16k_mono(path: &Path) -> anyhow::Result<Vec<f32>> {
    let reader = hound::WavReader::open(path)
        .map_err(|error| anyhow::anyhow!("cannot open {}: {error}", path.display()))?;
    let spec = reader.spec();
    if spec.sample_rate != 16_000
        || spec.channels != 1
        || spec.bits_per_sample != 16
        || spec.sample_format != hound::SampleFormat::Int
    {
        anyhow::bail!(
            "expected 16 kHz mono 16-bit PCM WAV, got {} Hz / {} ch / {}-bit {:?}",
            spec.sample_rate,
            spec.channels,
            spec.bits_per_sample,
            spec.sample_format
        );
    }
    drop(reader);
    Ok(read_wav_samples(path)?)
}

// ──────────────────────────── engine / batch path ──────────────────────────

/// The fork is built CPU-only (transcribe-cpp with no GPU features on
/// Windows x86_64), so every worker is CPU-only and every load asks for the
/// strict CPU backend — the same pair the app picks on a CPU-only host.
fn load_spec(path: &Path) -> LoadSpec {
    LoadSpec {
        path: path.to_path_buf(),
        backend: Backend::Cpu,
        device: DeviceSelector::Auto,
    }
}

/// Transcribe one finished utterance with the batch engine path (used for
/// models that cannot stream, and as the fallback when a stream yields
/// nothing). Mirrors the app's post-run text cleanup minus filler removal.
fn transcribe_batch(engine: &EngineSupervisor, pcm: Vec<f32>) -> Result<String, EngineError> {
    let transcript = engine.transcribe(pcm, RunOptions::default())?;
    Ok(normalize_transcription_output(&transcript.text))
}

fn run_transcribe_file(args: &Args, config: &JevConfig, dirs: &[PathBuf], started: Instant) -> i32 {
    let Some(wav) = args.transcribe_file.as_deref() else {
        return 2;
    };
    let samples = match read_wav_16k_mono(wav) {
        Ok(samples) => samples,
        Err(error) => {
            eprintln!("error: {error}");
            return 2;
        }
    };
    let Some(model_id) = args
        .model
        .clone()
        .or_else(|| config.selected_model.clone())
    else {
        eprintln!("error: --model <id> is required");
        return 2;
    };
    let path = match resolve_model_path(&model_id, dirs) {
        Ok(path) => path,
        Err(error) => {
            eprintln!("error: {error}");
            return 2;
        }
    };

    let engine = EngineSupervisor::new(false);
    if let Err(error) = engine.load(load_spec(&path)) {
        eprintln!(
            "error: failed to load model '{}' ({}): {error}",
            model_id,
            path.display()
        );
        return 1;
    }
    let result = engine.transcribe(samples, RunOptions::default());
    engine.unload().wait();

    match result {
        Ok(transcript) => {
            let text = normalize_transcription_output(&transcript.text);
            let text = text.trim();
            if args.jsonl {
                emit_line(started, "final", text, &model_id);
            } else {
                println!("{text}");
            }
            0
        }
        Err(error) => {
            eprintln!("error: transcribe failed: {error}");
            1
        }
    }
}

// ───────────────────────────── streaming mode ──────────────────────────────

/// Everything the streaming loop reacts to. The microphone's audio callback,
/// the recorder's failure handler, the replay thread and the stdin reader all
/// feed one channel, so the loop is a single `recv_timeout`.
enum Event {
    /// VAD-passed 16 kHz mono speech audio.
    Audio(Vec<f32>),
    /// handy-recorder reported a failure; the loop closes and reopens the mic.
    MicFailed(String),
    /// The `--audio-file` replay reached the end of its audio.
    ReplayDone,
    /// One stdin line command (`stop`, `select-model <id>`).
    Command(String),
    /// stdin closed: the parent went away, so the sidecar stops.
    StdinClosed,
}

struct LoadedModel {
    id: String,
    path: PathBuf,
    /// The loaded model's own streaming capability (GGUF-derived truth).
    streaming: bool,
}

/// The utterance in progress: its audio (for the batch fallback), the live
/// stream (streaming models only) and the newest partial text.
struct Active {
    pcm: Vec<f32>,
    stream: Option<StreamHandle>,
    partial: Arc<Mutex<String>>,
    last_partial: String,
    last_frame: Instant,
}

/// One open microphone: handy-recorder's recorder with Handy's capture sink.
struct Mic {
    recorder: Recorder<CaptureSink>,
}

impl Mic {
    fn close(self) {
        if let Err(error) = self.recorder.stop() {
            log::debug!("microphone stop: {error}");
        }
        if let Err(error) = self.recorder.close() {
            log::debug!("microphone close: {error}");
        }
    }
}

struct Sidecar {
    engine: EngineSupervisor,
    started: Instant,
    dirs: Vec<PathBuf>,
    device: Option<String>,
    model: Option<LoadedModel>,
    active: Option<Active>,
    mic: Option<Mic>,
    mic_retry_at: Option<Instant>,
    /// `--audio-file`: audio comes from a WAV replay, never the microphone.
    replay: bool,
    tx: mpsc::Sender<Event>,
    rx: mpsc::Receiver<Event>,
    pending: VecDeque<Event>,
}

fn run_stream(args: &Args, config: &JevConfig, dirs: Vec<PathBuf>, started: Instant) -> i32 {
    let Some(model_id) = args
        .model
        .clone()
        .or_else(|| config.selected_model.clone())
    else {
        eprintln!("error: --model <id> is required for --stream-jsonl");
        return 2;
    };
    let path = match resolve_model_path(&model_id, &dirs) {
        Ok(path) => path,
        Err(error) => {
            eprintln!("error: {error}");
            return 2;
        }
    };
    let replay = match args.audio_file.as_deref().map(read_wav_16k_mono).transpose() {
        Ok(samples) => samples,
        Err(error) => {
            eprintln!("error: {error}");
            return 2;
        }
    };

    let engine = EngineSupervisor::new(false);
    let loaded = match engine.load(load_spec(&path)) {
        Ok(info) => info,
        Err(error) => {
            eprintln!(
                "error: failed to load model '{}' ({}): {error}",
                model_id,
                path.display()
            );
            return 1;
        }
    };
    log::info!(
        "model '{}' loaded from {} (arch {}, backend {}, streaming={})",
        model_id,
        path.display(),
        loaded.arch,
        loaded.backend,
        loaded.capabilities.supports_streaming
    );

    let (tx, rx) = mpsc::channel();
    spawn_stdin(tx.clone());

    let device = resolve_device(args.device.as_deref().or(config.microphone.as_deref()));
    let is_replay = replay.is_some();

    let mut sidecar = Sidecar {
        engine,
        started,
        dirs,
        device,
        model: Some(LoadedModel {
            id: model_id,
            path,
            streaming: loaded.capabilities.supports_streaming,
        }),
        active: None,
        mic: None,
        mic_retry_at: None,
        replay: is_replay,
        tx: tx.clone(),
        rx,
        pending: VecDeque::new(),
    };

    if let Some(samples) = replay {
        let seconds = samples.len() as f64 / SAMPLE_RATE as f64;
        match spawn_replay(tx, samples) {
            Ok(()) => log::info!("replaying {seconds:.1}s of audio through the VAD"),
            Err(error) => {
                eprintln!("error: cannot replay audio: {error}");
                sidecar.stop();
                return 1;
            }
        }
    }

    let code = sidecar.serve();
    sidecar.stop();
    code
}

/// Reads stdin line by line: `stop`, `select-model <id>`. EOF on stdin means
/// the parent is gone, which stops the sidecar like `stop`.
fn spawn_stdin(tx: mpsc::Sender<Event>) {
    let spawned = thread::Builder::new()
        .name("jevdive-stt-stdin".into())
        .spawn(move || {
            let stdin = std::io::stdin();
            let mut line = String::new();
            loop {
                line.clear();
                match stdin.read_line(&mut line) {
                    Ok(0) => break,
                    Ok(_) => {
                        let command = line.trim().to_string();
                        if !command.is_empty() && tx.send(Event::Command(command)).is_err() {
                            return;
                        }
                    }
                    Err(error) => {
                        log::warn!("stdin read failed: {error}");
                        break;
                    }
                }
            }
            let _ = tx.send(Event::StdinClosed);
        });
    if let Err(error) = spawned {
        log::error!("could not start the stdin reader: {error}");
    }
}

/// Handy's capture VAD, without the Tauri settings: pure-Rust Earshot behind
/// SmoothedVad (pre-roll, onset, offline hangover), exactly the pieces
/// `managers::audio::create_capture_vad` builds for the Earshot backend.
fn build_capture_vad() -> anyhow::Result<CaptureVad> {
    let detector: Box<dyn VoiceActivityDetector> = Box::new(EarshotVad::new(VAD_THRESHOLD)?);
    let frame_samples = detector.frame_samples();
    let smoothed = SmoothedVad::new(
        detector,
        frames_for_duration_ms(VAD_PREFILL_MS, frame_samples),
        frames_for_duration_ms(VAD_OFFLINE_HANGOVER_MS, frame_samples),
        frames_for_duration_ms(VAD_ONSET_MS, frame_samples),
    );
    Ok(CaptureVad::new(
        Box::new(smoothed),
        frames_for_duration_ms(VAD_OFFLINE_HANGOVER_MS, frame_samples),
        frames_for_duration_ms(VAD_STREAMING_HANGOVER_MS, frame_samples),
    ))
}

/// Resolve a requested microphone (name or id) to a handy-recorder device id.
/// Nothing requested or nothing matched: `None` opens the system default.
fn resolve_device(requested: Option<&str>) -> Option<String> {
    let wanted = requested.map(str::trim).filter(|name| !name.is_empty())?;
    match handy_recorder::list_input_devices() {
        Ok(devices) => {
            if let Some(device) = devices
                .iter()
                .find(|device| device.id == wanted || device.name.eq_ignore_ascii_case(wanted))
            {
                return Some(device.id.clone());
            }
            log::warn!("microphone '{wanted}' not found; using the system default");
            None
        }
        Err(error) => {
            log::warn!("cannot list microphones ({error}); using the system default");
            None
        }
    }
}

/// Opens the microphone the way the recorder manager does: 16 kHz mono in
/// VAD-frame chunks, through handy-recorder, with a CaptureSink whose
/// on_audio callback forwards every VAD-passed frame to the event loop.
fn open_mic(tx: &mpsc::Sender<Event>, device: Option<String>) -> anyhow::Result<Mic> {
    let vad = build_capture_vad()?;
    let frame_samples = vad.frame_samples();
    let config = RecorderConfig {
        device,
        channels: Channels::MixToMono,
        frames_per_chunk: Some(frame_samples),
        take_headset: false,
        ..RecorderConfig::speech()
    };
    let failure_tx = tx.clone();
    let recorder: Recorder<CaptureSink> = Recorder::open_with_failure_handler(config, move |error| {
        let _ = failure_tx.send(Event::MicFailed(error.to_string()));
    })
    .map_err(|error| anyhow::anyhow!("cannot open microphone: {error}"))?;

    let (ready_tx, _ready_rx) = mpsc::channel();
    let audio_tx = tx.clone();
    let on_audio: AudioFrameCallback = Arc::new(move |frame: &[f32]| {
        let _ = audio_tx.send(Event::Audio(frame.to_vec()));
    });
    let on_levels: LevelCallback = Arc::new(|_levels: Vec<f32>| {});
    let sink = CaptureSink::new(vad, VadPolicy::Offline, on_levels, on_audio, ready_tx);
    match recorder.start(sink) {
        Ok(()) => Ok(Mic { recorder }),
        Err(StartError { error, .. }) => Err(anyhow::anyhow!("cannot start microphone: {error}")),
    }
}

/// `--audio-file` harness: the WAV goes through the same VAD and CaptureSink
/// as a microphone recording, paced at real time, so partials and endpointing
/// behave exactly as they do live.
fn spawn_replay(tx: mpsc::Sender<Event>, samples: Vec<f32>) -> anyhow::Result<()> {
    let vad = build_capture_vad()?;
    let frame_samples = vad.frame_samples();
    let (ready_tx, _ready_rx) = mpsc::channel();
    let audio_tx = tx.clone();
    let on_audio: AudioFrameCallback = Arc::new(move |frame: &[f32]| {
        let _ = audio_tx.send(Event::Audio(frame.to_vec()));
    });
    let on_levels: LevelCallback = Arc::new(|_levels: Vec<f32>| {});
    let mut sink = CaptureSink::new(vad, VadPolicy::Offline, on_levels, on_audio, ready_tx);

    thread::Builder::new()
        .name("jevdive-stt-replay".into())
        .spawn(move || {
            let mut padded = vec![0.0f32; frame_samples];
            let mut offset = 0usize;
            while offset < samples.len() {
                let take = (samples.len() - offset).min(frame_samples);
                padded[..take].copy_from_slice(&samples[offset..offset + take]);
                for sample in &mut padded[take..] {
                    *sample = 0.0;
                }
                let chunk = AudioChunk {
                    samples: &padded,
                    sample_rate: SAMPLE_RATE as u32,
                    channels: 1,
                    valid_frames: take,
                };
                sink.process_chunk(chunk);
                offset += take;
                thread::sleep(Duration::from_micros(take as u64 * 1_000_000 / SAMPLE_RATE));
            }
            let _ = tx.send(Event::ReplayDone);
        })?;
    Ok(())
}

impl Sidecar {
    /// The event loop. Returns the process exit code (0).
    fn serve(&mut self) -> i32 {
        self.maybe_reopen_mic();
        loop {
            let timeout = if self.active.is_some() {
                UTTERANCE_IDLE
            } else {
                IDLE_TICK
            };
            let event = if let Some(event) = self.pending.pop_front() {
                Some(event)
            } else {
                match self.rx.recv_timeout(timeout) {
                    Ok(event) => Some(event),
                    Err(RecvTimeoutError::Timeout) => None,
                    Err(RecvTimeoutError::Disconnected) => Some(Event::StdinClosed),
                }
            };

            let mut stop = false;
            match event {
                Some(Event::Audio(frame)) => self.on_audio(frame),
                Some(Event::MicFailed(error)) => {
                    log::error!("microphone failed: {error}");
                    if let Some(mic) = self.mic.take() {
                        mic.close();
                    }
                    self.mic_retry_at = Some(Instant::now() + MIC_RETRY);
                }
                Some(Event::ReplayDone) => {
                    log::info!("replay audio ended");
                    self.finish_utterance("replay ended");
                }
                Some(Event::Command(line)) => {
                    stop = self.on_command(&line);
                }
                Some(Event::StdinClosed) => {
                    log::info!("stdin closed; stopping");
                    stop = true;
                }
                None => {
                    let idle = self
                        .active
                        .as_ref()
                        .is_some_and(|active| active.last_frame.elapsed() >= UTTERANCE_IDLE);
                    if idle {
                        self.finish_utterance("pause");
                    }
                    self.maybe_reopen_mic();
                }
            }
            if stop {
                break;
            }
            self.poll_partials();
        }
        0
    }

    /// One line command from stdin. Returns true for `stop`.
    fn on_command(&mut self, line: &str) -> bool {
        let mut parts = line.split_whitespace();
        match parts.next() {
            Some("stop") => {
                log::info!("stop requested");
                true
            }
            Some("select-model") => {
                let id = parts.collect::<Vec<_>>().join(" ");
                if id.is_empty() {
                    log::warn!("select-model needs a model id");
                } else {
                    self.switch_model(&id);
                    self.drop_queued_audio();
                }
                false
            }
            Some(other) => {
                log::warn!("unknown command: {other}");
                false
            }
            None => false,
        }
    }

    /// A VAD-passed frame. Opens the utterance on its first frame (starting a
    /// stream for a streaming model) and feeds it on.
    fn on_audio(&mut self, frame: Vec<f32>) {
        if self.model.is_none() {
            return;
        }
        if self.active.is_none() {
            let streaming = self.model.as_ref().is_some_and(|model| model.streaming);
            let partial = Arc::new(Mutex::new(String::new()));
            let stream = if streaming {
                self.begin_stream(Arc::clone(&partial))
            } else {
                None
            };
            self.active = Some(Active {
                pcm: Vec::new(),
                stream,
                partial,
                last_partial: String::new(),
                last_frame: Instant::now(),
            });
        }
        if let Some(active) = self.active.as_mut() {
            if let Some(stream) = &active.stream {
                stream.feed(frame.clone());
            }
            active.pcm.extend_from_slice(&frame);
            active.last_frame = Instant::now();
        }
    }

    /// Begin a stream on the loaded model. The progress callback runs on the
    /// engine's owner thread, so it only records the newest display text
    /// (`committed + tentative`); the event loop prints it as a `partial`.
    fn begin_stream(&self, partial: Arc<Mutex<String>>) -> Option<StreamHandle> {
        let on_progress = move |progress: StreamProgress| {
            if let Some(text) = progress.text {
                *partial.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = text.display();
            }
        };
        match self
            .engine
            .start_stream(RunOptions::default(), StreamOptions::default(), on_progress)
        {
            Ok(stream) => Some(stream),
            Err(error) => {
                log::warn!("stream could not start ({error}); transcribing this utterance in batch");
                None
            }
        }
    }

    /// Print a partial line whenever the stream's text changed.
    fn poll_partials(&mut self) {
        let Some(model) = self.model.as_ref() else {
            return;
        };
        let model_id = model.id.clone();
        let started = self.started;
        let Some(active) = self.active.as_mut() else {
            return;
        };
        if active.stream.is_none() {
            return;
        }
        let latest = active
            .partial
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .clone();
        let latest = latest.trim().to_string();
        if latest.is_empty() || latest == active.last_partial {
            return;
        }
        active.last_partial = latest.clone();
        emit_line(started, "partial", &latest, &model_id);
    }

    /// End the utterance in progress: finalize its stream (or, for a model
    /// without streaming support, transcribe the recorded audio in batch) and
    /// print the `final` line. Nothing is printed when no speech was decoded.
    fn finish_utterance(&mut self, reason: &str) {
        let Some(active) = self.active.take() else {
            return;
        };
        let Some(model) = self.model.as_ref() else {
            return;
        };
        let model_id = model.id.clone();
        let started = self.started;
        if active.pcm.is_empty() {
            return;
        }

        let mut text = String::new();
        if let Some(stream) = active.stream {
            match stream.finalize(false) {
                Ok(Some(finalized)) => {
                    let full = finalized.text.full.trim();
                    let picked = if full.is_empty() {
                        finalized.text.display()
                    } else {
                        full.to_string()
                    };
                    text = normalize_transcription_output(&picked);
                }
                Ok(None) => {
                    log::warn!("stream lost its worker; transcribing the utterance in batch");
                }
                Err(EngineError::Cancelled) => {
                    log::info!("utterance cancelled ({reason})");
                    return;
                }
                Err(error) => {
                    log::warn!(
                        "stream finalize failed ({error}); transcribing the utterance in batch"
                    );
                }
            }
        }

        // A model without streaming support never had a stream; a stream that
        // ended empty (or failed) falls back to one batch run over the audio.
        if text.is_empty() {
            match transcribe_batch(&self.engine, active.pcm) {
                Ok(batch) => text = batch,
                Err(EngineError::Cancelled) => {
                    log::info!("utterance cancelled ({reason})");
                    return;
                }
                Err(error) => {
                    log::error!("batch transcription failed: {error}");
                    return;
                }
            }
        }

        let text = text.trim();
        if text.is_empty() {
            log::debug!("utterance produced no text ({reason})");
            return;
        }
        emit_line(started, "final", text, &model_id);
        log::info!("final ({reason}): {} chars", text.len());
    }

    /// `select-model <id>`: abandon the current utterance, swap the loaded
    /// model, and carry on with the same microphone and stdin. A model that
    /// cannot be resolved or loaded leaves the previous model in place.
    fn switch_model(&mut self, new_id: &str) {
        let new_id = new_id.trim();
        if new_id.is_empty() {
            return;
        }
        if self.model.as_ref().is_some_and(|model| model.id == new_id) {
            log::info!("model '{new_id}' is already loaded");
            return;
        }
        log::info!("select-model {new_id}");

        if let Some(active) = self.active.take() {
            drop(active);
        }
        self.engine.cancel();

        let path = match resolve_model_path(new_id, &self.dirs) {
            Ok(path) => path,
            Err(error) => {
                log::error!("{error}");
                return;
            }
        };
        let previous = self.model.take();
        match self.load(new_id, &path) {
            Ok(()) => log::info!("switched to model '{new_id}'"),
            Err(error) => {
                log::error!("could not load model '{new_id}': {error}");
                if let Some(previous) = previous {
                    // `load` replaced (or lost) the old worker, so restore the
                    // previous model from its own file.
                    let previous_path = previous.path.clone();
                    match self.load(&previous.id, &previous_path) {
                        Ok(()) => log::info!("kept model '{}'", previous.id),
                        Err(restore) => {
                            log::error!("could not restore model '{}': {restore}", previous.id);
                        }
                    }
                }
            }
        }
    }

    fn load(&mut self, id: &str, path: &Path) -> Result<(), EngineError> {
        let info = self.engine.load(load_spec(path))?;
        log::info!(
            "model '{}' loaded from {} (arch {}, backend {}, streaming={})",
            id,
            path.display(),
            info.arch,
            info.backend,
            info.capabilities.supports_streaming
        );
        self.model = Some(LoadedModel {
            id: id.to_string(),
            path: path.to_path_buf(),
            streaming: info.capabilities.supports_streaming,
        });
        Ok(())
    }

    /// Drop audio that arrived while the model was swapping: it belongs to a
    /// stale utterance. Commands are kept and handled by the loop.
    fn drop_queued_audio(&mut self) {
        while let Ok(event) = self.rx.try_recv() {
            match event {
                Event::Audio(_) => {}
                other => self.pending.push_back(other),
            }
        }
    }

    /// Open the microphone if it is not open (initial open, and after a
    /// failure, every MIC_RETRY). A replay run never touches the microphone.
    fn maybe_reopen_mic(&mut self) {
        if self.replay || self.mic.is_some() {
            return;
        }
        let now = Instant::now();
        if let Some(at) = self.mic_retry_at {
            if now < at {
                return;
            }
        }
        match open_mic(&self.tx, self.device.clone()) {
            Ok(mic) => {
                self.mic = Some(mic);
                self.mic_retry_at = None;
                log::info!("microphone open");
            }
            Err(error) => {
                log::error!("{error}; retrying in {}s", MIC_RETRY.as_secs());
                self.mic_retry_at = Some(now + MIC_RETRY);
            }
        }
    }

    /// Clean shutdown on `stop`: close the microphone (releasing the device),
    /// cancel the decode in flight, drop the stream without finalizing, and
    /// unload the model so its worker process exits before we do.
    fn stop(&mut self) {
        if let Some(mic) = self.mic.take() {
            mic.close();
        }
        if let Some(active) = self.active.take() {
            drop(active);
        }
        self.engine.cancel();
        self.engine.unload().wait();
        log::info!("stopped");
    }
}
