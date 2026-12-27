use serde::{Deserialize, Serialize};
use std::path::Path;
use crate::{util, config::Paths};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub role: String,
    pub content: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
}

impl Message {
    pub fn system(s: impl Into<String>) -> Self { Self{role:"system".into(), content:s.into(), name:None} }
    pub fn user(s: impl Into<String>) -> Self { Self{role:"user".into(), content:s.into(), name:None} }
    pub fn assistant(s: impl Into<String>) -> Self { Self{role:"assistant".into(), content:s.into(), name:None} }
    pub fn tool(name: impl Into<String>, s: impl Into<String>) -> Self { Self{role:"tool".into(), content:s.into(), name:Some(name.into())} }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Session {
    pub id: String,
    pub created_at: String,
    pub updated_at: String,
    pub cwd: String,
    pub messages: Vec<Message>,
}

pub fn new_id() -> String {
    let t = chrono::Local::now();
    let nanos = t.timestamp_nanos_opt().unwrap_or(0).to_string();
    format!("{}-{}", t.format("%Y%m%d-%H%M%S"), &util::sha256_bytes(nanos.as_bytes())[..6])
}

pub fn safe_id(id: &str) -> String {
    let mut out: String = id.chars().map(|c| if c.is_alphanumeric() || c=='-'||c=='_' { c } else { '_' }).collect();
    out = out.trim_matches('_').to_string();
    if out.is_empty() || out == "." || out == ".." { return new_id(); }
    if out.len() > 80 { out.truncate(80); }
    out
}

pub fn save(paths: &Paths, sess: &Session) -> std::io::Result<()> {
    let id = safe_id(&sess.id);
    let p = paths.sessions.join(format!("{}.json", id));
    let s = serde_json::to_string_pretty(sess).unwrap_or_default();
    util::write_string(&p, &s)?;
    prune(paths);
    Ok(())
}

fn prune(paths: &Paths) {
    let mut items: Vec<_> = std::fs::read_dir(&paths.sessions).ok().into_iter().flatten()
        .filter_map(|e| e.ok())
        .filter(|e| e.path().extension().and_then(|s| s.to_str()) == Some("json"))
        .collect();
    if items.len() <= 200 { return; }
    items.sort_by_key(|e| e.metadata().and_then(|m| m.modified()).ok());
    let extra = items.len() - 200;
    for e in items.into_iter().take(extra) { let _ = std::fs::remove_file(e.path()); }
}

pub fn list(paths: &Paths, limit: usize) -> Vec<Session> {
    let mut items: Vec<_> = std::fs::read_dir(&paths.sessions).ok().into_iter().flatten()
        .filter_map(|e| e.ok())
        .filter(|e| e.path().extension().and_then(|s| s.to_str()) == Some("json"))
        .collect();
    items.sort_by_key(|e| std::cmp::Reverse(e.metadata().and_then(|m| m.modified()).ok()));
    let mut out = Vec::new();
    for e in items.into_iter().take(limit) {
        if let Ok(s) = util::read_to_string(&e.path()) {
            if let Ok(sess) = serde_json::from_str::<Session>(&s) { out.push(sess); }
        }
    }
    out
}

pub fn load(paths: &Paths, id: &str) -> Option<Session> {
    let id = safe_id(id);
    let p = paths.sessions.join(format!("{}.json", id));
    let s = util::read_to_string(&p).ok()?;
    serde_json::from_str(&s).ok()
}

pub fn read_memory(paths: &Paths) -> String {
    util::read_to_string(&paths.memory).unwrap_or_default()
}
pub fn append_memory(paths: &Paths, line: &str) -> std::io::Result<bool> {
    let line = line.trim();
    if line.is_empty() { return Ok(false); }
    let mut cur = read_memory(paths);
    // avoid dup
    if cur.lines().any(|l| l.trim().trim_start_matches("- ") == line) { return Ok(false); }
    if !cur.is_empty() && !cur.ends_with('\n') { cur.push('\n'); }
    if cur.is_empty() { cur.push_str("# Memory\n\n"); }
    cur.push_str("- ");
    cur.push_str(line);
    cur.push('\n');
    util::write_string(&paths.memory, &cur)?;
    Ok(true)
}

pub fn messages_tokens(msgs: &[Message]) -> usize {
    let chars: usize = msgs.iter().map(|m| m.content.len() + m.role.len() + 8).sum();
    chars / 4 + 1
}

pub fn fit_messages(msgs: &[Message], budget_tokens: usize) -> Vec<Message> {
    if msgs.is_empty() { return vec![]; }
    let mut out: Vec<Message> = Vec::new();
    // keep system (first)
    let (sys, rest) = if msgs[0].role == "system" { (Some(msgs[0].clone()), &msgs[1..]) } else { (None, &msgs[..]) };
    let mut budget = budget_tokens.saturating_sub(sys.as_ref().map(|m| m.content.len()/4+8).unwrap_or(0));
    let mut tail: Vec<Message> = Vec::new();
    for m in rest.iter().rev() {
        let t = m.content.len()/4 + 8;
        if t > budget && !tail.is_empty() { break; }
        budget = budget.saturating_sub(t);
        tail.push(m.clone());
    }
    tail.reverse();
    // avoid leading tool
    while tail.first().map(|m| m.role.as_str()) == Some("tool") { tail.remove(0); }
    if let Some(s) = sys { out.push(s); }
    out.extend(tail);
    out
}
