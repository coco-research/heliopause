// SPDX-License-Identifier: Apache-2.0
//! Read-only path resolution for Heliopause (`atlas/paths.py` parity).
//! New installs use `~/.heliopause` and `~/heliopause-lab`; existing `~/.atlas`/`~/atlas-lab` keep working untouched.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

pub const CONFIG: &str = ".heliopause";
pub const LEGACY_CONFIG: &str = ".atlas";
pub const LAB: &str = "heliopause-lab";
pub const LEGACY_LAB: &str = "atlas-lab";

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct PathEnv {
    pub heliopause_home: Option<String>,
    pub atlas_home: Option<String>,
    pub heliopause_lab: Option<String>,
    pub atlas_lab: Option<String>,
}

fn first_non_empty<'a>(a: &'a Option<String>, b: &'a Option<String>) -> Option<&'a str> {
    [a, b]
        .into_iter()
        .flatten()
        .map(|s| s.trim())
        .find(|s| !s.is_empty())
}

impl PathEnv {
    pub fn from_process() -> Self {
        Self {
            heliopause_home: env::var("HELIOPAUSE_HOME").ok(),
            atlas_home: env::var("ATLAS_HOME").ok(),
            heliopause_lab: env::var("HELIOPAUSE_LAB").ok(),
            atlas_lab: env::var("ATLAS_LAB").ok(),
        }
    }
    pub fn home_override(&self) -> Option<&str> {
        first_non_empty(&self.heliopause_home, &self.atlas_home)
    }
    pub fn lab_override(&self) -> Option<&str> {
        first_non_empty(&self.heliopause_lab, &self.atlas_lab)
    }
}

fn expand_tilde(raw: &str, home: &Path) -> PathBuf {
    match raw.strip_prefix("~/") {
        Some(rest) => home.join(rest),
        None if raw == "~" => home.to_path_buf(),
        None => PathBuf::from(raw),
    }
}

fn prefer_modern(home: &Path, modern: &str, legacy: &str) -> PathBuf {
    let m = home.join(modern);
    if !m.is_dir() && home.join(legacy).is_dir() {
        home.join(legacy)
    } else {
        m
    }
}

pub fn config_dir_with_env(home: &Path, env: &PathEnv) -> PathBuf {
    env.home_override()
        .map(|v| expand_tilde(v, home))
        .unwrap_or_else(|| prefer_modern(home, CONFIG, LEGACY_CONFIG))
}

pub fn config_rel_with_env(home: &Path, env: &PathEnv) -> &'static str {
    let found = config_dir_with_env(home, env);
    if found.parent() == Some(home)
        && found.file_name().and_then(|n| n.to_str()) == Some(LEGACY_CONFIG)
    {
        return LEGACY_CONFIG;
    }
    if found.parent() == Some(home) && found.file_name().and_then(|n| n.to_str()) == Some(CONFIG) {
        return CONFIG;
    }
    if home.join(LEGACY_CONFIG).is_dir() && !home.join(CONFIG).is_dir() {
        LEGACY_CONFIG
    } else {
        CONFIG
    }
}

pub fn pointer_lab_with_env(home: &Path, env: &PathEnv) -> Option<String> {
    [config_dir_with_env(home, env), home.join(LEGACY_CONFIG)]
        .into_iter()
        .find_map(|dir| {
            fs::read_to_string(dir.join("lab"))
                .ok()?
                .trim()
                .lines()
                .next()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_string)
        })
}

pub fn default_lab(home: &Path) -> PathBuf {
    prefer_modern(home, LAB, LEGACY_LAB)
}

pub fn resolve_lab_with_env(home: &Path, flag: Option<&str>, env: &PathEnv) -> PathBuf {
    flag.map(str::trim)
        .filter(|s| !s.is_empty())
        .or_else(|| env.lab_override())
        .map(|raw| expand_tilde(raw, home))
        .or_else(|| pointer_lab_with_env(home, env).map(|p| expand_tilde(&p, home)))
        .unwrap_or_else(|| default_lab(home))
}
