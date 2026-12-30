use aho_corasick::AhoCorasick;
use rayon::prelude::*;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::sync::OnceLock;

const VALID_PROVINCES: &[u8] = &[
    11, 12, 13, 14, 15, 21, 22, 23, 31, 32, 33, 34, 35, 36, 37, 41, 42, 43, 44, 45, 46, 50, 51,
    52, 53, 54, 61, 62, 63, 64, 65, 71, 81, 82, 83,
];
const ID_WEIGHTS: [u32; 17] = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2];
const ID_CHECKSUM: [char; 11] = ['1', '0', 'X', '9', '8', '7', '6', '5', '4', '3', '2'];

const PHONE_CTX_KWS: &[&str] = &[
    "身份证",
    "家庭住址",
    "银行卡",
    "紧急联系人",
    "家长电话",
    "联系电话",
    "联系方式",
    "手机号码",
    "通信录",
    "通讯录",
    "个人简历",
    "学籍",
];

const ROSTER_SENSITIVE_KWS: &[&str] = &[
    "成绩单",
    "总评成绩",
    "平时成绩",
    "期末成绩",
    "课程成绩",
    "成绩登记表",
    "绩点",
    "补考名单",
    "挂科",
    "选票",
    "得票数",
    "赞成票",
    "投票统计",
    "民主评议",
    "违纪处分",
    "处分决定",
    "贫困认定",
    "国家助学金",
    "家庭经济困难",
    "心理筛查",
    "身份证号",
    "银行卡号",
];

const HIGH_ROSTER_KWS: &[&str] = &[
    "成绩单",
    "总评成绩",
    "选票",
    "违纪处分",
    "贫困认定",
    "国家助学金",
    "心理筛查",
];

struct PiiMatchers {
    id18_re: Regex,
    phone_re: Regex,
    stuid_re: Regex,
    phone_ctx_ac: AhoCorasick,
    roster_ac: AhoCorasick,
}

fn matchers() -> &'static PiiMatchers {
    static CELL: OnceLock<PiiMatchers> = OnceLock::new();
    CELL.get_or_init(|| PiiMatchers {
        id18_re: Regex::new(
            r"[1-8]\d{5}(?:19[4-9]\d|20[0-2]\d)(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]",
        )
        .expect("id18 regex"),
        phone_re: Regex::new(r"1[3-9]\d{9}").expect("phone regex"),
        stuid_re: Regex::new(r"[A-Za-z]?20[1-2]\d{7,10}").expect("stuid regex"),
        phone_ctx_ac: AhoCorasick::new(PHONE_CTX_KWS).expect("phone_ctx_ac"),
        roster_ac: AhoCorasick::new(ROSTER_SENSITIVE_KWS).expect("roster_ac"),
    })
}

#[derive(Debug, Clone, Deserialize)]
pub struct PiiScanRequest {
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub summary_note: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct PiiBatchItem {
    pub id: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub summary_note: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct PiiBatchRequest {
    pub items: Vec<PiiBatchItem>,
    #[serde(default = "default_only_hits")]
    pub only_hits: bool,
}

fn default_only_hits() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct PiiResult {
    pub has_pii: bool,
    pub risk_level: String,
    pub hit_types: Vec<String>,
    pub hit_count: usize,
    pub masked_evidence: String,
    pub summary: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct PiiBatchHit {
    pub id: String,
    #[serde(flatten)]
    pub result: PiiResult,
}

#[derive(Debug, Clone, Serialize)]
pub struct PiiBatchResponse {
    pub scanned: usize,
    pub hit_total: usize,
    pub elapsed_ms: f64,
    pub results: Vec<PiiBatchHit>,
}

pub fn validate_cn_id18(raw: &str) -> bool {
    let s = raw.trim().to_ascii_uppercase();
    let bytes = s.as_bytes();
    if bytes.len() != 18 {
        return false;
    }
    if !bytes[..17].iter().all(|b| b.is_ascii_digit()) {
        return false;
    }
    let last = bytes[17] as char;
    if !(last.is_ascii_digit() || last == 'X') {
        return false;
    }
    let prov: u8 = match s[0..2].parse() {
        Ok(v) => v,
        Err(_) => return false,
    };
    if !VALID_PROVINCES.contains(&prov) {
        return false;
    }
    let yr: u32 = match s[6..10].parse() {
        Ok(v) => v,
        Err(_) => return false,
    };
    let mo: u32 = match s[10..12].parse() {
        Ok(v) => v,
        Err(_) => return false,
    };
    let dy: u32 = match s[12..14].parse() {
        Ok(v) => v,
        Err(_) => return false,
    };
    if !(1940..=2025).contains(&yr) || !(1..=12).contains(&mo) || !(1..=31).contains(&dy) {
        return false;
    }
    if matches!(mo, 4 | 6 | 9 | 11) && dy > 30 {
        return false;
    }
    if mo == 2 {
        let leap = (yr % 4 == 0 && yr % 100 != 0) || (yr % 400 == 0);
        if dy > if leap { 29 } else { 28 } {
            return false;
        }
    }
    let mut total: u32 = 0;
    for i in 0..17 {
        total += ((bytes[i] - b'0') as u32) * ID_WEIGHTS[i];
    }
    ID_CHECKSUM[(total % 11) as usize] == last
}

pub fn mask_id18(s: &str) -> String {
    let up = s.to_ascii_uppercase();
    if up.len() == 18 && up.is_ascii() {
        format!("{}********{}", &up[0..6], &up[14..18])
    } else {
        "***".to_string()
    }
}

pub fn mask_phone(s: &str) -> String {
    if s.len() == 11 && s.is_ascii() {
        format!("{}****{}", &s[0..3], &s[7..11])
    } else {
        "***".to_string()
    }
}

#[inline]
fn is_ascii_alnum_boundary(hay: &[u8], start: usize, end: usize) -> bool {
    let left_ok = start == 0 || !hay[start - 1].is_ascii_alphanumeric();
    let right_ok = end >= hay.len() || !hay[end].is_ascii_alphanumeric();
    left_ok && right_ok
}

#[inline]
fn is_ascii_digit_boundary(hay: &[u8], start: usize, end: usize) -> bool {
    let left_ok = start == 0 || !hay[start - 1].is_ascii_digit();
    let right_ok = end >= hay.len() || !hay[end].is_ascii_digit();
    left_ok && right_ok
}

/// Safe UTF-8 character window extraction around a byte span [start..end].
fn char_window_slice(s: &str, byte_start: usize, byte_end: usize, radius_chars: usize) -> &str {
    let mut lo = byte_start;
    let mut count = 0usize;
    for (idx, _) in s[..byte_start].char_indices().rev() {
        lo = idx;
        count += 1;
        if count >= radius_chars {
            break;
        }
    }
    let mut hi = byte_end;
    let mut rcount = 0usize;
    for (rel_idx, ch) in s[byte_end..].char_indices() {
        hi = byte_end + rel_idx + ch.len_utf8();
        rcount += 1;
        if rcount >= radius_chars {
            break;
        }
    }
    &s[lo..hi]
}

pub fn scan_text_for_pii(text: &str, filename: &str, title: &str, summary_note: &str) -> PiiResult {
    let mut parts = Vec::with_capacity(4);
    for p in [title, filename, summary_note, text] {
        if !p.is_empty() {
            parts.push(p);
        }
    }
    let hay = parts.join("\n");
    if hay.trim().is_empty() {
        return PiiResult {
            has_pii: false,
            risk_level: "none".to_string(),
            hit_types: vec![],
            hit_count: 0,
            masked_evidence: String::new(),
            summary: String::new(),
        };
    }

    let m = matchers();
    let hay_bytes = hay.as_bytes();
    let mut hit_types: Vec<String> = Vec::new();
    let mut ev_parts: Vec<String> = Vec::new();
    let mut total_hits: usize = 0;

    // 1. 18-digit GB 11643-1999 ID numbers
    let mut valid_ids: Vec<String> = Vec::new();
    let mut seen_ids: HashSet<String> = HashSet::new();
    for mat in m.id18_re.find_iter(&hay) {
        if !is_ascii_alnum_boundary(hay_bytes, mat.start(), mat.end()) {
            continue;
        }
        let cand = mat.as_str().to_ascii_uppercase();
        if !seen_ids.contains(&cand) && validate_cn_id18(&cand) {
            seen_ids.insert(cand.clone());
            valid_ids.push(cand);
        }
    }
    if !valid_ids.is_empty() {
        hit_types.push("身份证号".to_string());
        total_hits += valid_ids.len();
        let samples = valid_ids
            .iter()
            .take(3)
            .map(|x| mask_id18(x))
            .collect::<Vec<_>>()
            .join("、");
        ev_parts.push(format!("身份证号 {} 处（如 {}）", valid_ids.len(), samples));
    }

    // 2. Mobile phone numbers (cluster >= 3 or >= 1 with sensitive context within +-40 Unicode chars)
    let mut phones: Vec<String> = Vec::new();
    let mut seen_ph: HashSet<String> = HashSet::new();
    let mut ctx_phone_hit = false;
    for mat in m.phone_re.find_iter(&hay) {
        if !is_ascii_digit_boundary(hay_bytes, mat.start(), mat.end()) {
            continue;
        }
        let ph = mat.as_str().to_string();
        if seen_ph.insert(ph.clone()) {
            phones.push(ph);
        }
        if !ctx_phone_hit {
            let win = char_window_slice(&hay, mat.start(), mat.end(), 40);
            if m.phone_ctx_ac.is_match(win) {
                ctx_phone_hit = true;
            }
        }
    }
    if phones.len() >= 3 || (!phones.is_empty() && ctx_phone_hit) {
        hit_types.push("手机号名单".to_string());
        total_hits += phones.len();
        let samples = phones
            .iter()
            .take(3)
            .map(|x| mask_phone(x))
            .collect::<Vec<_>>()
            .join("、");
        ev_parts.push(format!("手机号 {} 处（如 {}）", phones.len(), samples));
    }

    // 3. Dense student IDs + sensitive roster keywords
    let mut stu_ids: Vec<String> = Vec::new();
    let mut seen_sid: HashSet<String> = HashSet::new();
    for mat in m.stuid_re.find_iter(&hay) {
        if !is_ascii_alnum_boundary(hay_bytes, mat.start(), mat.end()) {
            continue;
        }
        let sid = mat.as_str();
        if sid.len() >= 12 && sid.starts_with("202") {
            let mo = &sid[4..6];
            if matches!(
                mo,
                "01" | "02" | "03" | "04" | "05" | "06" | "07" | "08" | "09" | "10" | "11" | "12"
            ) {
                continue;
            }
        }
        if seen_sid.insert(sid.to_string()) {
            stu_ids.push(sid.to_string());
        }
    }

    let mut matched_kw_flags = [false; 22];
    for mat in m.roster_ac.find_iter(&hay) {
        matched_kw_flags[mat.pattern().as_usize()] = true;
    }
    let matched_kws: Vec<&str> = ROSTER_SENSITIVE_KWS
        .iter()
        .enumerate()
        .filter_map(|(idx, kw)| if matched_kw_flags[idx] { Some(*kw) } else { None })
        .collect();

    if stu_ids.len() >= 5 && !matched_kws.is_empty() {
        hit_types.push("未脱敏成绩/选票/学工名单".to_string());
        total_hits += stu_ids.len();
        let kw_s = matched_kws.iter().take(3).copied().collect::<Vec<_>>().join("、");
        ev_parts.push(format!("密集学号 {} 条 + 敏感词（{}）", stu_ids.len(), kw_s));
    } else if matched_kws.len() >= 2
        && matched_kws.iter().any(|k| HIGH_ROSTER_KWS.contains(k))
        && phones.len() >= 2
    {
        hit_types.push("敏感评议/成绩/资助表".to_string());
        total_hits += matched_kws.len();
        let kw_s = matched_kws.iter().take(3).copied().collect::<Vec<_>>().join("、");
        ev_parts.push(format!("敏感表册关键词（{}）+ 联系信息", kw_s));
    }

    let has_pii = !hit_types.is_empty();
    let masked_ev: String = ev_parts.join("；").chars().take(320).collect();
    let summary = if has_pii {
        format!("检测到{}（{}）", hit_types.join("、"), masked_ev)
    } else {
        String::new()
    };

    PiiResult {
        has_pii,
        risk_level: if has_pii { "high" } else { "none" }.to_string(),
        hit_types,
        hit_count: total_hits,
        masked_evidence: masked_ev,
        summary,
    }
}

pub fn scan_batch(req: &PiiBatchRequest) -> PiiBatchResponse {
    let t0 = std::time::Instant::now();
    let scanned = req.items.len();
    let all_res: Vec<PiiBatchHit> = req
        .items
        .par_iter()
        .map(|it| PiiBatchHit {
            id: it.id.clone(),
            result: scan_text_for_pii(&it.text, &it.filename, &it.title, &it.summary_note),
        })
        .collect();
    let hit_total = all_res.iter().filter(|x| x.result.has_pii).count();
    let results = if req.only_hits {
        all_res.into_iter().filter(|x| x.result.has_pii).collect()
    } else {
        all_res
    };
    PiiBatchResponse {
        scanned,
        hit_total,
        elapsed_ms: (t0.elapsed().as_secs_f64() * 1000.0 * 100.0).round() / 100.0,
        results,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cn_id18_validation_and_adversarial() {
        // Valid GB 11643-1999 test ID: 11010519491231002X
        assert!(validate_cn_id18("11010519491231002X"));
        assert!(validate_cn_id18("11010519491231002x"));
        // Bad checksum digit
        assert!(!validate_cn_id18("110105194912310021"));
        // Invalid non-leap year Feb 29
        assert!(!validate_cn_id18("320102199902291234"));
        // Invalid province code 99
        assert!(!validate_cn_id18("99010519491231002X"));
    }

    #[test]
    fn test_19_digit_serial_not_false_positive() {
        let r = scan_text_for_pii("经费流水号 11010519491231002X9 仅供参考", "", "", "");
        assert!(!r.has_pii, "19-char token must not match ID18");
    }

    #[test]
    fn test_utf8_cjk_window_no_panic_and_phone_ctx() {
        let long_cjk = "中文教学大纲内容说明".repeat(30);
        let text = format!("{long_cjk}家长电话：13812345678{long_cjk}");
        let r = scan_text_for_pii(&text, "test.docx", "测试", "");
        assert!(r.has_pii);
        assert!(r.hit_types.contains(&"手机号名单".to_string()));
        assert!(r.masked_evidence.contains("138****5678"));
        assert!(!r.masked_evidence.contains("13812345678"));
    }

    #[test]
    fn test_timestamp_not_student_id() {
        let text = "成绩单汇总 202612301530 202612301531 202612301532 202612301533 202612301534 202612301535";
        let r = scan_text_for_pii(text, "", "", "");
        assert!(!r.has_pii, "12-digit timestamps must not trigger student ID roster");
    }

    #[test]
    fn test_dense_student_roster_triggers() {
        let text = "2026期末成绩单 Z2023010101 Z2023010102 Z2023010103 Z2023010104 Z2023010105";
        let r = scan_text_for_pii(text, "成绩单.xlsx", "", "");
        assert!(r.has_pii);
        assert!(r.hit_types.contains(&"未脱敏成绩/选票/学工名单".to_string()));
    }
}
