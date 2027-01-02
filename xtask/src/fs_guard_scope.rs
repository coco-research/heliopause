// SPDX-License-Identifier: Apache-2.0
//! Crate-wide scope-graph data model and on-demand resolver for the
//! filesystem-guard text check.
//!
//! Resolves qualified and unqualified paths across module/block scopes,
//! `extern crate` bindings, `impl` targets, associated types, and precomputed
//! glob targets with cycle detection. Fails closed if a path or alias chain
//! exceeds `MAX_SEG_DEPTH` or `MAX_RESOLVE_STEPS`.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::PathBuf;

use crate::fs_guard_parse::Seg;

const FORBIDDEN_FS: &str = "write create_dir create_dir_all remove_file remove_dir remove_dir_all rename copy hard_link set_permissions soft_link OpenOptions DirBuilder";
const FORBIDDEN_FILE: &str = "create create_new options set_permissions";
const FORBIDDEN_UNIX_FS: &str = "symlink";
const FORBIDDEN_WINDOWS_FS: &str = "symlink_dir symlink_file";
const TRACKED_STD_MODS: [&str; 7] = [
    "std",
    "std::fs",
    "std::os",
    "std::os::unix",
    "std::os::unix::fs",
    "std::os::windows",
    "std::os::windows::fs",
];

pub(crate) const DEPTH_EXCEEDED: &str = "alias resolution depth exceeded";
pub(crate) const STEP_LIMIT_EXCEEDED: &str = "alias resolution step limit exceeded";
pub(crate) const MAX_SEG_DEPTH: usize = 64;
pub(crate) const MAX_RESOLVE_STEPS: usize = 100_000;

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub(crate) struct ScopeId(pub(crate) usize);

#[derive(Clone)]
pub(crate) enum Binding {
    TypeShadow {
        conditional: bool,
    },
    ValueShadow {
        conditional: bool,
    },
    Path {
        id: usize,
        scope: ScopeId,
        segs: Vec<Seg>,
        leading: bool,
        is_extern: bool,
        is_type_alias: bool,
        conditional: bool,
    },
}

pub(crate) type GlobTargets = HashMap<(ScopeId, usize), Vec<Namespace>>;

#[derive(Clone, PartialEq, Eq, Hash)]
pub(crate) enum Namespace {
    Scope(ScopeId),
    Std(String),
    DepthExceeded,
    StepLimitExceeded,
}

#[derive(Clone, Copy)]
struct Query<'a> {
    scope: ScopeId,
    segs: &'a [Seg],
    leading: bool,
    allow_prelude: bool,
    self_assoc_only: bool,
    depth: usize,
}

pub(crate) struct ResolveCtx<'a> {
    graph: &'a ScopeGraph,
    glob_targets: &'a GlobTargets,
    building_glob: Option<(ScopeId, usize)>,
    active_globs: HashSet<(ScopeId, usize, Vec<Seg>)>,
    active_bindings: HashSet<usize>,
    steps: usize,
    pub(crate) out: BTreeSet<String>,
    pub(crate) depth_exceeded: bool,
    pub(crate) step_limit_exceeded: bool,
}

impl<'a> ResolveCtx<'a> {
    pub(crate) fn new(graph: &'a ScopeGraph, glob_targets: &'a GlobTargets) -> Self {
        Self {
            graph,
            glob_targets,
            building_glob: None,
            active_globs: HashSet::new(),
            active_bindings: HashSet::new(),
            steps: 0,
            out: BTreeSet::new(),
            depth_exceeded: false,
            step_limit_exceeded: false,
        }
    }
}

pub(crate) struct ScopeNode {
    pub(crate) parent: Option<ScopeId>,
    pub(crate) is_block: bool,
    pub(crate) is_item_body: bool,
    pub(crate) is_cfg: bool,
    pub(crate) impl_target: Option<(ScopeId, Vec<Seg>, bool)>,
    pub(crate) impl_assoc_target: Option<Vec<Seg>>,
    pub(crate) children: HashMap<Seg, ScopeId>,
    pub(crate) named: HashMap<Seg, Vec<Binding>>,
    pub(crate) assoc_types: HashMap<Seg, Vec<Binding>>,
    pub(crate) globs: Vec<Binding>,
}

pub(crate) struct ScopeGraph {
    pub(crate) nodes: Vec<ScopeNode>,
}

impl ScopeGraph {
    pub(crate) fn new() -> Self {
        Self {
            nodes: vec![ScopeNode {
                parent: None,
                is_block: false,
                is_item_body: false,
                is_cfg: false,
                impl_target: None,
                impl_assoc_target: None,
                children: HashMap::new(),
                named: HashMap::new(),
                assoc_types: HashMap::new(),
                globs: Vec::new(),
            }],
        }
    }

    pub(crate) fn push_node(
        &mut self,
        parent: ScopeId,
        is_block: bool,
        is_item_body: bool,
    ) -> ScopeId {
        let id = ScopeId(self.nodes.len());
        self.nodes.push(ScopeNode {
            parent: Some(parent),
            is_block,
            is_item_body,
            is_cfg: false,
            impl_target: None,
            impl_assoc_target: None,
            children: HashMap::new(),
            named: HashMap::new(),
            assoc_types: HashMap::new(),
            globs: Vec::new(),
        });
        id
    }

    pub(crate) fn ensure_mod(&mut self, parent: ScopeId, name: &[u8]) -> ScopeId {
        if let Some(&id) = self.nodes[parent.0].children.get(name) {
            return id;
        }
        let id = self.push_node(parent, false, false);
        self.nodes[parent.0].children.insert(name.to_vec(), id);
        id
    }

    pub(crate) fn ensure_path(&mut self, path: &[Seg]) -> ScopeId {
        path.iter()
            .fold(ScopeId(0), |cur, seg| self.ensure_mod(cur, seg))
    }

    pub(crate) fn enclosing_mod(&self, mut id: ScopeId) -> ScopeId {
        while self.nodes[id.0].is_block {
            match self.nodes[id.0].parent {
                Some(parent) => id = parent,
                None => break,
            }
        }
        id
    }
}

pub(crate) struct SourceFile {
    #[allow(dead_code)]
    pub(crate) rel: String,
    #[allow(dead_code)]
    pub(crate) native_rel: PathBuf,
    pub(crate) base_mod: Vec<Seg>,
    pub(crate) bytes: Vec<u8>,
}

pub(crate) fn join_path(segs: &[Seg]) -> String {
    segs.iter()
        .map(|s| String::from_utf8_lossy(s).into_owned())
        .collect::<Vec<_>>()
        .join("::")
}

pub(crate) fn forbidden_symbol(path: &str) -> Option<String> {
    [
        ("std::fs::File::", FORBIDDEN_FILE),
        ("std::fs::", FORBIDDEN_FS),
        ("std::os::unix::fs::", FORBIDDEN_UNIX_FS),
        ("std::os::windows::fs::", FORBIDDEN_WINDOWS_FS),
    ]
    .iter()
    .find_map(|&(prefix, items)| {
        let item = path.strip_prefix(prefix)?.split("::").next().unwrap_or("");
        items
            .split(' ')
            .any(|name| name == item)
            .then(|| format!("{prefix}{item}"))
    })
}

type Visited = HashSet<(ScopeId, Vec<Seg>, bool, bool, bool)>;

impl<'a> ResolveCtx<'a> {
    fn emit(&mut self, path: String, ns_out: Option<&mut Vec<Namespace>>) {
        match ns_out {
            Some(ns) => ns.push(Namespace::Std(path)),
            None => {
                self.out.insert(path);
            }
        }
    }

    fn resolve_extern(
        &mut self,
        segs: &[Seg],
        mut ns_out: Option<&mut Vec<Namespace>>,
        visited: &mut Visited,
        depth: usize,
    ) -> bool {
        let Some(binds) = self.graph.nodes[0].named.get(&segs[0]) else {
            return false;
        };
        let mut matched = false;
        for b in binds {
            if let Binding::Path {
                scope,
                segs: b_segs,
                leading,
                is_extern: true,
                ..
            } = b
            {
                matched = true;
                let mut next = b_segs.clone();
                next.extend(segs[1..].iter().cloned());
                let q = Query {
                    scope: *scope,
                    segs: &next,
                    leading: *leading,
                    allow_prelude: true,
                    self_assoc_only: false,
                    depth: depth + 1,
                };
                self.resolve(q, ns_out.as_deref_mut(), visited);
            }
        }
        matched
    }

    fn resolve(
        &mut self,
        q: Query<'_>,
        mut ns_out: Option<&mut Vec<Namespace>>,
        visited: &mut Visited,
    ) {
        if self.steps >= MAX_RESOLVE_STEPS {
            self.step_limit_exceeded = true;
            return;
        }
        self.steps += 1;
        if q.segs.is_empty() {
            if let Some(ns) = ns_out {
                ns.push(Namespace::Scope(q.scope));
            }
            return;
        }
        if q.segs.len() > MAX_SEG_DEPTH || q.depth > MAX_SEG_DEPTH {
            self.depth_exceeded = true;
            return;
        }
        let key = (
            q.scope,
            q.segs.to_vec(),
            q.leading,
            q.allow_prelude,
            q.self_assoc_only,
        );
        if !visited.insert(key.clone()) {
            return;
        }
        if q.leading {
            if q.segs[0].as_slice() == b"std" {
                self.emit(join_path(q.segs), ns_out);
                return;
            }
            self.resolve_extern(q.segs, ns_out, visited, q.depth);
            return;
        }
        let graph = self.graph;
        match q.segs[0].as_slice() {
            b"crate" => {
                let next = Query {
                    scope: ScopeId(0),
                    segs: &q.segs[1..],
                    leading: false,
                    allow_prelude: false,
                    self_assoc_only: false,
                    depth: q.depth + 1,
                };
                return self.resolve(next, ns_out, visited);
            }
            b"self" => {
                let next = Query {
                    scope: graph.enclosing_mod(q.scope),
                    segs: &q.segs[1..],
                    leading: false,
                    allow_prelude: false,
                    self_assoc_only: false,
                    depth: q.depth + 1,
                };
                return self.resolve(next, ns_out, visited);
            }
            b"super" => {
                let (mut m, mut rest) = (graph.enclosing_mod(q.scope), q.segs);
                while rest.first().is_some_and(|s| s.as_slice() == b"super") {
                    if let Some(p) = graph.nodes[m.0].parent {
                        m = graph.enclosing_mod(p);
                    }
                    rest = &rest[1..];
                }
                let next = Query {
                    scope: m,
                    segs: rest,
                    leading: false,
                    allow_prelude: false,
                    self_assoc_only: false,
                    depth: q.depth + 1,
                };
                return self.resolve(next, ns_out, visited);
            }
            b"Self" if q.segs.len() >= 2 => {
                let mut cur = Some(q.scope);
                while let Some(id) = cur {
                    let node = &graph.nodes[id.0];
                    if node.is_item_body {
                        if let Some(binds) = node.assoc_types.get(&q.segs[1]) {
                            for b in binds {
                                if let Binding::Path {
                                    scope: bs,
                                    segs: bsegs,
                                    leading: bl,
                                    ..
                                } = b
                                {
                                    let mut next_segs = bsegs.clone();
                                    next_segs.extend(q.segs[2..].iter().cloned());
                                    let next = Query {
                                        scope: *bs,
                                        segs: &next_segs,
                                        leading: *bl,
                                        allow_prelude: true,
                                        self_assoc_only: false,
                                        depth: q.depth + 1,
                                    };
                                    self.resolve(next, ns_out.as_deref_mut(), visited);
                                }
                            }
                        }
                        if !q.self_assoc_only {
                            if let Some((ts, tsegs, tl)) = &node.impl_target {
                                let mut next_segs = tsegs.clone();
                                next_segs.extend(q.segs[1..].iter().cloned());
                                let next = Query {
                                    scope: *ts,
                                    segs: &next_segs,
                                    leading: *tl,
                                    allow_prelude: true,
                                    self_assoc_only: false,
                                    depth: q.depth + 1,
                                };
                                self.resolve(next, ns_out.as_deref_mut(), visited);
                            }
                            if ns_out.is_none() {
                                if let Some(prefix) = &node.impl_assoc_target {
                                    let mut proj = prefix.clone();
                                    proj.extend(q.segs[1..].iter().cloned());
                                    resolve_assoc_projection(&proj, self);
                                }
                            }
                        }
                        break;
                    }
                    cur = node.is_block.then_some(node.parent).flatten();
                }
                return;
            }
            _ => {}
        }
        let (mut cur, mut checked_root, mut shadowed) = (Some(q.scope), false, false);
        let is_std = q.segs[0].as_slice() == b"std";
        let is_root_extern = is_std
            || graph.nodes[0].named.get(&q.segs[0]).is_some_and(|v| {
                v.iter().any(|b| {
                    matches!(
                        b,
                        Binding::Path {
                            is_extern: true,
                            ..
                        }
                    )
                })
            });
        while let Some(id) = cur {
            checked_root |= id == ScopeId(0);
            let node = &graph.nodes[id.0];
            let mut unconditional_shadow = false;
            if let Some(binds) = node.named.get(&q.segs[0]) {
                for b in binds {
                    match b {
                        Binding::TypeShadow { conditional } => {
                            if !conditional && (ns_out.is_some() || q.segs.len() >= 2) {
                                unconditional_shadow = true;
                            }
                        }
                        Binding::ValueShadow { conditional } => {
                            if !conditional && ns_out.is_none() && q.segs.len() == 1 {
                                unconditional_shadow = true;
                            }
                        }
                        Binding::Path {
                            id: bid,
                            scope: bs,
                            segs: bsegs,
                            leading: bl,
                            is_extern,
                            is_type_alias,
                            conditional,
                        } => {
                            if !self.active_bindings.insert(*bid) && is_root_extern {
                                continue;
                            }
                            if !conditional
                                && (*is_type_alias || *is_extern)
                                && (ns_out.is_some() || q.segs.len() >= 2)
                            {
                                unconditional_shadow = true;
                            }
                            let mut next_segs = bsegs.clone();
                            next_segs.extend(q.segs[1..].iter().cloned());
                            if is_root_extern {
                                visited.remove(&key);
                            }
                            let next = Query {
                                scope: *bs,
                                segs: &next_segs,
                                leading: *bl,
                                allow_prelude: true,
                                self_assoc_only: false,
                                depth: q.depth + 1,
                            };
                            self.resolve(next, ns_out.as_deref_mut(), visited);
                            if is_root_extern {
                                visited.insert(key.clone());
                            }
                            self.active_bindings.remove(bid);
                        }
                    }
                }
            }
            if let Some(&child) = node.children.get(&q.segs[0]) {
                if ns_out.is_some() || q.segs.len() >= 2 {
                    let next = Query {
                        scope: child,
                        segs: &q.segs[1..],
                        leading: false,
                        allow_prelude: false,
                        self_assoc_only: false,
                        depth: q.depth + 1,
                    };
                    self.resolve(next, ns_out.as_deref_mut(), visited);
                }
                if !graph.nodes[child.0].is_cfg && (ns_out.is_some() || q.segs.len() >= 2) {
                    unconditional_shadow = true;
                }
            }
            if unconditional_shadow {
                shadowed = true;
                break;
            }
            for glob_idx in 0..node.globs.len() {
                if self.building_glob == Some((id, glob_idx)) {
                    continue;
                }
                let gkey = (id, glob_idx, q.segs.to_vec());
                if !self.active_globs.insert(gkey.clone()) {
                    continue;
                }
                if let Some(targets) = self.glob_targets.get(&(id, glob_idx)) {
                    for target in targets {
                        match target {
                            Namespace::Scope(tid) => {
                                let next = Query {
                                    scope: *tid,
                                    segs: q.segs,
                                    leading: false,
                                    allow_prelude: false,
                                    self_assoc_only: false,
                                    depth: q.depth + 1,
                                };
                                self.resolve(next, ns_out.as_deref_mut(), visited);
                            }
                            Namespace::Std(prefix) => {
                                if ns_out.is_none() || TRACKED_STD_MODS.contains(&prefix.as_str()) {
                                    let path = format!("{prefix}::{}", join_path(q.segs));
                                    if ns_out.is_none() || TRACKED_STD_MODS.contains(&path.as_str())
                                    {
                                        self.emit(path, ns_out.as_deref_mut());
                                    }
                                }
                            }
                            Namespace::DepthExceeded => {
                                self.depth_exceeded = true;
                            }
                            Namespace::StepLimitExceeded => {
                                self.step_limit_exceeded = true;
                            }
                        }
                    }
                }
                self.active_globs.remove(&gkey);
            }
            cur = node.is_block.then_some(node.parent).flatten();
        }
        if q.allow_prelude
            && !shadowed
            && (checked_root
                || !self.resolve_extern(q.segs, ns_out.as_deref_mut(), visited, q.depth))
            && is_std
        {
            self.emit(join_path(q.segs), ns_out);
        }
    }
}

pub(crate) fn build_glob_targets(graph: &ScopeGraph) -> GlobTargets {
    let mut targets = GlobTargets::new();
    loop {
        let mut changed = false;
        for (idx, node) in graph.nodes.iter().enumerate() {
            let scope = ScopeId(idx);
            for (glob_idx, g) in node.globs.iter().enumerate() {
                if targets
                    .get(&(scope, glob_idx))
                    .is_some_and(|existing| existing.contains(&Namespace::StepLimitExceeded))
                {
                    continue;
                }
                let Binding::Path {
                    scope: gs,
                    segs: gsegs,
                    leading: gl,
                    ..
                } = g
                else {
                    continue;
                };
                let mut found = Vec::new();
                let mut ctx = ResolveCtx::new(graph, &targets);
                ctx.building_glob = Some((scope, glob_idx));
                let q = Query {
                    scope: *gs,
                    segs: gsegs,
                    leading: *gl,
                    allow_prelude: true,
                    self_assoc_only: false,
                    depth: 0,
                };
                ctx.resolve(q, Some(&mut found), &mut HashSet::new());
                if ctx.depth_exceeded {
                    found.push(Namespace::DepthExceeded);
                }
                if ctx.step_limit_exceeded {
                    found.push(Namespace::StepLimitExceeded);
                }
                let entry = targets.entry((scope, glob_idx)).or_default();
                for ns in found {
                    if !entry.contains(&ns) {
                        entry.push(ns);
                        changed = true;
                    }
                }
            }
        }
        if !changed {
            break;
        }
    }
    targets
}

pub(crate) fn resolve_path(scope: ScopeId, segs: &[Seg], leading: bool, ctx: &mut ResolveCtx<'_>) {
    resolve_path_opts(scope, segs, leading, false, ctx);
}

pub(crate) fn resolve_path_opts(
    scope: ScopeId,
    segs: &[Seg],
    leading: bool,
    self_assoc_only: bool,
    ctx: &mut ResolveCtx<'_>,
) {
    ctx.steps = 0;
    let q = Query {
        scope,
        segs,
        leading,
        allow_prelude: true,
        self_assoc_only,
        depth: 0,
    };
    ctx.resolve(q, None, &mut HashSet::new());
}

/// Fail-closed associated-type projection without full trait/type unification.
/// ponytail: checks every `impl`/`trait` body declaring `tail_segs[0]` rather
/// than unifying receiver types or blanket impls; may raise rare false alarms
/// but never misses a write through an associated type.
pub(crate) fn resolve_assoc_projection(tail_segs: &[Seg], ctx: &mut ResolveCtx<'_>) {
    let Some((assoc_name, rest)) = tail_segs.split_first() else {
        return;
    };
    let graph = ctx.graph;
    for node in &graph.nodes {
        if !node.is_item_body {
            continue;
        }
        let Some(binds) = node.assoc_types.get(assoc_name) else {
            continue;
        };
        for b in binds {
            if let Binding::Path {
                scope,
                segs,
                leading,
                ..
            } = b
            {
                let mut next = segs.clone();
                next.extend(rest.iter().cloned());
                resolve_path(*scope, &next, *leading, ctx);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn segs(items: &[&str]) -> Vec<Seg> {
        items.iter().map(|s| s.as_bytes().to_vec()).collect()
    }

    fn bind_path(
        id: usize,
        scope: ScopeId,
        target: &[&str],
        leading: bool,
        is_extern: bool,
    ) -> Binding {
        Binding::Path {
            id,
            scope,
            segs: segs(target),
            leading,
            is_extern,
            is_type_alias: false,
            conditional: false,
        }
    }

    fn bind_type_alias(id: usize, scope: ScopeId, target: &[&str]) -> Binding {
        Binding::Path {
            id,
            scope,
            segs: segs(target),
            leading: false,
            is_extern: false,
            is_type_alias: true,
            conditional: false,
        }
    }

    fn bind_cfg_path(id: usize, scope: ScopeId, target: &[&str], leading: bool) -> Binding {
        Binding::Path {
            id,
            scope,
            segs: segs(target),
            leading,
            is_extern: false,
            is_type_alias: false,
            conditional: true,
        }
    }

    #[test]
    fn resolves_self_impl_target_assoc_types_and_forbidden_symbols() {
        let mut graph = ScopeGraph::new();
        let impl_id = graph.push_node(ScopeId(0), true, true);
        graph.nodes[impl_id.0].impl_target =
            Some((ScopeId(0), segs(&["std", "fs", "File"]), false));
        graph.nodes[impl_id.0].assoc_types.insert(
            b"Handle".to_vec(),
            vec![bind_path(
                1,
                ScopeId(0),
                &["std", "fs", "File"],
                false,
                false,
            )],
        );
        let fn_block = graph.push_node(impl_id, true, false);
        let globs = GlobTargets::new();

        let mut ctx = ResolveCtx::new(&graph, &globs);
        resolve_path(fn_block, &segs(&["Self", "create"]), false, &mut ctx);
        assert!(ctx.out.contains("std::fs::File::create"));

        let mut assoc_ctx = ResolveCtx::new(&graph, &globs);
        resolve_path(
            fn_block,
            &segs(&["Self", "Handle", "options"]),
            false,
            &mut assoc_ctx,
        );
        assert!(assoc_ctx.out.contains("std::fs::File::options"));

        assert_eq!(
            forbidden_symbol("std::fs::write"),
            Some("std::fs::write".into())
        );
        assert_eq!(
            forbidden_symbol("std::os::unix::fs::symlink"),
            Some("std::os::unix::fs::symlink".into())
        );
        assert_eq!(
            forbidden_symbol("std::os::windows::fs::symlink_file"),
            Some("std::os::windows::fs::symlink_file".into())
        );
        assert_eq!(forbidden_symbol("std::os::unix::fs::symlink_file"), None);
        assert_eq!(forbidden_symbol("std::io::read"), None);
        assert_eq!(
            join_path(&[b"bad\xff".to_vec(), b"ok".to_vec()]),
            "bad\u{fffd}::ok"
        );
    }

    #[test]
    fn resolves_tracked_std_globs_cycles_and_extern_shadowing() {
        let mut graph = ScopeGraph::new();
        graph.nodes[0]
            .globs
            .push(bind_path(1, ScopeId(0), &["std", "os"], false, false));
        graph.nodes[0]
            .globs
            .push(bind_path(2, ScopeId(0), &["unix"], false, false));
        for extra in [
            "io",
            "fmt",
            "net",
            "env",
            "path",
            "sync",
            "time",
            "collections",
        ] {
            graph.nodes[0]
                .globs
                .push(bind_path(3, ScopeId(0), &["std", extra], false, false));
        }
        let m_a = graph.ensure_mod(ScopeId(0), b"a");
        let m_b = graph.ensure_mod(ScopeId(0), b"b");
        graph.nodes[m_a.0]
            .globs
            .push(bind_path(4, m_a, &["crate", "b"], false, false));
        graph.nodes[m_b.0]
            .globs
            .push(bind_path(5, m_b, &["crate", "a"], false, false));
        graph.nodes[0].named.insert(
            b"s".to_vec(),
            vec![bind_path(6, ScopeId(0), &["std"], true, true)],
        );
        let m_sub = graph.ensure_mod(ScopeId(0), b"sub");
        graph.nodes[m_sub.0].named.insert(
            b"s".to_vec(),
            vec![bind_path(7, m_sub, &["s"], false, false)],
        );
        let fn_sub = graph.push_node(m_sub, true, false);
        graph.nodes[fn_sub.0].named.insert(
            b"Local".to_vec(),
            vec![Binding::TypeShadow { conditional: false }],
        );

        let targets = build_glob_targets(&graph);
        let mut ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(ScopeId(0), &segs(&["fs", "symlink"]), false, &mut ctx);
        assert!(ctx.out.contains("std::os::unix::fs::symlink"));
        assert!(!ctx.depth_exceeded);

        let mut ext_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(fn_sub, &segs(&["s", "fs", "write"]), false, &mut ext_ctx);
        assert!(ext_ctx.out.contains("std::fs::write"));

        let mut cyc_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(m_a, &segs(&["unknown", "call"]), false, &mut cyc_ctx);
        assert!(cyc_ctx.out.is_empty());
        assert!(!cyc_ctx.depth_exceeded);

        let mut sh_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(fn_sub, &segs(&["Local", "create"]), false, &mut sh_ctx);
        assert!(sh_ctx.out.is_empty());
    }

    #[test]
    fn enforces_max_seg_depth_and_acyclic_chain_limit() {
        let mut graph = ScopeGraph::new();
        for n in 0..70 {
            let from = format!("A{n}");
            let to = format!("A{}", n + 1);
            graph.nodes[0].named.insert(
                from.into_bytes(),
                vec![bind_path(100 + n, ScopeId(0), &[&to], false, false)],
            );
        }
        graph.nodes[0].named.insert(
            b"A70".to_vec(),
            vec![bind_path(
                200,
                ScopeId(0),
                &["std", "fs", "File"],
                false,
                false,
            )],
        );
        let globs = GlobTargets::new();

        let mut chain_ctx = ResolveCtx::new(&graph, &globs);
        resolve_path(ScopeId(0), &segs(&["A0", "create"]), false, &mut chain_ctx);
        assert!(chain_ctx.depth_exceeded);

        let mut ok_ctx = ResolveCtx::new(&graph, &globs);
        let mut path = vec![b"x".to_vec(); 64];
        resolve_path(ScopeId(0), &path, false, &mut ok_ctx);
        assert!(!ok_ctx.depth_exceeded);
        path.push(b"x".to_vec());
        resolve_path(ScopeId(0), &path, false, &mut ok_ctx);
        assert!(ok_ctx.depth_exceeded);
        assert_eq!(MAX_SEG_DEPTH, 64);

        let mut glob_graph = ScopeGraph::new();
        for n in 0..70 {
            let from = format!("A{n}");
            let to = format!("A{}", n + 1);
            glob_graph.nodes[0].named.insert(
                from.into_bytes(),
                vec![bind_path(300 + n, ScopeId(0), &[&to], false, false)],
            );
        }
        glob_graph.nodes[0].named.insert(
            b"A70".to_vec(),
            vec![bind_path(400, ScopeId(0), &["std", "fs"], false, false)],
        );
        glob_graph.nodes[0]
            .globs
            .push(bind_path(401, ScopeId(0), &["A0"], false, false));
        let glob_targets = build_glob_targets(&glob_graph);
        let mut glob_ctx = ResolveCtx::new(&glob_graph, &glob_targets);
        resolve_path(ScopeId(0), &segs(&["write"]), false, &mut glob_ctx);
        assert!(glob_ctx.depth_exceeded);
    }

    #[test]
    fn reenters_glob_for_different_name_and_blocks_module_prelude_fallback() {
        let mut graph = ScopeGraph::new();
        let items = graph.ensure_mod(ScopeId(0), b"items");
        graph.nodes[items.0].named.insert(
            b"File".to_vec(),
            vec![bind_path(1, items, &["std", "fs", "File"], false, false)],
        );
        graph.nodes[items.0].named.insert(
            b"Handle".to_vec(),
            vec![bind_path(2, items, &["crate", "File"], false, false)],
        );
        graph.nodes[0]
            .globs
            .push(bind_path(3, ScopeId(0), &["items"], false, false));

        let empty = graph.ensure_mod(ScopeId(0), b"empty");
        let _ = empty;
        let inner = graph.ensure_mod(ScopeId(0), b"inner");
        let inner_std = graph.ensure_mod(inner, b"std");
        let inner_fs = graph.ensure_mod(inner_std, b"fs");
        let _ = inner_fs;
        let f_block = graph.push_node(inner, true, false);
        graph.nodes[f_block.0]
            .globs
            .push(bind_path(4, f_block, &["crate", "empty"], false, false));

        let targets = build_glob_targets(&graph);
        let mut handle_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(
            ScopeId(0),
            &segs(&["Handle", "create"]),
            false,
            &mut handle_ctx,
        );
        assert!(handle_ctx.out.contains("std::fs::File::create"));

        let mut prelude_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(
            f_block,
            &segs(&["std", "fs", "write"]),
            false,
            &mut prelude_ctx,
        );
        assert!(prelude_ctx.out.is_empty(), "got {:?}", prelude_ctx.out);
    }

    #[test]
    fn value_shadow_never_hides_paths_while_type_shadow_does() {
        let mut graph = ScopeGraph::new();
        graph.nodes[0].named.insert(
            b"fs".to_vec(),
            vec![bind_path(1, ScopeId(0), &["std", "fs"], false, false)],
        );
        let fn_block = graph.push_node(ScopeId(0), true, false);
        graph.nodes[fn_block.0].named.insert(
            b"fs".to_vec(),
            vec![Binding::ValueShadow { conditional: false }],
        );
        graph.nodes[fn_block.0]
            .globs
            .push(bind_path(2, fn_block, &["fs"], false, false));

        let targets = build_glob_targets(&graph);
        let mut ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(fn_block, &segs(&["fs", "write"]), false, &mut ctx);
        assert!(ctx.out.contains("std::fs::write"), "got {:?}", ctx.out);
        assert!(targets[&(fn_block, 0)].contains(&Namespace::Std("std::fs".into())));

        let write_mod = graph.ensure_mod(ScopeId(0), b"write_cfg");
        graph.nodes[write_mod.0].named.insert(
            b"write".to_vec(),
            vec![bind_path(
                9,
                ScopeId(0),
                &["std", "fs", "write"],
                false,
                false,
            )],
        );
        let cfg_val = graph.push_node(write_mod, true, false);
        graph.nodes[cfg_val.0].named.insert(
            b"write".to_vec(),
            vec![Binding::ValueShadow { conditional: true }],
        );
        let mut cfg_val_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(cfg_val, &segs(&["write"]), false, &mut cfg_val_ctx);
        assert!(cfg_val_ctx.out.contains("std::fs::write"));

        let impl_node = graph.push_node(ScopeId(0), true, true);
        graph.nodes[impl_node.0].impl_target =
            Some((ScopeId(0), segs(&["std", "fs", "File"]), false));
        graph.nodes[impl_node.0].assoc_types.insert(
            b"Handle".to_vec(),
            vec![bind_path(
                10,
                ScopeId(0),
                &["std", "fs", "File"],
                false,
                false,
            )],
        );
        let mut self_assoc = ResolveCtx::new(&graph, &targets);
        resolve_path_opts(
            impl_node,
            &segs(&["Self", "create"]),
            false,
            true,
            &mut self_assoc,
        );
        assert!(self_assoc.out.is_empty());
        let mut proj = ResolveCtx::new(&graph, &targets);
        resolve_assoc_projection(&segs(&["Handle", "create"]), &mut proj);
        assert!(proj.out.contains("std::fs::File::create"));
        let mut fn_proj = ResolveCtx::new(&graph, &targets);
        resolve_assoc_projection(&segs(&["create"]), &mut fn_proj);
        assert!(fn_proj.out.is_empty());

        let type_block = graph.push_node(ScopeId(0), true, false);
        graph.nodes[type_block.0].named.insert(
            b"fs".to_vec(),
            vec![Binding::TypeShadow { conditional: false }],
        );
        let mut type_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(type_block, &segs(&["fs", "write"]), false, &mut type_ctx);
        assert!(type_ctx.out.is_empty(), "got {:?}", type_ctx.out);

        let write_root = graph.ensure_mod(ScopeId(0), b"write_root");
        graph.nodes[write_root.0].named.insert(
            b"write".to_vec(),
            vec![bind_path(
                3,
                ScopeId(0),
                &["std", "fs", "write"],
                false,
                false,
            )],
        );
        let type_val_block = graph.push_node(write_root, true, false);
        graph.nodes[type_val_block.0].named.insert(
            b"write".to_vec(),
            vec![Binding::TypeShadow { conditional: false }],
        );
        let mut type_val_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(type_val_block, &segs(&["write"]), false, &mut type_val_ctx);
        assert!(
            type_val_ctx.out.contains("std::fs::write"),
            "got {:?}",
            type_val_ctx.out
        );

        let mod_val_block = graph.push_node(write_root, true, false);
        graph.ensure_mod(mod_val_block, b"write");
        let mut mod_val_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(mod_val_block, &segs(&["write"]), false, &mut mod_val_ctx);
        assert!(
            mod_val_ctx.out.contains("std::fs::write"),
            "got {:?}",
            mod_val_ctx.out
        );

        let mod_path_block = graph.push_node(ScopeId(0), true, false);
        graph.ensure_mod(mod_path_block, b"fs");
        let mut mod_path_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(
            mod_path_block,
            &segs(&["fs", "write"]),
            false,
            &mut mod_path_ctx,
        );
        assert!(mod_path_ctx.out.is_empty(), "got {:?}", mod_path_ctx.out);
    }

    #[test]
    fn use_imports_never_shadow_other_namespace_while_type_aliases_do() {
        let mut graph = ScopeGraph::new();
        graph.nodes[0]
            .globs
            .push(bind_path(1, ScopeId(0), &["std", "fs"], false, false));
        graph.nodes[0].named.insert(
            b"write".to_vec(),
            vec![bind_path(
                2,
                ScopeId(0),
                &["std", "fmt", "Write"],
                false,
                false,
            )],
        );

        let outer_fs = graph.ensure_mod(ScopeId(0), b"outer_fs");
        graph.nodes[outer_fs.0].named.insert(
            b"fs".to_vec(),
            vec![bind_path(3, ScopeId(0), &["std", "fs"], false, false)],
        );
        let use_fn_block = graph.push_node(outer_fs, true, false);
        graph.nodes[use_fn_block.0].named.insert(
            b"fs".to_vec(),
            vec![bind_path(4, ScopeId(0), &["helper", "my_fn"], false, false)],
        );

        let outer_file = graph.ensure_mod(ScopeId(0), b"outer_file");
        graph.nodes[outer_file.0].named.insert(
            b"File".to_vec(),
            vec![bind_path(
                5,
                ScopeId(0),
                &["std", "fs", "File"],
                false,
                false,
            )],
        );
        graph.nodes[outer_file.0].named.insert(
            b"write".to_vec(),
            vec![bind_path(
                6,
                ScopeId(0),
                &["std", "fs", "write"],
                false,
                false,
            )],
        );
        let alias_block = graph.push_node(outer_file, true, false);
        graph.nodes[alias_block.0].named.insert(
            b"File".to_vec(),
            vec![bind_type_alias(7, outer_file, &["Local"])],
        );
        graph.nodes[alias_block.0].named.insert(
            b"write".to_vec(),
            vec![bind_type_alias(8, outer_file, &["Unit"])],
        );

        let targets = build_glob_targets(&graph);

        let mut glob_val_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(ScopeId(0), &segs(&["write"]), false, &mut glob_val_ctx);
        assert!(
            glob_val_ctx.out.contains("std::fs::write"),
            "got {:?}",
            glob_val_ctx.out
        );

        let mut use_path_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(
            use_fn_block,
            &segs(&["fs", "write"]),
            false,
            &mut use_path_ctx,
        );
        assert!(
            use_path_ctx.out.contains("std::fs::write"),
            "got {:?}",
            use_path_ctx.out
        );

        let mut alias_type_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(
            alias_block,
            &segs(&["File", "create"]),
            false,
            &mut alias_type_ctx,
        );
        assert!(
            alias_type_ctx.out.is_empty(),
            "got {:?}",
            alias_type_ctx.out
        );

        let mut alias_val_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(alias_block, &segs(&["write"]), false, &mut alias_val_ctx);
        assert!(
            alias_val_ctx.out.contains("std::fs::write"),
            "got {:?}",
            alias_val_ctx.out
        );
    }

    #[test]
    fn conditional_bindings_and_cfg_modules_never_hide_other_names() {
        let mut graph = ScopeGraph::new();
        graph.nodes[0].named.insert(
            b"fs".to_vec(),
            vec![bind_cfg_path(1, ScopeId(0), &["crate", "safe"], false)],
        );
        let cfg_fs = graph.ensure_mod(ScopeId(0), b"fs");
        graph.nodes[cfg_fs.0].is_cfg = true;
        graph.nodes[cfg_fs.0]
            .globs
            .push(bind_path(2, cfg_fs, &["std", "fs"], false, false));

        let glob_scope = graph.ensure_mod(ScopeId(0), b"glob_case");
        graph.nodes[glob_scope.0].named.insert(
            b"File".to_vec(),
            vec![Binding::TypeShadow { conditional: true }],
        );
        graph.nodes[glob_scope.0].globs.push(bind_path(
            3,
            glob_scope,
            &["std", "fs"],
            false,
            false,
        ));

        let mod_scope = graph.ensure_mod(ScopeId(0), b"mod_case");
        let cfg_std = graph.ensure_mod(mod_scope, b"std");
        graph.nodes[cfg_std.0].is_cfg = true;

        let targets = build_glob_targets(&graph);

        let mut cfg_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(ScopeId(0), &segs(&["fs", "write"]), false, &mut cfg_ctx);
        assert!(
            cfg_ctx.out.contains("std::fs::write"),
            "got {:?}",
            cfg_ctx.out
        );

        let mut file_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(glob_scope, &segs(&["File", "create"]), false, &mut file_ctx);
        assert!(
            file_ctx.out.contains("std::fs::File::create"),
            "got {:?}",
            file_ctx.out
        );

        let mut std_ctx = ResolveCtx::new(&graph, &targets);
        resolve_path(
            mod_scope,
            &segs(&["std", "fs", "write"]),
            false,
            &mut std_ctx,
        );
        assert!(
            std_ctx.out.contains("std::fs::write"),
            "got {:?}",
            std_ctx.out
        );
    }

    #[test]
    fn enforces_max_resolve_steps_on_extern_alias_fanout() {
        let mut graph = ScopeGraph::new();
        let mut s_binds = vec![bind_path(0, ScopeId(0), &["std"], true, true)];
        for id in 1..=12 {
            s_binds.push(bind_path(id, ScopeId(0), &["s"], false, false));
        }
        graph.nodes[0].named.insert(b"s".to_vec(), s_binds);
        let empty = GlobTargets::new();

        let started = std::time::Instant::now();
        let mut ctx = ResolveCtx::new(&graph, &empty);
        resolve_path(ScopeId(0), &segs(&["s", "fs", "write"]), false, &mut ctx);
        let elapsed = started.elapsed();
        eprintln!("s3_resolve_elapsed_ms={}", elapsed.as_millis());
        assert!(ctx.step_limit_exceeded);
        assert_eq!(ctx.steps, MAX_RESOLVE_STEPS);
        assert_eq!(MAX_RESOLVE_STEPS, 100_000);
        assert_eq!(STEP_LIMIT_EXCEEDED, "alias resolution step limit exceeded");

        ctx.out.clear();
        resolve_path(ScopeId(0), &segs(&["std", "fs", "write"]), false, &mut ctx);
        assert!(ctx.out.contains("std::fs::write"), "got {:?}", ctx.out);
        assert!(ctx.step_limit_exceeded);

        graph.nodes[0]
            .globs
            .push(bind_path(20, ScopeId(0), &["s"], false, false));
        let glob_targets = build_glob_targets(&graph);
        let mut glob_ctx = ResolveCtx::new(&graph, &glob_targets);
        resolve_path(ScopeId(0), &segs(&["write"]), false, &mut glob_ctx);
        assert!(glob_ctx.step_limit_exceeded);
    }

    #[test]
    fn resolves_self_through_impl_assoc_target() {
        let mut graph = ScopeGraph::new();
        let trait_impl = graph.push_node(ScopeId(0), true, true);
        graph.nodes[trait_impl.0].assoc_types.insert(
            b"Handle".to_vec(),
            vec![bind_path(
                1,
                ScopeId(0),
                &["std", "fs", "File"],
                false,
                false,
            )],
        );
        let assoc_impl = graph.push_node(ScopeId(0), true, true);
        graph.nodes[assoc_impl.0].impl_assoc_target = Some(segs(&["Handle"]));
        let empty = GlobTargets::new();

        let mut ctx = ResolveCtx::new(&graph, &empty);
        resolve_path(assoc_impl, &segs(&["Self", "create"]), false, &mut ctx);
        assert!(
            ctx.out.contains("std::fs::File::create"),
            "got {:?}",
            ctx.out
        );

        let mut assoc_only_ctx = ResolveCtx::new(&graph, &empty);
        resolve_path_opts(
            assoc_impl,
            &segs(&["Self", "create"]),
            false,
            true,
            &mut assoc_only_ctx,
        );
        assert!(
            assoc_only_ctx.out.is_empty(),
            "expected self_assoc_only to skip impl_assoc_target, got {:?}",
            assoc_only_ctx.out
        );
    }
}
