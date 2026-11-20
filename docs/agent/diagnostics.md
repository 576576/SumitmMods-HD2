# 诊断探针与日志判读

改运行时行为之前先读这一页。上下文被压缩后**先读 `docs/agent/` 与本仓库
`.workbuddy/memory/MEMORY.md`**，不要凭印象猜工具在哪、字段叫什么。

## 日志在哪

- 游戏内日志：`%LOCALAPPDATA%\SentryAmmoDisplay.log`，**追加写**，每次加载打一行
  `SENTRY-AMMO version=<版本>`。判版本只看这一行。
- 冻结一份再分析：`cp "$LOCALAPPDATA/SentryAmmoDisplay.log" build/_log/sentry-<版本>-<HHMM>.log`。
  游戏会边跑边写，不冻结会拿到半截。
- Arsenal 装包后**必须完全退出游戏进程**才会重载 lua。没退干净时新日志里仍是旧版本号，
  那一轮实测全部作废。

## 判据行

| 行 | 判什么 |
|---|---|
| `SENTRY-AMMO version=` | 跑的是哪个版本 |
| `SENTRY-AMMO sample targets=N ok=M` | 采样层：目标数、认出几个 |
| `SENTRY-IDENTITY vehicle unit=… type=… pick=…` | unit 与网络对象的配对结果 |
| `SENTRY-IDENTITY unresolved …:no_match` | 模型没配上任何网络类型 |
| `SENTRY-AMMO live samples: object=… rounds=…` | 实际显示用的弹量 |
| `SENTRY-DROP` | 模型集里被丢弃/保留的条目（`u/i` 看 unit 与 identity） |
| `SENTRY-DRAW shown / drop_screen` | 条画出来了，还是在屏幕外被丢弃 |
| `SENTRY-SCAN selfcheck real= made=` | 探针自检：用真名和自造名各读一次 schema 字段数，应相等 |
| `SENTRY-TYPE goid=… type=…` | 类型扫描结果 |
| `SENTRY-GF goid=… type=… <槽>=…` | 车载武器同族三类的标量槽快照，**变化才打**，带 ` was …` |
| `SENTRY-GW goid=… type=… ammo=r/m` | 全场每个对象的 `rounds_remaining/magazines_remaining`，变化才打 |
| `SENTRY-PROBE <tag> failed: …` | 探针自己抛错（不会中断类型扫描） |

`SENTRY-AMMO version` 有了、但 `SENTRY-SCAN selfcheck` 没有 → 探针入口没跑起来，
不是「没观测到」。1.5.55 就是这么挂了整整一轮。

日志里**完全找不到某一版的 `version=` 行**，且文件 mtime 停在上一次干净退出的时间 →
那一版是硬崩（CTD），引擎的日志缓冲没落盘。不要判成「没装上」；对照已安装目录的
`manifest.json` 版本与 `core/*.lua` 的时间戳确认装的是哪一版。

## 工具

| 位置 | 用途 |
|---|---|
| `mods/Sentry-Ammo-Display/tools/net_type_scan.py` | 运行时探针源码（`SCAN`），由 `patch_core.py` 拼到核心 lua 尾部 |
| `mods/Sentry-Ammo-Display/tools/probe_smoke.py` | 探针冒烟：字段名自洽 + 假引擎跑两帧 + 断言 GF/GW 能打出变化行 |
| `build/_scan/gen/field_true_names.json` | 14.8 万条 `hashes.txt` 反查出的 8 位字段 hash → 真名 |
| `build/_scan/gen/find_many.exe` | 给一组 32 位 hash 各搜一个 8 字符碰撞名（93 字符表，多线程） |
| `build/_scan/types_full.json` | 每个网络类型的字段 hash 序列 |
| `toolchain/hd2tool/core.py` → `idstring64` | **唯一**可用的哈希实现，校验碰撞名一律用它 |

碰撞名能当字段名用，是因为引擎按 murmur64 的**高 32 位**查名字。校验方式：

```python
from hd2tool.core import idstring64, thin_hash
assert "%08x" % thin_hash(idstring64(name)) == field_hash
```

不要自己另写一份 murmur（漏掉 `k` 的预混会全算错，且错得"看起来有值"）。

## 硬规矩

- **探针改动必须先过 `python tools/probe_smoke.py`**，`build.py` 的 `check()` 已内置，
  失败即不出包。
- 探针跑在 `TAIL` 的 `pcall` 里，**错误会被吞成"日志里什么都没有"**。新增探针必须走
  `probe_guard`，让它自己打一行 `SENTRY-PROBE`。
- Lua 多值赋值按位置对：`local a,b={},nil` 会把空表给 `a`，随后 `now-a` 直接抛
  arithmetic on a table。时间戳变量单独赋值。
- 只读 schema 声明过的字段；**拿 `field.id` 当字段名会触发引擎断言，`pcall` 接不住，必崩**。
  详见 [network-identity.md](network-identity.md)。
- **"这个类型声明过该字段" 是按类型逐一成立的，不是按对象**。同一个字段名在 A 类型上能读，
  在 B 类型上就是原生断言。所以凡是"遍历场上所有对象读同一个字段"的探针，必须先按类型过滤：
  `types_full.json` 里该类型确实声明了这个 hash 才读。1.5.56 就是少了这一步 ——
  `gw_poll` 对 `scan_known` 的每个对象读 `rounds_remaining`，468 个类型里只有 121 个声明了它，
  扫描启动 15 s 后（舰桥就在扫）第一发就 CTD，连日志都没来得及落盘。
  白名单从 `types_full.json` 生成（`{'d7a5d63e','ec64918b'} <= fields`），`probe_smoke.py`
  会断言它没漏没多。
- 读字段前先 `game_object_is_type` 确认对象还活着。
- 探针只碰标量槽（`type` 1 整数 / 0 布尔）。`type` 2/4/9/10 的槽没验证过，不要顺手读。
