# Media & Cultural Resource Governance Suite (V3.1 / V3.8 + Rust Core V1.0)

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

> **English Summary**: An open-source, self-hosted, low-footprint NAS suite for **campus audiovisual media archiving with 4-stage multimodal subtitle calibration & human refinement lock (S1 V3.0)**, **campus course document & syllabus studio with dual-engine online rendering, PII privacy firewall, 119-course 5D completeness audit, and an on-demand 3B local governance agent (S1-Doc V3.7)**, and **decoupled regional public cultural venue multi-constraint matching & counterfactual simulation (S2 V1.0)**. Designed for low-power x86 NAS hardware (e.g., Intel N150, 16 GB RAM) with zero-reboot Docker deployment and **0 MB idle LLM weight memory**.

---

## 一、项目定位与三模块解耦架构

本开源套件由三个**数据库隔离、端口独立、可按需单独部署**的轻量级 Web 与后台治理模块组成（S1 与 S1-Doc 前台严格零跨端口跳转，S1 与 S2 仅通过脱敏 JSON Schema 协议衔接）：

| 子系统 | 目录 | 核心定位 | 默认端口 |
| :--- | :--- | :--- | :---: |
| **S1：高校影像作品媒体库与文化资源分析系统（V3.0）** | [`packages/campus-cultural-resource-system/`](packages/campus-cultural-resource-system/) | 学院典藏智库风 UI（展签式卡片＋取景框上传区＋119 门专业课模糊检索）、40 类影音图文上传与核显硬转码（`/dev/dri`）、片头/片尾演职离线 OCR 预填、**搜台词跳秒拉片与在线人工精校防覆盖锁**、四维权利判定与受控供给导出 | `8090` |
| **S1-Doc & Agent：课程文档知识库（V3.7）＋ 双模态统一智能体（V3.0）** | [`packages/campus-course-doclib-system/`](packages/campus-course-doclib-system/) | 三栏居中宽幅「A4 沉浸精读工作台」（Word/Excel/PDF/PPT 双引擎原版式在线渲染＋右侧课程五维检视栏）、**四步双模态影视字幕融合引擎**（`faster-whisper-large-v3-turbo` INT8 逐字切轴 ＋ `cv2` 跳帧 8 联竖向拼图 `RapidOCR` ＋ 本机按需 `Qwen2.5-3B` 语义仲裁）、文件/目录规范命名治理、119 门课五维齐套率体检、PII 敏感隐私自动锁定防火墙、近似多版本聚类与每晚 14 天热备快照 | `8091` / `8092` |
| **S1-Core-RS：高速治理与流式内核（Rust V1.0）** | [`packages/cultural-asset-core-rs/`](packages/cultural-asset-core-rs/) | 单文件 `3.6 MB` `x86_64-linux-musl` 静态二进制（Axum + Tokio + Rayon，空载 `2.5 MiB`）：DFA 线性 PII 防火墙（59.9× 加速）、紧凑 `u64` 3-gram 近似多版本聚类、64 KiB 栈缓冲流式 SHA-256 与并行扫盘、`pwrite` 分片写入与异步 `HTTP Range 206` 流媒体，并原生接管 `llama-server` 按需启停代理；Python 侧全链路内置自动超时回退 | `8093` / `11434` |
| **S2：区域文化资源供给分析系统（V1.0）** | [`packages/regional-cultural-supply-system/`](packages/regional-cultural-supply-system/) | 面向社区文化中心与基层公共文化场馆：消费上游脱敏供给目录与撤回清单、六道硬约束可解释筛除与零匹配缺口归因、反事实改进情景测算（What-If）、四态投放漏斗与去重问题复测闭环 | `18770` |

### 系统架构图（均附原生可编辑 `.drawio` 源文件）

- **S1 总体功能与数据治理架构**：[`docs/S1_architecture.png`](docs/S1_architecture.png)（源图：[`docs/S1_architecture.drawio`](docs/S1_architecture.drawio)）
- **S1-Doc 课程文档知识库与四步双模态智能体架构**：[`docs/S3_doclib_multimodal_agent_architecture.png`](docs/S3_doclib_multimodal_agent_architecture.png)（源图：[`docs/S3_doclib_multimodal_agent_architecture.drawio`](docs/S3_doclib_multimodal_agent_architecture.drawio)）
- **S1-Core-RS Python + Rust 混合高速治理内核架构**：[`docs/S4_rust_hybrid_governance_core_architecture.png`](docs/S4_rust_hybrid_governance_core_architecture.png)（源图：[`docs/S4_rust_hybrid_governance_core_architecture.drawio`](docs/S4_rust_hybrid_governance_core_architecture.drawio)）
- **S2 多约束配对、情景测算与投放复测架构**：[`docs/S2_architecture.png`](docs/S2_architecture.png)（源图：[`docs/S2_architecture.drawio`](docs/S2_architecture.drawio)）

![S3 DocLib & Multimodal Agent Architecture](docs/S3_doclib_multimodal_agent_architecture.png)

---

## 二、V3.0 / V3.7 核心升级特性

### 1. 四步双模态影视字幕融合与在线人工精校（`agent/asr_worker.py` ＋ `S1 V3.0`）
- **第 0 步（软字幕直抽）**：优先检测人工外挂字幕或视频内封软字幕轨，命中则零误差直抽。
- **第 1 步（高精度语音逐字定轴）**：独立子进程运行 `faster-whisper-large-v3-turbo`（INT8 量化，开启 `word_timestamps=True` 与 `condition_on_previous_text=False`），基于逐字停顿与句末标点自动切分自然句级时间轴并修正跨音乐间奏首字拉长；子进程退出即 100% 归还操作系统内存。
- **第 2 步（底部硬字幕 8 联竖向拼图 `RapidOCR` 复核）**：通过 `cv2.VideoCapture` 按语音段时间戳直接跳帧采样底部 25% 字幕窄条，经灰度差静止帧跳过后将 8 条拼为一张 736px 宽整图单次检测（较逐条放大提速 11 倍以上），自动过滤双语英文字幕副行并合并同段分句。
- **第 3 步（高置信硬字幕直通 ＋ 按需 `Qwen2.5-3B` 语义仲裁）**：OCR 平均置信度 ≥ 0.85 的硬字幕直接标为 `ocr_verified` 绝不乱改；中低置信度或无硬字幕低置信语音按批送入本机按需 `Qwen2.5-3B-Instruct`（GGUF 4-bit）做同音近形约束校对，经字数漂移与防元话语护栏校验后立即调用 `POST /unload` 将 3B 权重内存归零（`0 MB`）。
- **第 4 步（来源徽标与人工精校永久防覆盖锁）**：播放弹窗逐句展示来源徽标（`画面字幕` / `音画语义校准` / `✓ 人工精校` / `语音识别`），支持原地点击 `✎ 精校` 修改并写入 `human_verified=1`（含 PII 扫描与 `.vtt` 实时回写），后续后台重扫绝不覆盖人工校对句。

### 2. 课程文档与教案知识库 V3.7（`packages/campus-course-doclib-system/`）
- **三栏宽幅 A4 沉浸精读工作台**：左侧文档目录树 ＋ 中央双引擎原版式在线渲染（Word/Excel/PPT/PDF/Markdown 均可在线阅读与切工作表）＋ 右侧课程五维齐套率与治理检视栏；支持「精读工作台 / 卡片墙 / 明细表」一键切换。
- **119 门专业课五维齐套率自动体检**：只读联动媒体库与文档库，按「教学大纲 / 教案课件 / 考核模板 / 课堂示例视频 / 学生结课作品」五维自动盘点缺件清单。
- **敏感隐私（PII）自动锁定防火墙**：内置 GB 11643-1999 身份证校验位验证、手机号及未脱敏全体学生成绩单识别，命中即自动切为 `仅管理员受控`。
- **规范命名治理、近似多版本聚类与 14 天灾备快照**：原盘只读无损同步，自动生成文件与文件夹规范名对比预审表、跨目录初稿/修改版/定稿聚类建议，每晚 02:30 自动校验双库 SQLite 完整性并滚动保留 14 天热备压缩快照。

### 3. S2 区域文化资源供给分析系统（`packages/regional-cultural-supply-system/`）
- 保持完全解耦独立运行，消费上游脱敏交换目录执行六道硬约束筛除、零匹配缺口归因、反事实情景测算与四态投放复测闭环。

---

## 三、快速本地试运行与自动化测试

### 1. 启动 S1（高校影像作品媒体库 V3.0 演示模式）
```bash
cd packages/campus-cultural-resource-system
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
INTAKE_MODE=demo PORT=18765 python3 app/siteapp.py
# 浏览器访问 http://127.0.0.1:18765
```

### 2. 启动 S1-Doc（课程文档与教案知识库 V3.7 演示模式）
```bash
cd packages/campus-course-doclib-system
pip install -r requirements.txt
DOCLIB_MODE=demo DOCLIB_PORT=18766 python3 app/docapp.py
# 浏览器访问 http://127.0.0.1:18766
```

### 3. 启动 S2（区域文化资源供给分析系统 V1.0）
```bash
cd packages/regional-cultural-supply-system
pip install -r requirements.txt
PORT=18770 python3 app/regional_app.py
# 浏览器访问 http://127.0.0.1:18770
```

### 4. 运行全套自动化回归与边界测试
```bash
cd packages/cultural-asset-core-rs && cargo test && cd ../..
python3 packages/campus-course-doclib-system/test_doclib_and_multimodal.py
python3 packages/regional-cultural-supply-system/test_regional_s2.py
```

---

## 四、文档索引

- [`docs/metadata-and-rights-standard.md`](docs/metadata-and-rights-standard.md)：六维正交元数据分类标准、四维权利状态判定规则与 S1↔S2 受控交换协议说明
- [`docs/file-and-folder-naming-standard.md`](docs/file-and-folder-naming-standard.md)：教学文档与影像作品文件及文件夹统一命名规范（通用开源版）
- [`docs/nas-docker-and-tailscale-guide.md`](docs/nas-docker-and-tailscale-guide.md)：NAS Docker 免重启部署、核显硬转码与 Tailscale 远程接入指南
- [`schemas/cultural_supply_exchange_v1.schema.json`](schemas/cultural_supply_exchange_v1.schema.json)：S1→S2 受控对外供给目录 JSON Schema

---

## 五、开源协议与脱敏声明

本项目采用 [Apache License 2.0](LICENSE) 开源许可协议。仓库内全部示例配置、课程模板、徽标矢量图、样例文件名与测试数据集均为**脱敏合成数据**，不含任何真实高校名称、官方校徽、教师/学生姓名、内网地址、凭据或受版权保护的商业影音文件。
