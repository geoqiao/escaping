# AGENTS.md

本文件是 `escaping` 仓库的 coding-agent 指南。以当前代码、测试和 domain docs 为准。
架构与完整文档导航见[维护者入口](docs/dual-repo-architecture.md)，当前边界见
[ADR-0013](docs/adr/0013-escaping-exports-markdown-the-site-renders.md)。

## 产品与边界

自 2026-11-21 起，`escaping` 处于最小维护状态。维护范围围绕现有导出契约、严重缺陷和必要兼容修复。

`escaping` 只做一件事：把一个仓库里已发布的 GitHub Issue 或 Discussion 写成 Markdown 文件和一份
manifest（`escaping-site export`）。

- `escaping` 负责：读取选定来源、决定哪些发布、应用内容规则、解析每个值、写文件、
  安全地替换导出目录。
- 站点负责：渲染 Markdown 及其安全、网址、分页、feed、sitemap、搜索、评论、外观和部署。
  主题就是读导出文件的站点代码，本仓库里没有任何主题。
- 默认主题在 [escaping-template](https://github.com/geoqiao/escaping-template) 仓库，
  默认使用 [Content Export v1](docs/contracts/content-export-v1.md)。
- 站点仓库 pin PyPI 上的 `escaping-site@X.Y.Z`（打 tag 时由
  `.github/workflows/release.yml` 发布）；workflow 使用短期 `GITHUB_TOKEN`，不得硬编码 PAT。

每次导出只选一种内容来源。`github.source` 默认为 `issues`（v1），`discussions` 使用 v2。
`published` 标签控制发布，内容类型只有 Blog、Idea、About。
不要把渲染、网址、主题或任何站点设置加回本仓库；改变这些边界需单独确认。

## 按任务读取

探索代码前先读 [CONTEXT.md](CONTEXT.md) 和相关 [ADR](docs/adr/)，其余按需读取。

| 任务 | 文档 |
| --- | --- |
| 内容与发布规则 | [Issue Content v1](docs/contracts/issue-content-v1.md) |
| 导出的文件、manifest、命令与 Config | [Content Export v1](docs/contracts/content-export-v1.md)、[Content Export v2](docs/contracts/content-export-v2.md)、[ADR-0014](docs/adr/0014-select-one-github-content-source.md) |
| 为什么只有导出 | [ADR-0013](docs/adr/0013-escaping-exports-markdown-the-site-renders.md)、[ADR-0011](docs/adr/0011-content-export-for-sites-built-elsewhere.md) |
| 可选草稿创作辅助 | [Local Draft v1](docs/contracts/local-draft-v1.md)，不用于同步或发布 |
| 开发与验证 | [测试策略](docs/agents/testing.md) |
| workflow、版本与发布 | [Deployment](docs/deployment.md) |
| Issues 与 specs | [GitHub tracker](docs/agents/issue-tracker.md)、[triage 标签约定](docs/agents/triage-labels.md)；使用前检查标签是否存在 |
| Domain 文档维护 | [single-context 约定](docs/agents/domain.md) |

## 关键实现约束

1. **Config 只有三段**：`github`、`about`、`security`。这三段里未知字段报错；文件里的
   其他段属于站点，不读也不检查。不得为某个站点或主题加字段。
2. **内核不知道站点。** `issue_content.py` 决定哪些内容发布、每个值是什么；它不知道
   网址、页面和外观。
3. **导出是确定的。** 同样的输入和 Config 得到逐字节相同的文件，不写入导出时间；
   提交导出目录的 workflow 依赖这一点。
4. **导出前先检查本地输入。** Config 和导出目录安全在采集内容之前完成；这些错误让
   导出直接失败，不产生半成品。
5. **错误按范围处理。** 单篇 Blog/Idea 的内容错误只跳过该篇，报告对应来源的
   编号，照常导出其余内容，CLI 以状态码 2 结束。Config 和 About 选择的错误属于整体
   错误，不写任何文件，上一次导出原样保留。
6. Config 中的相对路径和 `--output` 以 Config 文件所在目录为根，不依赖 CWD。
7. 正文在导出时仍会渲染并净化一次，只为拒绝无法渲染的正文和推导默认摘要；导出的
   正文是作者的 Markdown 原文，不是净化后的 HTML。
8. 不得弱化 output containment、导出目录归属检查或 staged output publication；
   目录里有不是本工具写的文件时拒绝覆盖。
9. 错误信息说明位置和原因，不回显字段值（可能含敏感信息）。GitHub Token 环境变量名
   由 `security.token_env` 决定；异常文本不得原样输出。

## 开发与验证

行为有实质变化时，先用失败测试刻画用户可见行为或安全边界，完成实现后做完整验证并审阅差异。测试范围、命令与 CI 对应关系见[测试策略](docs/agents/testing.md)。

## Scratch 材料

- 当期任务材料放 `.scratch/<feature-slug>/`；可重建环境和缓存优先使用系统临时目录。
- 结项保留输入版本、必要反例、结果与未验证范围；旧报告属于其记录的阶段，不代表当前状态。
- `.scratch/` 被 Git 忽略，不等于可随意删除。独有原稿、附件、备份及嵌套仓库须先核对可恢复性；清理按精确路径确认，不整目录删除或自动过期。

## 发布保护

- 未经单独确认不得 push、打 tag、发布到 PyPI，也不得改动任何站点仓库或模板仓库的
  默认分支、Pages 设置或域名。
- `escaping` 与站点不能原子变更；先发布包，再验证一个真实站点，最后同步模板仓库
  （[Deployment](docs/deployment.md#releasing)）。
