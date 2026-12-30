use md5::{Digest, Md5};
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

struct DedupRegexes {
    ver_tag: Regex,
    year_num: Regex,
    noise_stem: Regex,
    strip_punct: Regex,
}

fn regexes() -> &'static DedupRegexes {
    static CELL: OnceLock<DedupRegexes> = OnceLock::new();
    CELL.get_or_init(|| DedupRegexes {
        ver_tag: Regex::new(r"(?i)[_.\-\s]*v(\d+)(?:\.(\d+))?").expect("ver_tag"),
        year_num: Regex::new(r"20([1-2]\d)").expect("year_num"),
        noise_stem: Regex::new(
            r"(?i)(?:【[^】]{1,16}】|\[[^\]]{1,16}\]|\(\d+\)|（\d+）|[-_—\s]*(?:初稿|修改稿|修改版|修订版|定稿|终稿|最终版|最新版|核对版|打印版|备份|副本|copy|v\d+(?:\.\d+)?|20\d{2}(?:[-—]20\d{2})?[春秋]?|20\d{4,6}))",
        )
        .expect("noise_stem"),
        strip_punct: Regex::new(r#"[\s_\-—–·.,，。：:；;（）()《》【】\[\]"'/\\]+"#).expect("strip_punct"),
    })
}

#[derive(Debug, Clone, Deserialize)]
pub struct DedupDocInput {
    pub id: String,
    #[serde(default)]
    pub rel_path: String,
    #[serde(default)]
    pub std_dir: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub ext: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub course_code: String,
    #[serde(default)]
    pub access_tier: String,
    #[serde(default)]
    pub bytes: i64,
    #[serde(default)]
    pub mtime_ns: i64,
    #[serde(default)]
    pub sha256: String,
    #[serde(default)]
    pub text_len: i64,
    #[serde(default)]
    pub extracted_text: String,
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub hidden: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DedupRequest {
    pub docs: Vec<DedupDocInput>,
    #[serde(default = "default_min_sim")]
    pub min_sim: f64,
    #[serde(default = "default_max_clusters")]
    pub max_clusters: usize,
}

fn default_min_sim() -> f64 {
    0.55
}

fn default_max_clusters() -> usize {
    120
}

#[derive(Debug, Clone, Serialize)]
pub struct DedupItemOut {
    pub id: String,
    pub title: String,
    pub filename: String,
    pub ext: String,
    pub rel_path: String,
    pub std_dir: String,
    pub category: String,
    pub course_code: String,
    pub access_tier: String,
    pub bytes: i64,
    pub text_len: i64,
    pub hidden: bool,
    pub pinned: bool,
    pub is_recommended: bool,
    pub role_label: String,
    pub similarity_pct: i64,
    pub diff_chars: i64,
    pub diff_label: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct DedupClusterOut {
    pub cluster_id: String,
    pub topic: String,
    pub category: String,
    pub course_code: String,
    pub version_count: usize,
    pub cross_folder: bool,
    pub folder_count: usize,
    pub max_similarity_pct: i64,
    pub active_old_count: usize,
    pub recommended_id: String,
    pub old_ids: Vec<String>,
    pub items: Vec<DedupItemOut>,
}

#[derive(Debug, Clone, Serialize)]
pub struct DedupSummary {
    pub scanned_unique_docs: usize,
    pub total_clusters: usize,
    pub cross_folder_clusters: usize,
    pub cleanable_old_drafts: usize,
    pub high_sim_old_drafts: usize,
    pub engine: String,
    pub elapsed_ms: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct DedupResponse {
    pub summary: DedupSummary,
    pub clusters: Vec<DedupClusterOut>,
}

fn file_stem(filename: &str) -> &str {
    let base = filename.rsplit(['/', '\\']).next().unwrap_or(filename);
    match base.rfind('.') {
        Some(pos) if pos > 0 => &base[..pos],
        _ => base,
    }
}

pub fn normalize_core_stem(title: &str, filename: &str) -> String {
    let re = regexes();
    let raw = if !title.trim().is_empty() {
        title.trim()
    } else {
        file_stem(filename)
    };
    let s1 = re.noise_stem.replace_all(raw, " ");
    let s2 = re.noise_stem.replace_all(&s1, " ");
    re.strip_punct.replace_all(&s2, "").to_lowercase()
}

/// Compact 64-bit FNV-1a hashed 3-gram Unicode character shingles, sorted & deduplicated.
/// Eliminates millions of heap-allocated short String objects.
fn extract_shingles(text: &str, max_chars: usize) -> Vec<u64> {
    let re = regexes();
    let prefix: String = text.chars().take(max_chars).collect();
    let clean: Vec<char> = re
        .strip_punct
        .replace_all(&prefix, "")
        .to_lowercase()
        .chars()
        .collect();
    if clean.len() < 18 {
        return Vec::new();
    }
    let mut hashes = Vec::with_capacity(clean.len() - 2);
    for w in clean.windows(3) {
        let mut h: u64 = 0xcbf29ce484222325;
        for &ch in w {
            let v = ch as u32;
            h ^= (v & 0xff) as u64;
            h = h.wrapping_mul(0x100000001b3);
            h ^= ((v >> 8) & 0xff) as u64;
            h = h.wrapping_mul(0x100000001b3);
            h ^= ((v >> 16) & 0xff) as u64;
            h = h.wrapping_mul(0x100000001b3);
        }
        hashes.push(h);
    }
    hashes.sort_unstable();
    hashes.dedup();
    hashes
}

/// Two-pointer exact Jaccard similarity over sorted deduplicated u64 shingle slices.
pub fn jaccard_sorted(a: &[u64], b: &[u64]) -> f64 {
    if a.is_empty() || b.is_empty() {
        return 0.0;
    }
    let (mut i, mut j, mut inter) = (0usize, 0usize, 0usize);
    while i < a.len() && j < b.len() {
        if a[i] == b[j] {
            inter += 1;
            i += 1;
            j += 1;
        } else if a[i] < b[j] {
            i += 1;
        } else {
            j += 1;
        }
    }
    if inter == 0 {
        return 0.0;
    }
    let union = a.len() + b.len() - inter;
    (inter as f64) / (union as f64)
}

fn ext_rank(ext: &str) -> i32 {
    match ext.to_ascii_lowercase().as_str() {
        ".docx" | ".xlsx" | ".pptx" => 4,
        ".pdf" | ".md" => 3,
        ".doc" | ".xls" | ".ppt" => 2,
        ".txt" => 1,
        _ => 0,
    }
}

fn version_score(r: &DedupDocInput) -> (i32, i32, i32, i32, i32, i32, i64, i64) {
    let re = regexes();
    let fn_s = format!("{} {}", r.title, r.filename);
    let mut v_maj = 0i32;
    let mut v_min = 0i32;
    for cap in re.ver_tag.captures_iter(&fn_s) {
        let a: i32 = cap.get(1).and_then(|m| m.as_str().parse().ok()).unwrap_or(0);
        let b: i32 = cap.get(2).and_then(|m| m.as_str().parse().ok()).unwrap_or(0);
        if (a, b) > (v_maj, v_min) {
            v_maj = a;
            v_min = b;
        }
    }
    let is_final = if ["定稿", "终稿", "最终版", "正式版", "已定"]
        .iter()
        .any(|k| fn_s.contains(k))
    {
        1
    } else {
        0
    };
    let is_draft = if ["初稿", "草稿", "旧版", "已替换", "备份", "副本"]
        .iter()
        .any(|k| fn_s.contains(k))
    {
        -1
    } else {
        0
    };
    let mut max_yr = 0i32;
    for cap in re.year_num.captures_iter(&fn_s) {
        if let Some(m) = cap.get(1) {
            if let Ok(y) = m.as_str().parse::<i32>() {
                if y > max_yr {
                    max_yr = y;
                }
            }
        }
    }
    (
        if r.pinned { 1 } else { 0 },
        is_final + is_draft,
        v_maj,
        v_min,
        max_yr,
        ext_rank(&r.ext),
        r.mtime_ns,
        r.text_len,
    )
}

fn version_role_label(r: &DedupDocInput, is_best: bool, best: &DedupDocInput, sim: f64) -> String {
    if is_best {
        return "推荐保留最新版".to_string();
    }
    let fn_s = format!("{} {}", r.title, r.filename);
    if fn_s.contains("初稿") || fn_s.contains("草稿") {
        return "历史初稿".to_string();
    }
    if fn_s.contains("修改") || fn_s.contains("修订") {
        return "过程修改版".to_string();
    }
    if r.ext != best.ext && sim >= 0.90 {
        return format!("异格式副本（{}）", r.ext);
    }
    if r.mtime_ns < best.mtime_ns {
        return "较早历史版本".to_string();
    }
    "近似多版本".to_string()
}

fn md5_hex(s: &str) -> String {
    let mut hasher = Md5::new();
    hasher.update(s.as_bytes());
    let digest = hasher.finalize();
    let mut out = String::with_capacity(32);
    for b in digest {
        out.push_str(&format!("{:02x}", b));
    }
    out
}

fn parent_dir(rel_path: &str) -> String {
    match rel_path.rfind('/') {
        Some(pos) => rel_path[..pos].to_string(),
        None => String::new(),
    }
}

pub fn find_near_duplicate_clusters(req: &DedupRequest) -> DedupResponse {
    let t0 = std::time::Instant::now();
    let re = regexes();

    // Collapse exact SHA-256 duplicates first (preserve input order, expected mtime_ns DESC)
    let mut reps: Vec<&DedupDocInput> = Vec::with_capacity(req.docs.len());
    let mut seen_sha: HashSet<&str> = HashSet::new();
    for d in &req.docs {
        if !d.sha256.is_empty() {
            if !seen_sha.insert(d.sha256.as_str()) {
                continue;
            }
        }
        reps.push(d);
    }

    let n = reps.len();
    let mut stem_buckets: HashMap<String, Vec<usize>> = HashMap::new();
    let mut head_buckets: HashMap<String, Vec<usize>> = HashMap::new();
    let mut shingles_map: Vec<Vec<u64>> = vec![Vec::new(); n];

    for (idx, r) in reps.iter().enumerate() {
        let stem = normalize_core_stem(&r.title, &r.filename);
        if stem.chars().count() >= 5 {
            stem_buckets.entry(stem).or_default().push(idx);
        }
        if r.extracted_text.chars().count() >= 80 {
            shingles_map[idx] = extract_shingles(&r.extracted_text, 2400);
            let head_prefix: String = r.extracted_text.chars().take(600).collect();
            let clean_chars: Vec<char> = re
                .strip_punct
                .replace_all(&head_prefix, "")
                .to_lowercase()
                .chars()
                .collect();
            if clean_chars.len() >= 60 {
                let positions = [0, clean_chars.len() / 3, (clean_chars.len() * 2) / 3];
                for pos in positions {
                    let end = (pos + 24).min(clean_chars.len());
                    if end - pos >= 20 {
                        let seg: String = clean_chars[pos..end].iter().collect();
                        let hk = md5_hex(&seg)[..12].to_string();
                        head_buckets.entry(hk).or_default().push(idx);
                    }
                }
            }
        }
    }

    let mut parent: Vec<usize> = (0..n).collect();
    fn uf_find(parent: &mut [usize], mut x: usize) -> usize {
        while parent[x] != x {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        x
    }
    fn uf_union(parent: &mut [usize], a: usize, b: usize) {
        let ra = uf_find(parent, a);
        let rb = uf_find(parent, b);
        if ra != rb {
            parent[rb] = ra;
        }
    }

    let mut pair_sims: HashMap<(usize, usize), f64> = HashMap::new();

    // 1) Same core stem bucket
    for idxs in stem_buckets.values() {
        if !(2..=25).contains(&idxs.len()) {
            continue;
        }
        for i in 0..idxs.len() {
            for j in (i + 1)..idxs.len() {
                let (a, b) = (idxs[i], idxs[j]);
                let sa = &shingles_map[a];
                let sb = &shingles_map[b];
                if !sa.is_empty() && !sb.is_empty() {
                    let sim = jaccard_sorted(sa, sb);
                    if sim >= 0.35 {
                        uf_union(&mut parent, a, b);
                        pair_sims.insert((a.min(b), a.max(b)), sim);
                    }
                } else {
                    uf_union(&mut parent, a, b);
                    pair_sims.insert((a.min(b), a.max(b)), 0.72);
                }
            }
        }
    }

    // 2) Cross-filename LSH head bucket
    let mut checked_pairs: HashSet<(usize, usize)> = HashSet::new();
    for idxs in head_buckets.values() {
        if !(2..=18).contains(&idxs.len()) {
            continue;
        }
        for i in 0..idxs.len() {
            for j in (i + 1)..idxs.len() {
                let a = idxs[i].min(idxs[j]);
                let b = idxs[i].max(idxs[j]);
                if !checked_pairs.insert((a, b)) {
                    continue;
                }
                let sa = &shingles_map[a];
                let sb = &shingles_map[b];
                if sa.is_empty() || sb.is_empty() {
                    continue;
                }
                let la = sa.len() as f64;
                let lb = sb.len() as f64;
                if la.min(lb) / la.max(lb) < req.min_sim * 0.8 {
                    continue;
                }
                let sim = jaccard_sorted(sa, sb);
                if sim >= req.min_sim {
                    uf_union(&mut parent, a, b);
                    pair_sims.insert((a, b), sim);
                }
            }
        }
    }

    let mut groups: HashMap<usize, Vec<usize>> = HashMap::new();
    for idx in 0..n {
        let root = uf_find(&mut parent, idx);
        groups.entry(root).or_default().push(idx);
    }

    let mut clusters: Vec<DedupClusterOut> = Vec::new();
    for (_, mut idxs) in groups {
        if idxs.len() < 2 {
            continue;
        }
        idxs.sort_by(|&a, &b| version_score(reps[b]).cmp(&version_score(reps[a])));
        let best_i = idxs[0];
        let best_r = reps[best_i];
        let best_sh = &shingles_map[best_i];
        let best_len = best_r.text_len;
        let mut dirs_set: HashSet<String> = HashSet::new();
        let mut items_out: Vec<DedupItemOut> = Vec::with_capacity(idxs.len());
        let mut max_sim = 0.0f64;
        let mut active_old_cnt = 0usize;

        for (pos, &i) in idxs.iter().enumerate() {
            let r = reps[i];
            let eff_dir = if !r.std_dir.is_empty() {
                r.std_dir.clone()
            } else {
                parent_dir(&r.rel_path)
            };
            dirs_set.insert(eff_dir.clone());

            let (sim, diff_chars, diff_label) = if pos == 0 {
                (1.0, 0i64, "基准最新版".to_string())
            } else {
                let pk = (best_i.min(i), best_i.max(i));
                let s = if let Some(&v) = pair_sims.get(&pk) {
                    v
                } else if !best_sh.is_empty() && !shingles_map[i].is_empty() {
                    jaccard_sorted(best_sh, &shingles_map[i])
                } else {
                    0.72
                };
                if s > max_sim {
                    max_sim = s;
                }
                let dc = r.text_len - best_len;
                let dl = if best_len == 0 && r.text_len == 0 {
                    let kb = ((r.bytes - best_r.bytes) as f64) / 1024.0;
                    format!("大小差 {:+.1} KB", kb)
                } else if dc == 0 {
                    "正文字数一致（修订细节/格式不同）".to_string()
                } else {
                    format!("较最新版{} {} 字", if dc > 0 { "多" } else { "少" }, dc.abs())
                };
                if !r.hidden {
                    active_old_cnt += 1;
                }
                (s, dc, dl)
            };

            items_out.push(DedupItemOut {
                id: r.id.clone(),
                title: r.title.clone(),
                filename: r.filename.clone(),
                ext: r.ext.clone(),
                rel_path: r.rel_path.clone(),
                std_dir: eff_dir,
                category: r.category.clone(),
                course_code: r.course_code.clone(),
                access_tier: r.access_tier.clone(),
                bytes: r.bytes,
                text_len: r.text_len,
                hidden: r.hidden,
                pinned: r.pinned,
                is_recommended: pos == 0,
                role_label: version_role_label(r, pos == 0, best_r, sim),
                similarity_pct: (sim * 100.0).round() as i64,
                diff_chars,
                diff_label,
            });
        }

        let mut sorted_ids: Vec<&str> = items_out.iter().map(|x| x.id.as_str()).collect();
        sorted_ids.sort_unstable();
        let cid = md5_hex(&sorted_ids.join("|"))[..10].to_string();
        let old_ids: Vec<String> = items_out[1..]
            .iter()
            .filter(|x| !x.hidden)
            .map(|x| x.id.clone())
            .collect();
        let topic: String = best_r.title.chars().take(48).collect();

        clusters.push(DedupClusterOut {
            cluster_id: cid,
            topic,
            category: best_r.category.clone(),
            course_code: best_r.course_code.clone(),
            version_count: items_out.len(),
            cross_folder: dirs_set.len() >= 2,
            folder_count: dirs_set.len(),
            max_similarity_pct: (max_sim * 100.0).round() as i64,
            active_old_count: active_old_cnt,
            recommended_id: best_r.id.clone(),
            old_ids,
            items: items_out,
        });
    }

    clusters.sort_by(|a, b| {
        (b.active_old_count > 0)
            .cmp(&(a.active_old_count > 0))
            .then_with(|| b.cross_folder.cmp(&a.cross_folder))
            .then_with(|| b.max_similarity_pct.cmp(&a.max_similarity_pct))
            .then_with(|| b.version_count.cmp(&a.version_count))
            .then_with(|| a.cluster_id.cmp(&b.cluster_id))
    });

    let total_clusters = clusters.len();
    let cross_folder_clusters = clusters.iter().filter(|c| c.cross_folder).count();
    let cleanable_old_drafts: usize = clusters.iter().map(|c| c.active_old_count).sum();
    let high_sim_old_drafts: usize = clusters
        .iter()
        .filter(|c| c.max_similarity_pct >= 80)
        .map(|c| c.active_old_count)
        .sum();
    clusters.truncate(req.max_clusters);

    DedupResponse {
        summary: DedupSummary {
            scanned_unique_docs: n,
            total_clusters,
            cross_folder_clusters,
            cleanable_old_drafts,
            high_sim_old_drafts,
            engine: "sacm-core-rs".to_string(),
            elapsed_ms: (t0.elapsed().as_secs_f64() * 1000.0 * 100.0).round() / 100.0,
        },
        clusters,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_stem_and_dedup_cluster() {
        assert_eq!(
            normalize_core_stem("【2026】数字视听语言课程大纲_初稿v1", ""),
            "数字视听语言课程大纲"
        );
        let body = "本课程面向广播电视编导与数字媒体艺术专业本科生，重点训练镜头语言、场面调度与剪辑节奏控制能力，涵盖十六周实践教学安排与期末创作考核标准。".repeat(3);
        let req = DedupRequest {
            docs: vec![
                DedupDocInput {
                    id: "d2".into(),
                    rel_path: "college/2026/大纲_定稿v2.docx".into(),
                    std_dir: "college/2026".into(),
                    filename: "数字视听语言课程大纲_定稿v2.docx".into(),
                    title: "数字视听语言课程大纲_定稿v2".into(),
                    ext: ".docx".into(),
                    category: "课程大纲".into(),
                    course_code: "C01".into(),
                    access_tier: "teacher".into(),
                    bytes: 40960,
                    mtime_ns: 200,
                    sha256: "sha_a".into(),
                    text_len: body.chars().count() as i64,
                    extracted_text: body.clone(),
                    pinned: false,
                    hidden: false,
                },
                DedupDocInput {
                    id: "d1".into(),
                    rel_path: "college/2025/大纲_初稿v1.doc".into(),
                    std_dir: "college/2025".into(),
                    filename: "数字视听语言课程大纲_初稿v1.doc".into(),
                    title: "数字视听语言课程大纲_初稿v1".into(),
                    ext: ".doc".into(),
                    category: "课程大纲".into(),
                    course_code: "C01".into(),
                    access_tier: "teacher".into(),
                    bytes: 38000,
                    mtime_ns: 100,
                    sha256: "sha_b".into(),
                    text_len: (body.chars().count() as i64) - 5,
                    extracted_text: format!("{body}补充"),
                    pinned: false,
                    hidden: false,
                },
            ],
            min_sim: 0.55,
            max_clusters: 50,
        };
        let resp = find_near_duplicate_clusters(&req);
        assert_eq!(resp.summary.total_clusters, 1);
        assert_eq!(resp.clusters[0].recommended_id, "d2");
        assert!(resp.clusters[0].cross_folder);
        assert_eq!(resp.clusters[0].old_ids, vec!["d1".to_string()]);
    }
}
