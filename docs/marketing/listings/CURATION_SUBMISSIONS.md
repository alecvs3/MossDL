# Curated Directory & Newsletter Submissions (Ready for Review)

**Hold before submitting:** Fix the `_up_/plugins` packaging bug (`plugins_count: 0` in `v0.1.1`) and publish `v0.1.2` before opening these PRs/issues so reviewers testing the latest release do not hit broken downloads. Submit **one at a time** (never in a 72h burst).

---

## 1. PR: `Axorax/awesome-free-apps` (`8.1k★`)
- **Target file:** `README.md` under `## Download Managers` (append at bottom, after `Arroxy`)
- **Commit / PR title:** `Add: MossDL`
- **Entry line:**
```markdown
- [MossDL](https://mossdownloader.com) - All-in-one download manager that finds the file behind file-host pages, skips countdowns and ad redirects, and downloads over a VPN, WireGuard or proxy route of your choice. 🪟 [🟢](https://github.com/alecvs3/MossDL)
```
- **PR body:** See `docs/marketing/listings/AWESOME_LISTS.md` lines 25–36.

---

## 2. Issue: `521xueweihan/HelloGitHub` (`191.7k★`)
Matches `.github/ISSUE_TEMPLATE/submit-en.yaml`.
- **Issue title:** `[Open Source] MossDL — Windows download manager for ad-heavy file hosts with Rust core and per-download routing`
- **Category:** `Rust` (or `Other` — Tauri + Rust core + Python engine)
- **Project URL:** `https://github.com/alecvs3/MossDL`
- **Project Title (<= 50 chars):** `All-in-one Windows download manager`
- **Project Description (32–256 chars):**
  `MossDL is a free, GPL-3.0 Windows download manager that explores file-host and link pages (70+ site plugins), skips countdowns and ad redirects, and downloads over multi-connection HTTP/1.1 with per-download VPN, WireGuard, or proxy routing.` (240 chars)
- **Highlights:**
  - Handles the full workflow from link exploration to file transfer: inspect folders/pages in an Explore tree, group multi-part archives, then transfer via a Rust core (`transfer-core`) with range recovery and SHA-256 verification.
  - Built-in per-download network routing (direct, system VPN, WireGuard tunnel, HTTP/SOCKS5 proxy).
  - Companion Chrome and Firefox extensions (`MossDL Capture`) via native messaging IPC.
  - Strictly scoped plugins (70+ hosts like MediaFire, Gofile, Pixeldrain, MEGA, Internet Archive), no analytics or tracking servers.

---

## 3. Issue: `ruanyf/weekly` (`108.9k★`)
- **Issue title:** `【开源自荐】MossDL：开源 Windows 下载管理器（Tauri + Rust + 70 多个网盘站点解析插件）`
- **Issue body:**
```markdown
- 项目名称：MossDL (MossDownloader)
- 开源协议：GPL-3.0
- 仓库地址：https://github.com/alecvs3/MossDL
- 官网：https://mossdownloader.com

**简介**
MossDL 是一个面向 Windows 的开源下载管理器，围绕“找链接 → 过页面 → 下载”的完整流程设计。前端基于 Tauri，下载核心采用 Rust 编写，支持多线程分段、断点续传和加密流本地解密。

**主要特点**
- **站点探索与解析**：内置 70 多个站点插件（MediaFire、Gofile、Pixeldrain、MEGA、WeTransfer、Internet Archive 等），可在 Explore 视图中预览文件夹树并跳过倒计时/广告跳转，仅下载真实文件。
- **独立按任务路由**：支持为单个下载任务指定直连、系统 VPN、内置 WireGuard 隧道或 HTTP/SOCKS5 代理。
- **分卷与浏览器联动**：自动归组多卷压缩包，提供 Chrome 与 Firefox 官方商店扩展（MossDL Capture）一键发送链接与站点 Cookie。

欢迎试用和提建议（目前 Windows 安装包处于 SignPath 开源签名审核中，发布页附有 SHA-256 校验与源码构建说明）。
```

---

## 4. Note on `sfermigier/awesome-foss-alternatives` (`454★`)
Checked `README.md` directly: `sfermigier/awesome-foss-alternatives` is titled *"Awesome Free / Open Source Alternatives (to common SaaS products) for Business Use"* and has **no** Download Manager or desktop file-utility section. Skip it rather than forcing an off-topic PR. If an alternative list PR is wanted alongside `Axorax`, [`diegoleme/awesome-open-source-alternatives`](https://github.com/diegoleme/awesome-open-source-alternatives) (`516★`) is the better match (though it advises waiting if user counts are very low).
