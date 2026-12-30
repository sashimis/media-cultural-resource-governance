use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use walkdir::WalkDir;

const SKIP_EXTS: &[&str] = &[
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".rmvb", ".mp3", ".wav", ".m4a", ".ds_store",
];

#[derive(Debug, Clone)]
pub struct RootGuard {
    roots: Vec<PathBuf>,
}

impl RootGuard {
    pub fn from_env() -> Self {
        let raw = std::env::var("CORE_ALLOWED_ROOTS").unwrap_or_else(|_| {
            "/sources/college_share,/sources/public_share,/uploads,/media_vault,/media_state,/state"
                .to_string()
        });
        let roots = raw
            .split(',')
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .filter_map(|p| std::fs::canonicalize(p).ok().or_else(|| Some(PathBuf::from(p))))
            .collect();
        Self { roots }
    }

    #[cfg(test)]
    pub fn from_roots(roots: Vec<PathBuf>) -> Self {
        let canon = roots
            .into_iter()
            .filter_map(|p| std::fs::canonicalize(&p).ok().or(Some(p)))
            .collect();
        Self { roots: canon }
    }

    pub fn resolve_existing(&self, raw: &str) -> Result<PathBuf, &'static str> {
        if raw.is_empty() || raw.contains('\0') {
            return Err("invalid_path");
        }
        let canon = std::fs::canonicalize(raw).map_err(|_| "not_found")?;
        if self.roots.iter().any(|r| canon == *r || canon.starts_with(r)) {
            Ok(canon)
        } else {
            Err("forbidden")
        }
    }

    /// Resolve a file path that may not exist yet (validates its existing parent directory).
    pub fn resolve_writable(&self, raw: &str) -> Result<PathBuf, &'static str> {
        if raw.is_empty() || raw.contains('\0') {
            return Err("invalid_path");
        }
        let p = Path::new(raw);
        let parent = p.parent().ok_or("invalid_path")?;
        let fname = p.file_name().ok_or("invalid_path")?;
        if fname == "." || fname == ".." {
            return Err("forbidden");
        }
        let canon_parent = std::fs::canonicalize(parent).map_err(|_| "not_found")?;
        if !self
            .roots
            .iter()
            .any(|r| canon_parent == *r || canon_parent.starts_with(r))
        {
            return Err("forbidden");
        }
        let full = canon_parent.join(fname);
        if full.exists() {
            let canon_full = std::fs::canonicalize(&full).map_err(|_| "not_found")?;
            if !self
                .roots
                .iter()
                .any(|r| canon_full == *r || canon_full.starts_with(r))
            {
                return Err("forbidden");
            }
            return Ok(canon_full);
        }
        Ok(full)
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct Sha256Request {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub paths: Vec<String>,
    #[serde(default)]
    pub sampled_64m: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct Sha256ItemOut {
    pub path: String,
    pub ok: bool,
    pub sha256: String,
    pub bytes: u64,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub error: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct Sha256Response {
    pub ok: bool,
    pub sha256: String,
    pub bytes: u64,
    pub elapsed_ms: f64,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub items: Vec<Sha256ItemOut>,
}

/// 64 KiB fixed stack-buffer streaming SHA-256.
/// When `sampled_64m` is true, matches `doc_indexer.sha256_file` bit-for-bit:
/// files > 64 MiB hash `size.to_string() + first 2 MiB + last 2 MiB`.
pub fn sha256_file(path: &Path, sampled_64m: bool) -> std::io::Result<(String, u64)> {
    const LIMIT_BYTES: u64 = 64 * 1024 * 1024;
    const SAMPLE_BYTES: usize = 2 * 1024 * 1024;
    let mut f = File::open(path)?;
    let sz = f.metadata()?.len();
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];

    if !sampled_64m || sz <= LIMIT_BYTES {
        loop {
            let n = f.read(&mut buf)?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
        }
    } else {
        hasher.update(sz.to_string().as_bytes());
        let mut rem = SAMPLE_BYTES;
        while rem > 0 {
            let to_read = rem.min(buf.len());
            let n = f.read(&mut buf[..to_read])?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
            rem -= n;
        }
        let tail_start = sz.saturating_sub(SAMPLE_BYTES as u64);
        f.seek(SeekFrom::Start(tail_start))?;
        let mut rem2 = SAMPLE_BYTES;
        while rem2 > 0 {
            let to_read = rem2.min(buf.len());
            let n = f.read(&mut buf[..to_read])?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
            rem2 -= n;
        }
    }

    let digest = hasher.finalize();
    let mut hex = String::with_capacity(64);
    for b in digest {
        hex.push_str(&format!("{:02x}", b));
    }
    Ok((hex, sz))
}

pub fn handle_sha256(guard: &RootGuard, req: &Sha256Request) -> Result<Sha256Response, &'static str> {
    let t0 = std::time::Instant::now();
    if !req.paths.is_empty() {
        let items: Vec<Sha256ItemOut> = req
            .paths
            .par_iter()
            .map(|p| match guard.resolve_existing(p) {
                Ok(canon) => match sha256_file(&canon, req.sampled_64m) {
                    Ok((h, b)) => Sha256ItemOut {
                        path: p.clone(),
                        ok: true,
                        sha256: h,
                        bytes: b,
                        error: String::new(),
                    },
                    Err(e) => Sha256ItemOut {
                        path: p.clone(),
                        ok: false,
                        sha256: String::new(),
                        bytes: 0,
                        error: e.to_string(),
                    },
                },
                Err(code) => Sha256ItemOut {
                    path: p.clone(),
                    ok: false,
                    sha256: String::new(),
                    bytes: 0,
                    error: code.to_string(),
                },
            })
            .collect();
        return Ok(Sha256Response {
            ok: true,
            sha256: String::new(),
            bytes: 0,
            elapsed_ms: (t0.elapsed().as_secs_f64() * 1000.0 * 100.0).round() / 100.0,
            items,
        });
    }

    let canon = guard.resolve_existing(&req.path)?;
    let (h, b) = sha256_file(&canon, req.sampled_64m).map_err(|_| "io_error")?;
    Ok(Sha256Response {
        ok: true,
        sha256: h,
        bytes: b,
        elapsed_ms: (t0.elapsed().as_secs_f64() * 1000.0 * 100.0).round() / 100.0,
        items: vec![],
    })
}

#[derive(Debug, Clone, Deserialize)]
pub struct FsScanRequest {
    pub root: String,
    #[serde(default)]
    pub compute_sha256: bool,
    #[serde(default = "default_true")]
    pub sampled_64m: bool,
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize)]
pub struct FsScanEntry {
    pub rel_path: String,
    pub ext: String,
    pub bytes: u64,
    pub mtime_ns: i64,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub sha256: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct FsScanResponse {
    pub ok: bool,
    pub count: usize,
    pub elapsed_ms: f64,
    pub files: Vec<FsScanEntry>,
}

pub fn handle_fs_scan(guard: &RootGuard, req: &FsScanRequest) -> Result<FsScanResponse, &'static str> {
    let t0 = std::time::Instant::now();
    let canon_root = guard.resolve_existing(&req.root)?;
    let raw_files: Vec<PathBuf> = WalkDir::new(&canon_root)
        .follow_links(false)
        .into_iter()
        .filter_entry(|e| {
            let name = e.file_name().to_string_lossy();
            if e.depth() > 0 && (name.starts_with('.') || name.starts_with('@') || name.starts_with("~$")) {
                return false;
            }
            true
        })
        .filter_map(|e| e.ok())
        .filter(|e| e.file_type().is_file())
        .map(|e| e.into_path())
        .collect();

    let mut files: Vec<FsScanEntry> = raw_files
        .par_iter()
        .filter_map(|p| {
            let ext = p
                .extension()
                .map(|x| format!(".{}", x.to_string_lossy().to_ascii_lowercase()))
                .unwrap_or_default();
            if SKIP_EXTS.contains(&ext.as_str()) {
                return None;
            }
            let meta = std::fs::metadata(p).ok()?;
            let rel = p.strip_prefix(&canon_root).ok()?;
            let rel_s = rel.to_string_lossy().replace('\\', "/");
            let mtime_ns = meta.mtime().saturating_mul(1_000_000_000) + meta.mtime_nsec();
            let sha256 = if req.compute_sha256 {
                sha256_file(p, req.sampled_64m).map(|x| x.0).unwrap_or_default()
            } else {
                String::new()
            };
            Some(FsScanEntry {
                rel_path: rel_s,
                ext,
                bytes: meta.len(),
                mtime_ns,
                sha256,
            })
        })
        .collect();
    files.sort_by(|a, b| a.rel_path.cmp(&b.rel_path));
    Ok(FsScanResponse {
        ok: true,
        count: files.len(),
        elapsed_ms: (t0.elapsed().as_secs_f64() * 1000.0 * 100.0).round() / 100.0,
        files,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn test_root_guard_blocks_traversal() {
        let dir = std::env::temp_dir().join("sacm_core_guard_test");
        let _ = std::fs::create_dir_all(&dir);
        let f = dir.join("ok.txt");
        std::fs::write(&f, b"hello sacm").unwrap();
        let guard = RootGuard::from_roots(vec![dir.clone()]);
        assert!(guard.resolve_existing(f.to_str().unwrap()).is_ok());
        assert_eq!(guard.resolve_existing("/etc/passwd"), Err("forbidden"));
        let trav = format!("{}/../../../../../../../../etc/passwd", dir.display());
        assert_eq!(guard.resolve_existing(&trav), Err("forbidden"));
        let (h, sz) = sha256_file(&f, false).unwrap();
        assert_eq!(sz, 10);
        assert_eq!(h.len(), 64);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_sha256_empty_file() {
        let dir = std::env::temp_dir().join("sacm_core_empty_sha");
        let _ = std::fs::create_dir_all(&dir);
        let f = dir.join("empty.bin");
        let mut fh = File::create(&f).unwrap();
        fh.flush().unwrap();
        let (h, sz) = sha256_file(&f, true).unwrap();
        assert_eq!(sz, 0);
        assert_eq!(
            h,
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }
}
