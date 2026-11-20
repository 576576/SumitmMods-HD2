"""诊断探针的冒烟测试：碰撞名自洽 + 只读声明过的字段 + 两帧真跑不抛错。

`net_type_scan.py` 的探针跑在游戏里，出错会被 `TAIL` 的 pcall 吞掉，日志上只表现为
「什么都没有」。更糟的是按名读类型没声明的字段：引擎的断言在原生层，pcall 接不住，
整局直接闪退（1.5.56 在舰桥闪退即此）。所以改完探针必须先在这里过一遍。

用法：`python tools/probe_smoke.py`（`build.py` 的 check() 也会调用 run()）。
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
sys.path.insert(0, str(REPO / "toolchain"))
sys.path.insert(0, str(ROOT))

from hd2tool.core import idstring64, thin_hash  # noqa: E402
from net_type_scan import SCAN  # noqa: E402

TYPES_JSON = REPO / "build" / "_scan" / "types_full.json"

# 假引擎。DECL 是「类型 → 该类型声明了哪些字段名」，由 types_full.json 生成；
# 读到没声明的字段记一条 VIOLATIONS（真实引擎此时是原生断言，测试里必须失败）。
# 探针的 scan_session / scan_known / scan_call 是 SCAN 那个 chunk 的局部量，
# 只能在同一 chunk 里赋值，所以驱动函数拼在 SCAN 后面。
PRELUDE = r"""
LOGS={}
VIOLATIONS={}
VALS={}
DECL=__DECL__
OBJ=__OBJ__
ot={engine={},time=function() return 0 end}
ot.log=function(...) LOGS[#LOGS+1]=string.format(...) end

local function declared(id,name)
    local t=OBJ[id]
    local set=t and DECL[t]
    return set~=nil and set[name]==true
end

local function value_of(name)
    if name=='rounds_remaining' then return VALS.rounds end
    if name=='magazines_remaining' then return VALS.mags end
    if name=='chamber_empty' then return false end
    return VALS[name]
end

local GS={}
GS.game_object_field=function(session,id,name)
    if not declared(id,name) then
        VIOLATIONS[#VIOLATIONS+1]=string.format('type=%s field=%s',
            tostring(OBJ[id]),tostring(name))
        return nil
    end
    return value_of(name)
end
GS.game_object_is_type=function(session,id,name) return name=='!!!9;^Tv' end
ot.engine.GameSession=GS
ot.engine.Network={object_info=function(name) return {fields={1,2,3,4}} end}

function __setv(name,value) VALS[name]=value end
"""

DRIVER = r"""
__gr=function(now) gr_poll(now) end
__gw=function(now) gw_poll(now) end
__tick=function(now) scan_tick(now) end
__init=function(go,rounds,mags,first_int)
    scan_session='S'
    scan_known={[go]='6876b30a',[901]='4cf7fdda'}
    scan_call={[go]='!!!9;^Tv'}
    OBJ[go]='6876b30a'
    OBJ[901]='4cf7fdda'
    scan_started=nil
    __setv('rounds',rounds)
    __setv('mags',mags)
    __setv('!!!`/U/6',first_int)
end
"""

FIELD_ROW = re.compile(r"\{'([0-9a-f]{8})','(.*)'\},")
TYPE_ROW = re.compile(r"\['([0-9a-f]{8})'\]=true")


def field_rows():
    """从探针源码里按行取 {字段 hash, 读它用的名字}。"""
    text = (ROOT / "net_type_scan.py").read_text(encoding="utf-8")
    body = text.split("local GR_FIELDS={", 1)[1].split("\n}", 1)[0]
    rows = []
    for line in body.splitlines():
        hit = FIELD_ROW.search(line.strip())
        if hit:
            rows.append(hit.groups())
    return rows


def block_of(name):
    text = (ROOT / "net_type_scan.py").read_text(encoding="utf-8")
    return text.split(name + "={", 1)[1].split("\n}", 1)[0]


def type_rows():
    return set(TYPE_ROW.findall(block_of("local GW_TYPES")))


def types_table():
    if not TYPES_JSON.exists():
        return None
    raw = json.loads(TYPES_JSON.read_text(encoding="utf-8"))
    out = {}
    for name, value in raw.items():
        fields = value["fields"] if isinstance(value, dict) else value
        out[name.lower()] = set(str(f).lower() for f in fields)
    return out


def check_names():
    rows = field_rows()
    if len(rows) < 12:
        raise SystemExit("探针字段表只有 %d 项，读不到多半是解析失败" % len(rows))
    bad = [(h, n) for h, n in rows if "%08x" % thin_hash(idstring64(n)) != h]
    if bad:
        raise SystemExit("碰撞名与目标字段对不上：%s" % bad)
    return rows


def check_declared(rows):
    """静态确认探针只读字段表里声明过的字段，且类型白名单没有过期。"""
    table = types_table()
    if table is None:
        return "skip"
    ammo = {"d7a5d63e", "ec64918b"}
    expected = {t for t, fields in table.items() if ammo <= fields}
    got = type_rows()
    if got != expected:
        raise SystemExit("GW_TYPES 与 types_full.json 不符：多 %s 少 %s"
                         % (sorted(got - expected)[:6], sorted(expected - got)[:6]))

    watch = set(TYPE_ROW.findall(block_of("local GR_WATCH")))
    for t in watch:
        if t not in table:
            raise SystemExit("GR_WATCH 里的类型 %s 不在字段表里" % t)
        missing = [h for h, _ in rows if h not in table[t]]
        if missing:
            raise SystemExit("GR 在类型 %s 上读了没声明的字段：%s" % (t, missing))
    for h, n in rows:
        if "%08x" % thin_hash(idstring64(n)) != h:
            raise SystemExit("字段名 %r 与 hash %s 不符" % (n, h))
    return "%d 个类型声明了弹药字段" % len(expected)


def lua_decl(rows):
    """把 types_full.json 里探针会用到的字段名，转成 lua 的 DECL 表。"""
    table = types_table()
    names = {h: n for h, n in rows}
    names.setdefault("d7a5d63e", "rounds_remaining")
    names.setdefault("ec64918b", "magazines_remaining")
    names.setdefault("4a893e74", "chamber_empty")
    parts = []
    for t in sorted(table):
        entries = ["['%s']=true" % names[h] for h in table[t] if h in names]
        parts.append("['%s']={%s}" % (t, ",".join(entries)))
    return "{" + ",".join(parts) + "}"


def check_runtime(rows):
    try:
        import lupa
    except ImportError:  # pragma: no cover - 无 lupa 时只能跳过
        return None
    rt = lupa.lua51.LuaRuntime()

    def logs():
        table = rt.globals().LOGS
        return [table[i] for i in range(1, len(table) + 1)]

    rt.execute(PRELUDE.replace("__DECL__", lua_decl(rows)).replace("__OBJ__", "{}"))
    rt.execute(SCAN + DRIVER)
    g = rt.globals()

    g.__init(464, 15, 5, 0)
    g.__gw(1000.0)
    g.__gr(1000.0)
    first = logs()
    if not any("SENTRY-GW" in line and "ammo=15/5" in line for line in first):
        raise SystemExit("gw_poll 没有打出首个读数：%s" % first)
    if not any("SENTRY-GF" in line for line in first):
        raise SystemExit("gr_poll 没有打出首个快照：%s" % first)
    if any("goid=901" in line for line in first):
        raise SystemExit("gw_poll 读了没声明弹药字段的类型：%s" % first)

    g.__setv("rounds", 14)
    g.__setv("mags", 4)
    g.__setv("!!!`/U/6", 3)
    g.__gw(1001.0)
    g.__gr(1001.0)
    second = logs()[len(first):]
    if not any("was 15/5" in line for line in second):
        raise SystemExit("gw_poll 没捕获弹量变化：%s" % second)
    if not any("SENTRY-GF" in line and " was " in line for line in second):
        raise SystemExit("gr_poll 没捕获槽位变化：%s" % second)

    # scan_tick 是探针的总入口，跑两帧确认没有算术/空值错误被 pcall 吞掉。
    g.__init(464, 15, 5, 0)
    for now in (1000.0, 1000.1, 1100.0):
        g.__tick(now)
    everything = logs()
    broken = [line for line in everything if "SENTRY-PROBE" in line]
    if broken:
        raise SystemExit("探针自己报错：%s" % broken)
    if not any("SENTRY-SCAN selfcheck" in line for line in everything):
        raise SystemExit("scan_tick 没走到 selfcheck：%s" % everything)
    violations = g.VIOLATIONS
    if violations is not None and len(violations) > 0:
        raise SystemExit("探针读了类型没声明的字段（实机会闪退）：%s"
                         % [violations[i] for i in range(1, len(violations) + 1)])
    return len(everything)


def run():
    rows = check_names()
    declared = check_declared(rows)
    lines = check_runtime(rows)
    if lines is None:
        print("probe: %d 个字段名自洽；lupa 不可用，跳过运行检查" % len(rows))
    else:
        print("probe: %d 个字段名自洽（%s），GF/GW 两帧跑通并捕获变化（%d 行）"
              % (len(rows), declared, lines))


if __name__ == "__main__":
    run()
