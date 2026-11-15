"""诊断探针的冒烟测试：碰撞名自洽 + 两帧真跑不抛错 + GF/GW 都能打出变化行。

`net_type_scan.py` 的探针跑在游戏里，出错会被 `TAIL` 的 pcall 吞掉，日志上只表现为
「什么都没有」，和「没观测到」长得一样。所以改完探针必须先在这里过一遍。

用法：`python tools/probe_smoke.py`（`build.py` 的 check() 也会调用 run()）。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
sys.path.insert(0, str(REPO / "toolchain"))
sys.path.insert(0, str(ROOT))

from hd2tool.core import idstring64, thin_hash  # noqa: E402
from net_type_scan import SCAN  # noqa: E402

# 假引擎：game_object_field 按字段名返回 VALS 里的值，只有车载武器那条类型算命中。
# 探针的 scan_session / scan_known / scan_call 是 SCAN 那个 chunk 的局部量，
# 只能在同一 chunk 里赋值，所以驱动函数拼在 SCAN 后面。
PRELUDE = r"""
LOGS={}
VALS={}
ot={engine={},time=function() return 0 end}
ot.log=function(...) LOGS[#LOGS+1]=string.format(...) end

local function value_of(name)
    if name=='rounds_remaining' then return VALS.rounds end
    if name=='magazines_remaining' then return VALS.mags end
    if name=='chamber_empty' then return false end
    return VALS[name]
end

local GS={}
GS.game_object_field=function(session,id,name) return value_of(name) end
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
    scan_known={[go]='6876b30a'}
    scan_call={[go]='!!!9;^Tv'}
    scan_started=nil
    __setv('rounds',rounds)
    __setv('mags',mags)
    __setv('!!!`/U/6',first_int)
end
"""

FIELD_ROW = re.compile(r"\{'([0-9a-f]{8})','(.*)'\},")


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


def check_names():
    rows = field_rows()
    if len(rows) < 12:
        raise SystemExit("探针字段表只有 %d 项，读不到多半是解析失败" % len(rows))
    bad = [(h, n) for h, n in rows if "%08x" % thin_hash(idstring64(n)) != h]
    if bad:
        raise SystemExit("碰撞名与目标字段对不上：%s" % bad)
    return len(rows)


def check_runtime():
    try:
        import lupa
    except ImportError:  # pragma: no cover - 无 lupa 时只能跳过
        return None
    rt = lupa.lua51.LuaRuntime()

    def logs():
        table = rt.globals().LOGS
        return [table[i] for i in range(1, len(table) + 1)]

    rt.execute(PRELUDE)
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
    return len(everything)


def run():
    rows = check_names()
    lines = check_runtime()
    if lines is None:
        print("probe: %d 个字段名自洽；lupa 不可用，跳过运行检查" % rows)
    else:
        print("probe: %d 个字段名自洽，GF/GW 两帧跑通并捕获变化（%d 行）" % (rows, lines))


if __name__ == "__main__":
    run()
