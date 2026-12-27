use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use crate::util;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Config {
    pub model: String,
    pub hf_token: String,
    pub api_key: String,
    pub ctx: i64,
    pub threads: i64,
    pub gpu_layers: serde_json::Value, // "auto" or number
    pub temperature: f64,
    pub flash_attn: serde_json::Value, // "auto"/true/false
    pub no_mmap: bool,
    pub port: u16,
    pub extra_args: Vec<String>,
    pub approve: bool,
    pub readonly: bool,
    pub auto_lint: bool,
    pub auto_tests: bool,
    pub review_diff: bool,
    pub max_steps: usize,
    pub no_mascot: bool,
}
impl Default for Config {
    fn default() -> Self {
        Self {
            model: String::new(),
            hf_token: std::env::var("HF_TOKEN").unwrap_or_default(),
            api_key: String::new(),
            ctx: 0,
            threads: 0,
            gpu_layers: serde_json::Value::String("auto".into()),
            temperature: 0.2,
            flash_attn: serde_json::Value::String("auto".into()),
            no_mmap: false,
            port: 0,
            extra_args: vec![],
            approve: true,
            readonly: false,
            auto_lint: false,
            auto_tests: false,
            review_diff: false,
            max_steps: 0,
            no_mascot: false,
        }
    }
}

impl Config {
    pub fn max_steps_eff(&self) -> usize { if self.max_steps == 0 { 60 } else { self.max_steps.clamp(1, 500) } }
    pub fn gpu_layers_str(&self) -> String {
        match &self.gpu_layers {
            serde_json::Value::String(s) => s.clone(),
            serde_json::Value::Number(n) => n.to_string(),
            _ => "auto".into(),
        }
    }
    pub fn set_gpu_layers_auto(&mut self) { self.gpu_layers = serde_json::Value::String("auto".into()); }
}

#[derive(Clone)]
pub struct Paths {
    pub home: PathBuf,
    pub config: PathBuf,
    pub memory: PathBuf,
    pub notes: PathBuf,
    pub sessions: PathBuf,
    pub undo: PathBuf,
    pub logs: PathBuf,
    pub models: PathBuf,
    pub llama: PathBuf,
    pub profiles: PathBuf,
    pub state: PathBuf,
    pub last_model: PathBuf,
}

impl Paths {
    pub fn new(home: PathBuf) -> Self {
        Self {
            config: home.join("config.json"),
            memory: home.join("memory.md"),
            notes: home.join("project_notes.jsonl"),
            sessions: home.join("sessions"),
            undo: home.join("undo"),
            logs: home.join("logs"),
            models: home.join("models"),
            llama: home.join("llama.cpp"),
            profiles: home.join("profiles.json"),
            state: home.join("state.json"),
            last_model: home.join("last_model.txt"),
            home,
        }
    }
    pub fn ensure(&self) -> std::io::Result<()> {
        for p in [&self.home,&self.sessions,&self.undo,&self.logs,&self.models,&self.llama] { util::ensure_dir(p)?; }
        Ok(())
    }
}

pub fn load_config(p: &Paths) -> Config {
    let mut cfg = Config::default();
    if let Ok(s) = util::read_to_string(&p.config) {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(&s) {
            if let Ok(c) = serde_json::from_value::<Config>(v.clone()) { cfg = c; }
            // keep unknown-tolerant behavior by manual overlay for key fields
            if let Some(o) = v.as_object() {
                if let Some(x) = o.get("model").and_then(|x| x.as_str()) { cfg.model = x.to_string(); }
                if let Some(x) = o.get("hf_token").and_then(|x| x.as_str()) { cfg.hf_token = x.to_string(); }
                if let Some(x) = o.get("api_key").and_then(|x| x.as_str()) { cfg.api_key = x.to_string(); }
                if let Some(x) = o.get("readonly").and_then(|x| x.as_bool()) { cfg.readonly = x; }
                if let Some(x) = o.get("approve").and_then(|x| x.as_bool()) { cfg.approve = x; }
                if let Some(x) = o.get("auto_lint").and_then(|x| x.as_bool()) { cfg.auto_lint = x; }
                if let Some(x) = o.get("auto_tests").and_then(|x| x.as_bool()) { cfg.auto_tests = x; }
                if let Some(x) = o.get("review_diff").and_then(|x| x.as_bool()) { cfg.review_diff = x; }
                if let Some(x) = o.get("no_mascot").and_then(|x| x.as_bool()) { cfg.no_mascot = x; }
                if let Some(x) = o.get("ctx").and_then(|x| x.as_i64()) { cfg.ctx = x; }
                if let Some(x) = o.get("threads").and_then(|x| x.as_i64()) { cfg.threads = x; }
                if let Some(x) = o.get("port").and_then(|x| x.as_u64()) { cfg.port = x as u16; }
                if let Some(x) = o.get("max_steps").and_then(|x| x.as_u64()) { cfg.max_steps = x as usize; }
                if let Some(x) = o.get("temperature").and_then(|x| x.as_f64()) { cfg.temperature = x; }
                if let Some(x) = o.get("gpu_layers") { cfg.gpu_layers = x.clone(); }
                if let Some(x) = o.get("flash_attn") { cfg.flash_attn = x.clone(); }
                if let Some(x) = o.get("extra_args").and_then(|x| x.as_array()) {
                    cfg.extra_args = x.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).collect();
                }
            }
        }
    }
    // clamp
    if !(0.0..=2.0).contains(&cfg.temperature) { cfg.temperature = 0.2; }
    cfg
}

pub fn save_config(p: &Paths, cfg: &Config) {
    if let Ok(s) = serde_json::to_string_pretty(cfg) { let _ = util::write_string(&p.config, &s); }
}

pub fn load_profiles(p: &Paths) -> BTreeMap<String, Config> {
    if let Ok(s) = util::read_to_string(&p.profiles) {
        if let Ok(m) = serde_json::from_str::<BTreeMap<String, Config>>(&s) { return m; }
    }
    BTreeMap::new()
}
pub fn save_profiles(p: &Paths, m: &BTreeMap<String, Config>) {
    if let Ok(s) = serde_json::to_string_pretty(m) { let _ = util::write_string(&p.profiles, &s); }
}
