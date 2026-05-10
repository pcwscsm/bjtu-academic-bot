# BJTU 教务助手

参考"交大自由行"安卓客户端的实现,把它重写成一个可以挂在服务器上跑的 Python 推送机器人。

## 功能

| 数据 | 推送策略 |
|---|---|
| 作业 / 课程设计 / 实验报告 | 新发布推一次;距 ddl ≤ 3 天每天推一次;≤ 1 天升级为🔥红色紧急;已提交/已过期不再追 |
| 考试 | 发布日推一次,考前一天再推一次 |
| 成绩 | 发布即推一次;不及格🚨红卡,≥90 分🌟绿卡 |

所有推送共用一套 `config.json`,飞书 webhook 可分群路由(每条数据指定一个 target,例如把"成绩"单独推到一个群)。

## 架构

```
sources/        Source.fetch(state_slice) -> (items, state_updates)
                    ↓
notifiers/      Notifier.decide(items, state_slice, today) -> (PushPlans, updates)
                    ↓
core/feishu.py  FeishuPusher.push(plan)  按 plan.target 路由 webhook
                    ↑
core/state.py   sources -> {seen_ids, first_seen, notified_at, initial_done}
core/auth.py    BjtuSession 维护 mis/aa/cas/课程平台 整套 cookie
core/request_queue.py 双优先级 + 同名去重(移植自 Kotlin NetworkRequestQueue)
```

`Source` 和 `Notifier` 解耦的好处:抓取的"什么是新数据"和决策的"今天该不该推"是两个完全不同的问题。比如作业要看 ddl 计算"还剩几天",成绩只关心"以前推过没",这些策略写在 Notifier 里,Source 不用变;反过来如果以后增加个"通知公告"数据源,只需新写一个 `NoticeSource`,复用某个 Notifier。

## 状态文件

`state.json`:

```json
{
  "version": 3,
  "sources": {
    "homework": {
      "seen_ids": ["hw-0-12345", "..."],
      "first_seen": {"hw-0-12345": "2026-05-09"},
      "notified_at": {"hw-0-12345": ["2026-05-09", "2026-05-12"]},
      "initial_done": true
    },
    "exam":  {...},
    "grade": {...}
  }
}
```

`initial_done=false` 时是首次基线模式:第一次跑会把已有的全部作业/考试/成绩塞进 `seen_ids`,但不发推送 — 否则部署当天会被几十条历史数据淹没。

## 用法

```bash
pip install requests beautifulsoup4 ddddocr dashscope
cp config.example.json config.json
# 填好 stu_id / password / 飞书 webhooks
python -m academic_bot.main --dry-run    # 先跑一次预演,看决策对不对
python -m academic_bot.main              # 实际推送
```

部署:cron 每天 8:00 和 20:00 各跑一次足够。

```cron
0 8,20 * * * cd /path/to/academic_bot && python -m academic_bot.main >> bot.log 2>&1
```

## 扩展

加新数据源(以"通知公告"为例):

1. 在 `sources/notice_source.py` 写一个继承 `Source` 的类,实现 `fetch`
2. 在 `notifiers/notice_notifier.py` 写策略
3. 在 `main.py` 的 `pairs` 列表里加一行
4. 在 `config.json` 加配置块

加飞书新群:`config.feishu.webhooks` 加一个 key,某个 notifier 的 `target` 指向它即可。

## 与 Email Bot 的关系

`Source` 抽象、`fetch -> (items, state_updates)` 契约、`seen_ids` FIFO、首次基线模式都是直接从 Email Bot v1.3 搬过来的。如果以后想合并两个 bot,只需把这里的 `Source` 们注册进 Email Bot 的 `build_sources` 工厂即可,运行框架是兼容的。

## 已知坑

- **验证码**:BJTU 的 CAS 验证码是算式题(如 `3+5=?`),用 `ddddocr` 识别再 eval。两个细节:
  - **减号回退**:ddddocr 偶尔会把 `3-1=?` 识别成 `31`(减号被吞)。代码里做了经验回退——**纯两位数字一律按 `前 - 后` 处理**,实测有效。三位及以上数字不敢拆,直接重试。
  - **重试**:登录默认重试 5 次,每次刷新一张新验证码。账号密码错则立刻退出,避免被风控。
- **智慧课程平台 (123.121.147.7:88)** 是 HTTP 不是 HTTPS,某些云环境会拒绝出站 80 端口。
- **作业接口的 sub_status 字段**:实测有 `未提交`/`已提交`/`已批阅` 等字符串,如果发现误判(没提交的被识别成已提交),检查 `notifiers/homework_notifier.py::_is_submitted`。
