# 一句话部署

给智能体的提示词只有一句：

```
从 https://github.com/co10rway/simstock.git 部署 simstock，按 AGENTS.md 执行
```

就这样。不用附参数、不用列步骤、不用说要建哪些定时任务——所有细节都写在仓库根目录的
[`AGENTS.md`](../AGENTS.md) 里，agent 读到它就会自己完成「克隆 → 选 python → 部署 → 注册自启 →
建 8 个定时任务 → 验证 → 汇报」。

---

## 常用变体（按需换一句，还是只有一句）

| 场景 | 一句话 |
|---|---|
| 默认装（推荐） | `从 https://github.com/co10rway/simstock.git 部署 simstock，按 AGENTS.md 执行` |
| 换端口 / 换资金 | `从 https://github.com/co10rway/simstock.git 部署 simstock，端口 8132，初始资金 500000，按 AGENTS.md 执行` |
| 换目录 | `把 simstock 部署到 /opt/simstock，按 AGENTS.md 执行` |
| 已在本地有仓库 | `部署 ~/simstock，按 AGENTS.md 执行` |
| 只装不配自启 | `部署 simstock，不要注册开机自启（--no-service），按 AGENTS.md 执行` |
| 升级已有部署 | `升级 ~/simstock 到最新版，按 AGENTS.md 执行` |
| 卸载 | `卸载 simstock，保留 data/，按 AGENTS.md 的卸载章节执行` |

---

## 为什么一句话就够

`AGENTS.md` 里已经固定了这些默认值，agent 不需要问你：

| 项 | 默认 |
|---|---|
| 部署目录 | `~/simstock` |
| 看板端口 | `8131`（被占自动顺延） |
| 初始资金 | `1000000` |
| 时区 | `Asia/Shanghai` |
| 定时任务 | `tasks.json` 里的 8 个，一个不多一个不少 |
| 看板绑定 | 只监听 `127.0.0.1`，不许公网 |

只有一种情况 agent 会回来问你：目标目录里已有**别人的**无关文件（这时覆盖会毁数据）。

---

## 装完你自己核对（30 秒）

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8131/dashboard.html   # 200
cd ~/simstock && python3 health_check.py; echo "exit=$?"                        # exit=0
```

定时任务方面：agent 用自己的调度器建的，就在它的任务列表里看有没有 8 条；走 cron 的，跑
`crontab -l | sed -n '/simstock-managed begin/,/simstock-managed end/p'`。

刚装完是「满现金 + 0 持仓」= 正常，要等盘中门槛触发或收盘调仓才会开始买入。
