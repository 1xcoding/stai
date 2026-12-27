use regex::Regex;

pub fn dangerous_patterns(cmd: &str) -> Vec<String> {
    let c = cmd.to_lowercase();
    let mut out = Vec::new();
    let checks: &[(&str, &str)] = &[
        (r"rm\s+(-[^\s]*)?-?r[^\s]*f|rm\s+(-[^\s]*)?-?f[^\s]*r", "rm -rf (рекурсивное удаление)"),
        (r"\bmkfs\b|\bdd\b.+\bof=/dev/", "запись на диск/форматирование"),
        (r":\(\)\s*\{.*\};\s*:", "fork bomb"),
        (r"curl\s+[^|]+\|\s*(sh|bash)|wget\s+[^|]+\|\s*(sh|bash)", "пайп загрузки в shell"),
        (r"git\s+push\b.*--force|git\s+push\b.*\s-f\b", "git push --force"),
        (r"git\s+reset\s+--hard", "git reset --hard"),
        (r"git\s+clean\s+-[a-z]*f[a-z]*d|git\s+clean\s+-[a-z]*d[a-z]*f", "git clean -fd"),
        (r"git\s+checkout\s+--\s+\.|git\s+restore\s+\.", "массовый откат изменений git"),
        (r"\bdrop\s+table\b|\btruncate\s+table\b", "опасная SQL-операция"),
        (r">\s*/dev/sd|>\s*/etc/", "перезапись системного пути"),
    ];
    for (pat, label) in checks {
        if Regex::new(pat).ok().map(|r| r.is_match(&c)).unwrap_or(false) {
            out.push(label.to_string());
        }
    }
    out
}

pub fn is_write_tool(name: &str) -> bool {
    matches!(name, "write_file"|"edit_file"|"apply_patch"|"apply_edits"|"copy_path"|"move_path"|"delete_path"|"mkdir"|"scaffold"|"auto_fix")
}

pub fn is_shell_tool(name: &str) -> bool { name == "run_shell" }

pub fn is_git_mutating(args: &serde_json::Value) -> bool {
    let op = args.get("op").or_else(|| args.get("action")).and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
    matches!(op.as_str(), "add"|"commit"|"push"|"pull"|"checkout"|"switch"|"restore"|"reset"|"clean"|"stash"|"merge"|"rebase"|"cherry-pick"|"apply"|"rm"|"mv")
}

pub fn scan_secrets_text(text: &str) -> Vec<(usize, String)> {
    let mut out = Vec::new();
    let pats: &[(&str,&str)] = &[
        (r"AKIA[0-9A-Z]{16}", "AWS Access Key"),
        (r"ghp_[A-Za-z0-9]{36}", "GitHub token"),
        (r"sk-[A-Za-z0-9]{20,}", "Secret key (sk-)"),
        (r#"(?i)(api[_-]?key|secret|password|token)\s*[:=]\s*['\"][^'\"]{6,}['\"]"#, "Possible secret assignment"),
        (r"-----BEGIN (RSA|EC|OPENSSH) PRIVATE KEY-----", "Private key"),
    ];
    for (i, line) in text.lines().enumerate() {
        for (pat,label) in pats {
            if Regex::new(pat).ok().map(|r| r.is_match(line)).unwrap_or(false) {
                out.push((i+1, label.to_string()));
                break;
            }
        }
    }
    out
}
