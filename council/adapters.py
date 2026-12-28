# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Per-CLI adapters: how to launch each CLI and how to read its control signals.

Each adapter answers three questions from the pane's captured text (T3/T4/T11):
  - ready_re:   is the CLI idle at its input box, ready to receive a turn?
  - waiting_re: is the CLI blocked on a human interaction (permission / trust / login)?
  - limit_re:   has the CLI hit a usage/rate limit? (BAN-SAFETY: -> hard stop, no retry)

The 'echo' adapter is a fully local, zero-vendor test harness: running a council made
entirely of 'echo' roles sends NOTHING to any AI provider, so the whole pipeline can be
tried with zero ban risk.

NOTE (honesty): the real-CLI fingerprints below are best-effort starting points. TUIs
change between releases; ready_re/waiting_re/limit_re should be tuned against your
installed versions. Wrong ready_re only costs a readiness timeout (safe); wrong limit_re
is the one to get right, but NOT by being broad: a limit match hard-stops the run, so a
false positive kills healthy work (it did — see is_rate_limited). Match only real banner
phrasings; a missed limit costs one failed turn, which the harness handles anyway.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import guidance, switching


_SGR = re.compile(r"\x1b\[([0-9;]*)m")


def kimi_visible_input(screen: str, cursor: tuple[int, int] | None = None) -> str:
    """Discard a muted suggestion only at the exact prompt cursor of an empty editor.

    A typed prefix, a bright suffix, a second row of text or an unknown style
    is still a draft. With no trusted cursor, only remove formatting.
    """
    plain = _SGR.sub("", screen)
    if not cursor or plain == screen or kimi_composer(plain)[0] != "draft":
        return plain
    x, y = cursor
    lines = screen.splitlines(keepends=True)
    if not 0 < y < len(lines) - 1:
        return plain
    rows = plain.splitlines(keepends=True)
    prefix = re.match(r"^ *│ *> ", rows[y])
    if (not prefix or x != prefix.end() or not re.match(r"^ *╭─", rows[y-1])
            or not re.match(r"^ *╰─", rows[y+1])):
        return plain
    # Only a single fully muted span is sufficient evidence. Typical tmux
    # palettes encode muted text as dim, bright black, or a neutral gray.
    text = rows[y][x:].rstrip("\r\n ").removesuffix("│").rstrip()
    if not text:
        return plain
    line = lines[y]
    for span in _SGR.finditer(line):
        if len(_SGR.sub("", line[:span.start()])) != x:
            continue
        style = span[1]
        rgb = re.fullmatch(r"38;2;(\d{1,3});(\d{1,3});(\d{1,3})", style)
        muted = (style in ("2", "90") or re.fullmatch(r"38;5;24[0-9]", style)
                 or (rgb and all(60 <= int(v) <= 180 for v in rgb.groups())
                     and max(map(int, rgb.groups())) - min(map(int, rgb.groups())) <= 18))
        if muted and line[span.end():].startswith(text):
            rows[y] = rows[y][:x] + rows[y][x + len(text):]
            return "".join(rows)
    return plain


def kimi_composer(screen: str) -> tuple[str, list[str]]:
    """Read just the bottom input box. The idle footer can coexist with a menu or draft."""
    lines = screen.rstrip().splitlines()
    top = next((i for i in range(len(lines) - 1, -1, -1)
                if re.match(r"^\s*╭─+", lines[i])), None)
    if switching.kimi_model_menu("\n".join(lines[top:])):
        return "menu", []
    if get("kimi").busy_re.search(screen):
        return "busy", []
    if top is None or top + 2 >= len(lines):
        return "unknown", []
    rows = []
    for i, line in enumerate(lines[top + 1:], top + 1):
        if re.match(r"^\s*╰─+", line):
            footer = lines[i + 1:]
            if (not rows or len(footer) > 4 or any(ln.strip() and not re.search(
                    rf"{switching.KIMI_MODE}|K\d+.*thinking|context:\s*\d+%", ln, re.I) for ln in footer)):
                return "unknown", []
            return ("draft" if any(rows) else "empty"), rows
        row = line.strip()
        if not row.startswith("│"):
            return "unknown", []
        row = row[1:].removesuffix("│").strip()
        if not rows:
            if not row.startswith(">"):
                return "unknown", []
            row = row[1:].strip()
        rows.append(row)
    return "unknown", []


def _input_rows_match(rows: list[str], text: str) -> bool:
    """Allow line wraps at spaces or in the middle of a word."""
    if not rows or not all(rows):
        return False
    rest = text.strip()
    for row in rows:
        if not rest.startswith(row):
            return False
        rest = rest[len(row):].lstrip(" ")
    return not rest


def visible_input_changed(cli: str, screen: str, text: str) -> bool:
    """Veto an edited paste when a built-in TUI exposes its bottom prompt.

    This is only a veto on the first Enter. It never authorizes a retry or
    treats an unrecognized/custom prompt as evidence of a successful paste.
    """
    if cli not in ("claude", "codex", "agy", "muse", "gemini"):
        return False
    ad = get(cli)
    lines = [ln.strip() for ln in screen.splitlines() if ln.strip()][-12:]
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i]
        if not re.match(r"^[❯›»>](?:\s|$)", line):
            continue
        rows = [line[1:].strip()]
        for tail in lines[i + 1:]:
            if re.fullmatch(r"[─━]+", tail) or (ad.idle_re and ad.idle_re.search(tail)):
                break
            rows.append(tail)
        return not _input_rows_match(rows, text)
    return False


def composer_matches(cli: str, screen: str, text: str) -> bool:
    """Only retry when the original input can still be verified."""
    if cli == "kimi":
        state, rows = kimi_composer(screen)
        return state == "draft" and _input_rows_match(rows, text)
    # Other TUIs: only retry an unambiguous prompt line followed by its idle footer.
    ad = get(cli)
    for line in reversed([ln.strip() for ln in screen.splitlines() if ln.strip()][-8:]):
        if re.match(r"^[❯›»>]\s*", line):
            return line[1:].strip() == text.strip()
        if not (re.fullmatch(r"[─━]+", line) or (ad.idle_re and ad.idle_re.search(line))):
            return False
    return False


@dataclass
class Adapter:
    key: str
    # Command *typed into the shell* to launch the CLI (P0: as if the user typed it).
    launch: str
    ready_re: re.Pattern
    limit_re: re.Pattern
    waiting_re: re.Pattern
    # Matches only while the CLI is actively generating/working; it VETOES ready_re.
    # Fixes the "esc to interrupt" class of false-ready bug.
    busy_re: re.Pattern = re.compile(r"__never_matches__")
    # Extra env applied to the tmux session before launch (rarely needed).
    env: dict = field(default_factory=dict)
    # 选模型的开关(2026-09-01 逐个 --help 实测);空=该 CLI 不支持/需写在 command 里
    model_flag: str = ""
    # Kimi has no startup effort flag. Its session-only gauge is handled in switching.py.
    effort_tpl: str = ""
    # autonomy: "workspace"=工作区内自动放行(区外仍会问→WAITING_HUMAN) / "full"=全放行
    auto_workspace: tuple = ()
    auto_full: tuple = ()
    # 精简 MCP:启动时不加载任何 MCP 服务器,消除"N 个 MCP 需认证"的启动噪音。
    # claude=--strict-mcp-config(不带 --mcp-config 即零 MCP,2026-09-10 实测横幅消失)。
    # 其它 CLI 暂空=不改其启动;council 设 strip_mcp=false 时对所有 CLI 都不加。
    no_mcp: tuple = ()
    # 超时后中止本 turn 的安全按键(T21):Esc 在四家都是"取消当前生成",不会杀进程
    interrupt_keys: tuple = ("Escape",)
    # 启动时可自动跳过的提示:(标签, 正则, 按键序列)。例:codex 的"有新版本"三选一菜单。
    dismiss: tuple = ()
    # codex 是行内渲染:答过的提示文字还留在滚动区,整屏搜索会再匹配一次、多发一次按键
    # (2026-09-16 实测:多余的 Enter 把 codex 带进了「Review hooks」页)。置 True 时只认
    # "匹配结尾在屏幕最后两行非空内容内"的提示,答完后面跟着横幅/输入框就不再命中。
    dismiss_at_bottom: bool = False
    # 屏幕上**恒动的装饰**(与状态无关的动画),判"画面静止"前先抹掉。codex 0.154.0 的空闲页
    # 有一层盲文点阵微光动画,每帧都在变,导致 `screen == last` 永远不成立——ensure_ready 的
    # 静止判定会一直等到 ready_timeout 后失败。
    noise_re: re.Pattern | None = None
    # 上下文满了、CLI 停下来等人压缩时:(标签, 正则, 要敲的命令)。引擎只在**空闲且不忙**时敲,
    # 压缩完成并确认就绪后再发本轮指针,作为 CLI 自动压缩的兜底。
    context_full: tuple = ()
    # "启动完成"的严格指纹(比 ready_re 严),启动巡检据此提前收工。留空则退回 ready_re。
    # kimi 的 ready_re 连启动回显里的 "kimi" 都匹配,冷启动 12 秒后才弹 trust 框,靠 ready_re
    # 会在弹框前就误判"已就绪"而停止巡检(2026-09-16 实测)。
    idle_re: re.Pattern | None = None
    # 从窗格里读"实际在跑的模型 · effort"给网页显示(便于看清留空时 CLI 的默认到底解析成什么、
    # 以及背后模型是否被悄悄更新)。每个正则 group(1)=模型显示名,group(2)=effort(可选)。
    # 纯展示用,读错只是提示不准,不参与任何控制流(2026-09-16)。
    identity_res: tuple = ()
    # 用最下面 8 个非空行识别空闲输入框。留空则只看 ready_re 和已记录的画面。
    prompt_re: re.Pattern | None = None

    def needs_compact(self, screen: str):
        for label, rx, cmd in self.context_full:
            if rx.search(screen):
                return label, cmd
        return None

    def quiesce_key(self, screen: str) -> str:
        """判断"画面是否静止"时用的归一化形式:抹掉恒动装饰、压平空白。"""
        if self.noise_re is not None:
            # 换成空格而不是删掉:装饰字符有时正好落在 "» Ask Codex" 的 » 与 Ask 之间,
            # 删掉会让两帧一个有空格一个没有,压平空白后仍然不等(2026-09-17 实测)。
            screen = self.noise_re.sub(" ", screen)
        return "\n".join(" ".join(ln.split()) for ln in screen.splitlines())

    def dismissable(self, screen: str):
        text = screen.rstrip()
        for label, rx, keys in self.dismiss:
            m = None
            for m in rx.finditer(text):     # 取最靠下的一次匹配(滚动区可能留着答过的同款提示)
                pass
            if m is None:
                continue
            if self.dismiss_at_bottom:
                after = [ln for ln in text[m.end():].splitlines() if ln.strip()]
                if len(after) > 1:
                    continue
            return label, keys
        return None

    def identity(self, screen: str) -> str:
        """窗格里"实际在跑的模型 · effort"(自底向上扫可见行,最靠下的匹配=最新状态)。
        正则两种写法:位置组 group(1)=模型、group(2)=effort(可选);或命名组 (?P<model>…) / (?P<effort>…),
        可以只给其中一个——会话内换过模型/effort 后,最新的模型在「Set model to …」提示行里、最新的 effort 在
        页脚徽记里,两者不在同一行(2026-10-09)。模型与 effort 各取最靠下的那个。"""
        model = eff = ""
        for line in reversed(screen.splitlines()):
            t = line.strip("│┃|╭╮╰╯─━┌┐└┘▐▛▜▝▀█ 	")
            for rx in self.identity_res:
                m = rx.search(t)
                if not m:
                    continue
                gd = m.groupdict()
                # Thinking off omits the badge. Never borrow an older effort from history.
                if rx is switching.KIMI_STATUS:
                    return f"{m['model']} · {m['effort'] or ''}".strip(" ·")
                if gd:
                    model = model or (gd.get("model") or "").strip()
                    eff = eff or (gd.get("effort") or "").strip()
                else:
                    model = model or (m.group(1) or "").strip()
                    eff = eff or ((m.group(2) if m.lastindex and m.lastindex >= 2 else "") or "")
                break
            if model and eff:
                break
        return f"{model} · {eff}".strip(" ·") if model else ""

    def is_ready(self, screen: str) -> bool:
        if self.busy_re.search(screen):
            return False
        if self.ready_re.search(screen):
            return True
        # 底部有空的输入框 = 空着(人就是这么看的),页脚写什么都不管。看最下面 8 个非空行:capture-pane 可能带着
        # 窗格底部的空行,按原始行数截会把输入框截掉(自查 2026-10-07)
        if self.prompt_re is not None and self.prompt_re.search(
                "\n".join([ln for ln in screen.splitlines() if ln.strip()][-8:])):
            return True
        # 你在暂停面板里教过的"空闲"画面也算(council/guidance.py,2026-10-07);忙碌指纹照样否决
        return guidance.says_ready(self.key, screen)

    def is_waiting_human(self, screen: str) -> bool:
        """真在等人 = 对话框**占着屏幕最下方** 且 **顶掉了 CLI 的空闲输入框**,两条都要成立。

        capture 默认包含 200 行历史。报告可能引用确认对话框的原文，
        例如 "Do you trust..." 或 "Press enter to continue"。底部仍有空闲输入框
        时，这类引用不能触发等待。合成的正反例见 tests/fixtures/。
        """
        # 良性 /login 文案先剔掉:遥控断连提示、登录将过期横幅、用户自己敲的 /login 回显与
        # 「Login successful」结果行——CLI 照常可用(2026-09-09/10 两次中招,见 _LOGIN_BENIGN)。
        lines = [l for l in screen.splitlines()
                 if "Remote Control" not in l and not _LOGIN_BENIGN.search(l)]
        # ① 空闲指纹还在 = CLI 正停在自己的输入框上,不可能同时被对话框挡着。
        #    实测 claude trust 框整屏无 "shift+tab to cycle",页脚是 "Enter to confirm · Esc to cancel"。
        if self.idle_re and self.idle_re.search("\n".join(lines)):
            return False
        # ② 命中必须落在屏幕最下方(滚动区里引用过的旧文本不算)。
        ne = [i for i, l in enumerate(lines) if l.strip()]
        if not ne:
            return False
        tail = "\n".join(lines[ne[max(0, len(ne) - 1 - WAIT_BOTTOM_LINES):][0]:])
        return bool(self.waiting_re.search(tail))

    def error_hint(self, screen: str) -> str:
        """turn 失败时,从屏幕上找出传输层/服务端错误原文(用于诊断,不改变控制流)。"""
        for line in reversed(screen.splitlines()[-40:]):
            t = line.strip("│┃|╭╮╰╯─━ \t")
            if _ERROR.search(t):
                return t[:160]
        return ""

    def is_rate_limited(self, screen: str) -> bool:
        """逐行判定,且良性提示一票否决。

        2026-09-01 实战教训:codex 启动横幅里的
          "You have 1 usage limit reset available. Run /usage to use one."
        是"你有一次额度重置可用"(好事),却被整屏 search 的 `usage limit` 命中,
        导致一次运行 在第 1 步被误判撞限硬停。撞限=硬停,假阳性代价极高,
        所以必须按行看,并把这类"额度可用/已重置"的说法排除掉。

        ⚠ 这里只是第一道闸。真正的防线在 engine._limit_confirmed():正则再怎么收紧,
        也挡不住 CLI 正在写的**正文**碰巧长得像限流文案(2026-09-02 是一段 diff 的行号
        "429 +...")。那边用"隔几秒再看一眼、横幅仍在且屏幕没变"来确认。别把防线搬回
        这里、也别因为"这边没拦住"就再去放宽/加宽正则。
        """
        for line in screen.splitlines():
            # 剥掉 TUI 框线与填充再判:200 宽窗格里的框线横幅可长达 199 字符,
            # 早先用"行长 >160 视为正文"的护栏会把它整条跳过(2026-09-01 自查发现)。
            t = line.strip("│┃|╭╮╰╯─━┌┐└┘ \t")
            if self.limit_re.search(t) and not _LIMIT_BENIGN.search(t):
                return True
        return False


_I = re.IGNORECASE

# Shared limit vocabulary (BAN-SAFETY).
_LIMIT = re.compile(
    # 2026-09-01 收紧:只认真实撞限横幅的完整句式。此前用 `usage limit`/`resets? at`/
    # `overloaded` 这类碎片整屏匹配,结果模型自己"谈论限流"的正文也被命中(例如
    # codex 的"你有一次额度重置可用"横幅)。撞限=硬停,宁可漏判一轮(turn 会
    # 因拿不到报告自然失败)也不能误杀健康的 run。
    r"(usage limit reached|you(?:'ve| have) (?:hit|reached|exceeded) (?:your |the )?"
    r"(?:\d+[- ]hour |weekly |daily |monthly |session )?(?:usage )?limit|"
    r"rate limit(?:ed| exceeded|:)|too many requests|"
    # ⚠ 不要放裸 \b429\b:2026-09-02 一段 diff 的行号 "429 +part of materials science..."
    # 直接杀掉了整个 run。真横幅必写 "429 Too Many Requests",已由上面的 too many requests 覆盖。
    r"quota (?:exceeded|reached)|(?:http|status|code|error)\W{0,6}429\b|"
    r"you(?:'re| are) out of (?:usage|credits|tokens)|"
    r"limit will reset|approaching your usage limit)",
    _I,
)

# 额度**耗尽**(不是"等窗口重置就好"):等多久都没用,只能换模型/换 CLI 或充值。
# 2026-09-17 实测 claude:「You're out of usage credits. Run /usage-credits to keep using Fable 5.1
# or /model to switch models.」——引擎照"等一小时"重试了 8 次全撞墙,白等 8 小时(用户的教程 run)。
_LIMIT_HARD = re.compile(
    # ⚠ 不要放 "upgrade to keep using":时间窗口型的「session limit · resets 1am · /upgrade to keep
    # using Claude」也有这句,放进来会把"等一会儿就好"误判成"额度耗尽"(2026-09-18 自测抓到)。
    r"(out of (?:usage )?credits|/usage-credits|no credits (?:left|remaining)|"
    r"purchase (?:more )?credits|insufficient (?:credits|quota|balance))", _I)


def is_limit_permanent(screen: str) -> bool:
    """True = 额度耗尽型撞限(等窗口没有意义)。只看最后 40 行:说的是"当下状态"。"""
    return bool(_LIMIT_HARD.search("\n".join(screen.splitlines()[-40:])))


# 良性短语:出现在同一行时否决撞限判定(它们说的是"额度可用/已重置/无限制",不是"撞墙")
_LIMIT_BENIGN = re.compile(
    # 只否决明确表示"额度可用/无限制"的说法。**不能**放裸 "remaining":
    # "Usage limit reached. 0 requests remaining." 那样的真撞限会被一起否决(2026-09-01 自查发现)。
    r"(limit reset[s]? available|reset[s]? available|/usage to use one|"
    r"usage limit reset|no (usage )?limits?|unlimited|"
    r"\b[1-9]\d*\s+\w*\s*(requests?|tokens?|messages?|credits?)?\s*remaining)",
    _I,
)

# 传输层/服务端错误:turn 失败时用它把真因说出来,而不是只报"超时"
_ERROR = re.compile(
    r"(stream disconnected|connection (reset|refused|closed)|error sending request|"
    r"network error|ECONNRESET|ETIMEDOUT|socket hang up|502 bad gateway|503|"
    r"service unavailable|internal server error|"
    # 模型名不合法/无权限(2026-09-16:coordinator 填了 fable-5-1,claude 回"issue with the selected model",起草静默超时)
    r"issue with the selected model|may not exist or you may not have access|invalid model|model not found|unknown model)",
    _I,
)

_WAIT = re.compile(
    # claude 风格 + kimi 风格("Run this command? / Approve once / ▶ 1.")的权限与登录对话框。
    # 注意别把角色报告里的 "VERDICT: APPROVE" 误判进来——这里只收对话框专属短语。
    r"(do you want to proceed|run this command\?|allow this|do you trust|trust (the files in )?(this )?folder|grant permission|"
    r"approve (once|for this session)|always (allow|approve)|reject with feedback|"
    r"\bpress\b.*\bto (continue|approve)|(?:❯|▶)\s*1\.\s|\(y/n\)|\[y/N\]|"
    # \b 防止把 gemini 的 "Authenticated with ..." (已认证,良性) 当成"需要认证";
    # authenticat(?:e|ion) 的 \b 同样挡住 "Authenticated"(后面是 ed,无词界)。
    r"\bauthenticat(?:e|ion)\b|sign ?in|log ?in again|/login|"
    # OAuth 跑着跑着过期(不是启动时没登录):各 CLI 措辞不同,下面是常见说法。只收"要你重新登录/认证"
    # 这一类(不收 "unauthorized"/"401"——validator 做联网核查时报告里满是 HTTP 401,会误伤)。
    # 判等人仍要过 is_waiting_human 的位置护栏(必须落在屏幕最底部的对话框、且空闲输入框已被顶掉),
    # 所以报告里引用这些词不会误判。2026-10-09 加,措辞按常见登录过期文案构造,非某次真实抓屏。
    r"session (?:has )?expired|token (?:has )?expired|credentials? (?:have )?expired|"
    r"re-?login|log ?in required|login required|please log ?in\b|"
    # agy 首次启动的登录选择画面(2026-09-03 实测漏判):"You are currently not signed in."
    # + "Select login method: > 1. Google OAuth" —— 用的是裸 ">" 不是 ❯/▶,且 "signed in"
    # 不匹配 `sign ?in`。只收这两句专属短语,不收裸 "> 1." (模型正文里的引用列表会误伤)。
    r"select login method|not signed in)",
    _I,
)

# 良性的 login 相关行(含 "/login" 或 "login" 字样,但 CLI 并没有在等人):
#  - 「⚠ Your login expires in 1 day · run /login to renew」快到期横幅/页脚(2026-09-09 实测);
#  - 用户自己敲的「❯ /login」命令回显、及其结果行「⎿ Login successful」「Login interrupted」
#    (2026-09-10 实战:theorist 登录完成、CLI 已空闲,回显仍留在滚动区,run 在 WAITING_HUMAN 卡了 15 小时)。
# 真正的登录画面("not signed in" / "select login method" / 提示你去 run /login 的错误行)照旧命中 _WAIT。
# "等人"的对话框允许离屏幕底部多远(按非空行计)。实测:真 trust 框命中后只剩 1 行,
# 而报告里引用同样短语时后面还有 17 行 —— 取 10 两边都留足余量(2026-09-20)。
WAIT_BOTTOM_LINES = 10

_LOGIN_BENIGN = re.compile(
    r"(login expires in|^\s*[❯>]\s*/login\b|\bLogin (?:successful|interrupted)\b|\blogged in as\b)", _I)

ADAPTERS: dict[str, Adapter] = {
    # ----- zero-vendor local test role -----
    # A python REPL, deliberately NOT a shell: the T3 DEAD guard refuses to inject into
    # shells (safety invariant we keep absolute), so the test role must run something
    # whose foreground process isn't bash/zsh.
    "echo": Adapter(
        key="echo",
        launch="python3 -q",
        ready_re=re.compile(r">>>\s*$"),
        limit_re=re.compile(r"__never_matches__"),
        waiting_re=re.compile(r"__never_matches__"),
    ),
    "claude": Adapter(
        key="claude",
        launch="claude",
        # Idle footer: '? for shortcuts' / 'auto mode on' (verified capture 2026-08-27).
        # 'esc to interrupt' appears only WHILE GENERATING -> busy veto, never ready.
        ready_re=re.compile(
            # 各权限模式页脚不同("auto mode on"/"bypass permissions on"/"accept edits on"),
            # 但都含 "shift+tab to cycle" —— 用它当共同指纹(2026-09-01 实测 bypassPermissions
            # 下页脚为 "⏵⏵ bypass permissions on (shift+tab to cycle) · ← for agents",
            # 原先只认 auto mode on/for shortcuts,导致 reviewer_claude 永远未就绪)。
            r"(shift\+tab to cycle|auto mode on|bypass permissions on|accept edits on|for shortcuts|❯\s*$)", _I | re.M),
        limit_re=_LIMIT,
        waiting_re=_WAIT,
        # 「Compacting conversation…」= autocompact 正在压上下文(claude 默认 on、阈值 auto)。
        # 实测这块画面**没有** "esc to interrupt",而页脚的 "shift+tab to cycle" 还在 → is_ready 返回 True,
        # 引擎就可能把指针派进正在压缩的窗格(按键被吞 → 白等一个 turn_timeout),或者把一份刚写了
        # VERDICT 的半成品报告当成"idle-confirmed 完成"(2026-09-18 用户提醒后查实:author 窗格 204 处
        # 压缩画面无一带 esc 提示)。压缩期间一律算忙。
        # 2026-10-09 实录(tests/fixtures/claude-working-timer-2026-10-09.txt):claude 2.1.28x 生成中的活动行是
        # "✢ Symbioting… (5m 57s · ↓ 21.0k tokens · thinking some more with xhigh effort)"——没有 "esc to interrupt",
        # 动词和符号每次都变,稳定的是「符号 动词… (时间 ·」这个骨架。此前这种画面被判"空闲",网页写着 1 空闲而它正在起草。
        busy_re=re.compile(r"esc to interrupt|Compacting conversation|^\s*[^\w\s]\s+\S+(?:…|\.\.\.)\s*\(\d+(?:m\s*\d+)?s\s*·", _I | re.M),
        # 横幅例:"Sonnet 5 with xhigh effort · Claude Max" / "fable-5-1 with max effort"
        # ⚠ 必须锚定真正的模型名:原先的 "任意词 + with X effort" 会匹配生成中的 spinner 行
        # 「Roosting… (11m · ↓44.5k tokens · thinking more with max effort)」,把标签显示成
        # "thinking more · max"(2026-09-18 用户问"opus 是不是 5、effort 是不是 max"时发现)。
        identity_res=(re.compile(r"\b((?:Claude\s+)?(?:[A-Z][A-Za-z0-9]*(?:[ -]\d+(?:[.-]\d+)*"
                                 r"|(?=\s+with\s+\w+\s+effort\s+·\s+Claude))|[a-z][a-z0-9]*-\d+(?:[.-]\d+)*))"
                                 r"\s+with\s+(low|medium|high|xhigh|max)\s+effort\b"),
                      # 会话内换过之后(council/switching.py):提示行「Set model to Sonnet 5.5 for this session only
                      # with xhigh effort」在横幅下面,比横幅新;页脚徽记「◉ xhigh ·」只在 effort 非默认时出现(2026-10-09 实测)
                      re.compile(r"Set model to (?P<model>[a-z][\w.\-]*(?:\s+[\d.]+)?) for this session only"
                                 r"(?: with (?P<effort>\w+) effort)?", _I),
                      re.compile(r"[◈◉●○◆]\s*(?P<effort>low|medium|high|xhigh|max)\s+·\s*$", _I)),
        model_flag="--model",
        # low|medium|high|xhigh|max(2026-09-11 实测 Opus 5 接受 max:横幅 "Opus 5 with max effort")
        effort_tpl="--effort {}",
        # workspace:工作区内编辑自动放行 + Bash/读取/联网免问;编辑工作区之外的文件仍会问。
        #   (2026-09-10 实战:单独 acceptEdits 时 Bash 照样弹,theorist 一个 python3 版本检查就把 run 挂住)
        auto_workspace=("--permission-mode", "acceptEdits",
                        "--allowedTools", "Bash,Read,Glob,Grep,WebFetch,WebSearch,Agent"),
        # full(默认):完全不问 —— 用户明确要求所有角色会话默认 --dangerously-skip-permissions(2026-09-10)
        auto_full=("--dangerously-skip-permissions",),
        no_mcp=("--strict-mcp-config",),
        # trust 弹窗自动确认(2026-09-16 用户要求:每次都要人工回车太烦)。claude 光标默认停在「No, exit」,
        # 所以要 ↓ 再回车;万一光标已在 Yes 就直接回车。工作区是用户自己配置的目录,自动信任是合理的。
        dismiss=(("claude trust 弹窗", re.compile(r"❯\s*No, exit[\s\S]{0,200}Yes, I trust this folder"), ("Down", "Enter")),
                 ("claude trust 弹窗", re.compile(r"❯\s*Yes, I trust this folder"), ("Enter",))),
        idle_re=re.compile(r"shift\+tab to cycle", _I),
        # 实测原文:「Context low (8% remaining) · Run /compact to compact & continue」。
        # settings.json 的 autoCompactEnabled 已显式设 true,正常不该出现;真出现就是自动压缩
        # 没生效(关了/压不动),此时替用户敲 /compact,别让它干等着。
        context_full=(("claude 上下文告急", re.compile(r"Context low \(\d+% remaining\)[\s\S]{0,40}/compact", _I),
                       "/compact"),),
    ),
    "codex": Adapter(
        key="codex",
        launch="codex",
        # 2026-09-01 修好本机 codex(0.145.0)后逐项实测:
        #   -s/--sandbox: read-only | workspace-write | danger-full-access
        #   -a/--ask-for-approval: untrusted | on-request | never
        #   ⚠ 无 --full-auto(该版不存在);全放行是 --dangerously-bypass-approvals-and-sandbox
        # codex 是唯一原生就有"读全局/只写工作区"沙箱的 CLI,workspace 档给它配上 never
        # 免审批,才真正做到工作区内不打断。
        model_flag="-m",
        # codex 无专用 flag,走 -c 覆盖配置:值需带引号(TOML 字符串),外层单引号防 shell 剥掉(用户 2026-09 的写法)
        effort_tpl="-c 'model_reasoning_effort=\"{}\"'",
        auto_workspace=("--sandbox", "workspace-write", "--ask-for-approval", "never"),
        auto_full=("--dangerously-bypass-approvals-and-sandbox",),
        # 有新版本时启动先弹「1. Update now / 2. Skip / 3. Skip until next version」,
        # 其中的 "Press enter to continue" 会误中 _WAIT;选 2 跳过(不替用户升级)。2026-09-07 实测。
        # 升级菜单选 2「Skip」:只跳过这一次、不落盘,不影响用户自己在 council 之外用 codex 时的升级提示
        # (选 3「Skip until next version」会全局记住);「Update now」会退出当前会话,绝不自动选。
        dismiss=(("codex 升级菜单(Skip)", re.compile(r"Update available!.*?Skip until next version", re.S),
                  ("2", "Enter")),
                 # 0.154.0 实测:「Do you trust the contents of this directory? › 1. Yes, continue / 2. No, quit
                 # / Press enter to continue」光标在 1
                 ("codex trust 弹窗", re.compile(r"›\s*1\. Yes, continue[\s\S]{0,80}Press enter to continue"), ("Enter",)),
                 # trust 之后若 hooks 有新增/变更再弹一框:
                 # 「Hooks need review › 1. Review hooks / 2. Trust all and continue / 3. Continue without
                 # trusting (hooks won't run)」。选 2 以启用 hooks。
                 ("codex hooks 审核框(Trust all)",
                  re.compile(r"Hooks need review[\s\S]{0,400}?›\s*1\. Review hooks[\s\S]{0,300}?Press enter to confirm"),
                  ("2", "Enter")),
                 # 2026-10-01 实测:临近额度时一轮结束后弹「Approaching rate limits / Switch to gpt-5.6-luna for lower
                 # credit usage? › 1. Switch … / 2. Keep current model / 3. Keep current model (never show again)」。
                 # 不认识它,就绪检查 120 秒后停了整个 run(两次),之后空等 25 小时。选 2:不降模型、只本次有效;
                 # 3 会写进 codex 全局配置(不碰),1 会换成旧的小模型(绝不自动选)。
                 ("codex 额度提醒换模型(保持当前模型)",
                  re.compile(r"Approaching rate limits[\s\S]{0,300}?2\. Keep current model[\s\S]{0,300}?Press enter to confirm"),
                  ("2", "Enter"))),
        dismiss_at_bottom=True,
        noise_re=re.compile(r"[\u2800-\u28ff]"),   # 空闲页的盲文点阵微光动画(每帧都变)
        # 空闲态状态栏 "gpt-6-astra ultra · ~/path"(横幅里 "model: loading" 阶段还没有它)
        idle_re=re.compile(r"^\s*[\w.\-]+\s+(?:low|medium|high|ultra|xhigh|minimal|none)\s+·\s+[~/]", _I | re.M),
        # 2026-09-01 实测本机 codex 0.145.0 的空闲态:最后一行是状态栏
        #   "gpt-5.6-sol ultra · ~/project"
        # 原先写 `›\s*$`(要求行尾是 ›)永远匹配不上 → is_ready 恒 False → 派发前必然
        # ready_timeout 超时把 run 拖停。改用"模型 · 路径"状态栏 + 输入框特征。
        # 2026-09-01 二次修正:状态栏尾部会多出 git 分支段("· ~/path · Main [default]"),
        # 原先要求"行尾必须是路径"于是匹配不上 → is_ready 恒 False。去掉行尾锚定。
        ready_re=re.compile(r"(·\s+[~/][\w./ -]*|▌|type a message|send a message)", _I | re.M),
        limit_re=_LIMIT,
        waiting_re=_WAIT,
        busy_re=re.compile(r"esc to interrupt", _I),
        # 状态栏例:"gpt-6-astra ultra · ~/project · Main [default]"
        identity_res=(re.compile(r"\b(gpt-[\w.\-]+)\s+(low|medium|high|ultra|xhigh|max|minimal|none)\b", _I),),
    ),
    "gemini": Adapter(
        key="gemini",
        launch="gemini",
        ready_re=re.compile(r"(Type your message|>\s*$|╭|GEMINI)", _I),
        limit_re=_LIMIT,
        waiting_re=_WAIT,
        model_flag="-m",
        auto_workspace=("--approval-mode", "auto_edit"),
        auto_full=("--approval-mode", "yolo"),
    ),
    "kimi": Adapter(
        key="kimi",
        launch="kimi",
        # 2026-09-18:原来的 `>\s*$` 匹配不上 kimi 的输入框——框线是 "│ >   …   │",行尾是框的右边;
        # "kimi"/"type" 在这版界面上也不出现。派给 kimi 角色会卡满 ready_timeout(codex 动画那次的同款)。
        # 改用状态栏指纹(Never Ask / K3 thinking / context: N%),generating 时由 busy_re 否决。
        ready_re=re.compile(rf"(>\s*[│|]?\s*$|{switching.KIMI_MODE}|{switching.KIMI_NAME}\s+thinking"
                            r"|context:\s*\d+%|type a message)", _I),
        # kimi 生成中在提示行前打一个月相 spinner(🌑…🌘),空闲时没有——2026-09-18 用实发一句
        # "reply with exactly: PONG" 抓帧确认。没有它的话,上面的状态栏指纹在生成中同样命中,
        # 引擎会把正在干活的 kimi 当空闲(派进去/误判完成)。
        # 2026-10-01 实测:kimi 推理中的画面是「⠴ thinking…」(盲文转轮 + thinking…),没有月相也没有 esc 提示,
        # 此前不算忙:它写完报告还在想时,引擎会把报告当作交稿。状态栏的「K3 thinking: max」是冒号,不匹配。
        busy_re=re.compile(r"[\U0001F311-\U0001F318]|esc to (interrupt|cancel)|thinking(?:…|\.\.\.)", _I),
        limit_re=_LIMIT,
        waiting_re=_WAIT,
        # 状态栏例:"Never Ask  K3 thinking: high  ~/project";启动框回退:"Model:  K3"
        identity_res=(switching.KIMI_STATUS,
                      re.compile(rf"\b({switching.KIMI_NAME})\s+thinking(?::\s*(\w+))?", _I),
                      re.compile(rf"Model:\s+({switching.KIMI_NAME})(?=\s{{2,}}|$)", _I)),
        model_flag="-m",
        auto_workspace=("-y",),
        auto_full=("--auto",),
        # 实测:「Project-level MCP servers are disabled until you explicitly choose Trust … ❯ Trust this folder / Don't trust」光标在 Trust
        dismiss=(("kimi trust 弹窗", re.compile(r"❯\s*Trust this folder"), ("Enter",)),),
        idle_re=re.compile(r"context:\s*\d+%", _I),      # 状态栏 "context: 0% (0/1M)"
    ),
    # Muse Code(命令 `muse`,2026-09-18 用户装好后加入;本机 1.3.0)。开关全部来自 `muse --help` 实测:
    #   --model <id>                   模型(muse-spark-1.3 / -1.2,带 -internal 的是内部版)
    #   --reasoning-effort <none|minimal|low|medium|high|xhigh|max|ultra>   默认 high(⚠ 启动即写全局默认,见下 effort_tpl)
    #   --yolo                         关审批+关沙箱+本次信任工作区(= autonomy full;顺带免掉 trust 提问)
    #   --approval-mode never --trust-workspace   工作区内免问但保留沙箱(= autonomy workspace)
    # 界面指纹用 `--provider echo`(本地回声模式,不登录不花额度)实机抓的:
    #   状态栏 "  muse-spark-1.3 · /path · YOLO";输入框 "❯" 与占位符 "Type @ to search…"
    "muse": Adapter(
        key="muse",
        launch="muse",
        model_flag="--model",
        # ⚠ 不能用 `--reasoning-effort X`:它启动即把 X 写进 ~/.config/muse/settings.json 的 reasoning_effort(全局默认,
        # 2026-10-09 实测);`-c reasoning_effort="X"` 是「仅本次运行」,状态栏同样显示 X、文件不变。值要是 JSON 字符串,
        # 外层单引号防 shell 剥掉(与 codex 的写法一致)。--model 不写默认(实测)。
        effort_tpl="-c 'reasoning_effort=\"{}\"'",
        auto_workspace=("--approval-mode", "never", "--trust-workspace"),
        auto_full=("--yolo",),
        # 状态栏后面可能跟着一句警告(「· YOLO   Git sandbox relaxation cannot resolve …」,非 git 目录里 2026-10-09 实测),
        # 所以 YOLO 之后不要求行尾
        ready_re=re.compile(r"(·\s*(YOLO|on-request|never|untrusted|read-only)(?:\s|$)|Type @ to search)", _I | re.M),
        busy_re=re.compile(r"esc to (interrupt|cancel)", _I),
        limit_re=_LIMIT,          # "Quota exceeded" 已被 _LIMIT 的 quota (exceeded|reached) 覆盖
        # 未登录时它停在「Log in with browser · Enter to choose / Set an API key」——本工具绝不代办登录,
        # 判为等人并通知(铁律 1:认证零接触)。_WAIT 的 "log ?in again"/"sign ?in" 不匹配这两句,单独加。
        waiting_re=re.compile(_WAIT.pattern + r"|log in with browser|set an api key|not logged in", _I),
        # 状态栏 "muse-spark-1.3 · max · /path · YOLO"(effort 段 2026-10-09 实测;老版本没有也能只读到模型)
        identity_res=(re.compile(r"^\s*(muse-[\w.\-]+)\s+·(?:\s+(none|minimal|low|medium|high|xhigh|max|ultra)\s+·)?", _I | re.M),),
        idle_re=re.compile(r"·\s*(YOLO|on-request|never|untrusted|read-only)(?:\s|$)", _I | re.M),
    ),
    "agy": Adapter(
        key="agy",
        launch="agy",
        # Antigravity CLI (Gemini CLI 的继任者,2026-06-18 起 Gemini CLI 停服)。
        # 2026-09-01 本机 v1.1.23 实测:
        #   状态栏(空闲/常驻)形如 "accept-edits · Gemini 3.7 Flash · high" 或 "Gemini 3.7 Flash · high"
        #   —— 结尾恒为 reasoning effort,用它当就绪指纹。
        #   首次进入某项目会弹 "Do you trust the contents of this project?"(--dangerously-skip-
        #   permissions 也不跳过),由共用 _WAIT 的 "do you trust" 命中 → WAITING_HUMAN。
        #   认证=系统 keyring + Google 浏览器登录(非 API key)。
        #   skills 发现路径:~/.gemini/config/skills/<name>/ 与 <workspace>/.agents/skills/
        # 页脚以 "· high" 结尾;角色留了后台任务(如 tail -f)时 agy 追加 " · 1 task(s) · /tasks",此前就此判"未就绪",
        # 一次长 run 的第三遍在第 11 步因 scout 的一个 tail -f 两次 "not ready within 120s" 停掉(2026-10-06)
        ready_re=re.compile(r"·\s*(low|medium|high|xhigh|max)(\s*·\s*\d+\s*task\(s\)\s*·\s*/tasks)?\s*$", _I | re.M),
        # 空闲时输入框是单独一行的 ">"(两条横线之间;tests/fixtures/agy-background-task-2026-10-06.txt)。
        # 页脚再怎么变(任务计数、新提示),只要底部有这个空输入框、又不在忙,就是空着——不用问也不用教(2026-10-07)
        prompt_re=re.compile(r"^\s*>\s*$", re.M),
        limit_re=_LIMIT,
        waiting_re=_WAIT,
        # 启动横幅例:"Gemini 3.8 Flash (High)";状态栏回退:"… · Gemini 3.8 Flash · high"
        identity_res=(re.compile(r"(Gemini\s[\d.]+\s[A-Za-z]+)\s*\((low|medium|high|xhigh|max)\)", _I),
                      re.compile(r"·\s*(Gemini\s[\d.]+\s[A-Za-z]+)\s*·\s*(low|medium|high|xhigh|max)", _I)),
        # busy 指纹未实测(未捕获到生成中画面);漏判由 ensure_ready 的"画面静默两拍"兜底
        busy_re=re.compile(r"(esc to (interrupt|cancel)|thinking…|working…)", _I),
        model_flag="--model",
        effort_tpl="--effort {}",      # 合法值随 agy 版本变,网页清单实时读 `agy --help`(2026-09-29 已有 max)
        auto_workspace=("--mode", "accept-edits"),
        auto_full=("--dangerously-skip-permissions",),
        # 2026-09-11 实战:一轮结束后 agy 弹「How's the CLI experience so far? [1] Good [2] Fine [3] Bad [0] Skip」
        # 体验调查。它不匹配 _WAIT,状态栏又照常在,于是引擎判"就绪"并派发,指针行被调查框吞掉,
        # 25 分钟 turn_timeout 后才被 Esc 带走(2026-09-11 一次 run 的 round 7)。按 0 跳过,记 auto_dismiss。
        dismiss=(("agy 体验调查", re.compile(r"How'?s the CLI experience so far\?.*\[0\]\s*Skip", re.S | _I),
                  ("0",)),
                 # 实测:「Do you trust the contents of this project? > Yes, I trust this folder / No, exit」光标在 Yes
                 ("agy trust 弹窗", re.compile(r">\s*Yes, I trust this folder"), ("Enter",))),
        idle_re=re.compile(r"\? for shortcuts", _I),        # 页脚 "? for shortcuts … Gemini 3.8 Flash · high"
    ),
    # ----- user-defined CLI: launch command MUST be given per-role (`command = "..."`,
    # flags welcome, e.g. "mytool --yolo"). No UI fingerprints are assumed: readiness
    # falls back to screen-quiescence, completion to the report file + nonce.
    "other": Adapter(
        key="other",
        launch="",   # enforced at load(): cli="other" requires an explicit command
        ready_re=re.compile(r"[\s\S]"),      # any content; quiescence check does the work
        limit_re=_LIMIT,
        waiting_re=_WAIT,
    ),
}


def get(key: str) -> Adapter:
    if key not in ADAPTERS:
        raise KeyError(
            f"unknown cli {key!r}. Known: {', '.join(sorted(ADAPTERS))}. "
            f"Add one in council/adapters.py."
        )
    return ADAPTERS[key]
