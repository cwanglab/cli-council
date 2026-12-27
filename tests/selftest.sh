#!/usr/bin/env bash
# cli-council 自测:零额度、不接触任何 AI 服务。三个 echo 角色(本地 python REPL)跑一轮到收敛,
# 再验证 council open(无桌面降级)与网页控制台各接口。任何一步不符即 SELFTEST FAIL 并非零退出。
#
# 用法
#   bash tests/selftest.sh --local     在当前机器(macOS / Linux;需 tmux ≥3.0、python3 ≥3.11、git)直接跑
#   docker run --rm -v "$PWD":/src:ro ubuntu:24.04 bash /src/tests/selftest.sh
#                                      在干净的 Ubuntu 容器里跑(缺 tmux/python3/git 时会 apt 安装)
#
# 安全承诺:只创建并销毁自己那三个会话(cc<hash>_alpha|beta|gamma),绝不 kill tmux 服务器;
#           网页控制台开在 7799 端口,不碰你正在用的 7787;COUNCIL_HEADLESS=1 保证不弹任何窗口。
set -u
export TERM="${TERM:-xterm-256color}" LANG="${LANG:-C.UTF-8}" COUNCIL_HEADLESS=1 DEBIAN_FRONTEND=noninteractive
PORT=7799
fail(){ echo "SELFTEST FAIL: $*"; [ -n "${WS:-}" ] && [ -s "$WS/web.log" ] && { echo "--- web.log ---"; tail -30 "$WS/web.log"; }; exit 1; }

if [ "${1:-}" = "--local" ]; then
  cd "$(dirname "$0")/.." || fail "cd"
else
  if ! { command -v tmux && command -v git && command -v python3; } >/dev/null 2>&1; then
    apt-get update -qq >/tmp/apt.log 2>&1 && apt-get install -y -qq tmux python3 git >>/tmp/apt.log 2>&1 \
      || { tail -5 /tmp/apt.log; fail "apt 安装失败"; }
  fi
  cp -r /src /root/cc && cd /root/cc || fail "复制到容器"
fi
echo "=== $(uname -sm) | $(tmux -V) | $(python3 -V) | git $(git --version | cut -d' ' -f3) ==="
echo "代理环境: $(env | grep -i _proxy | cut -d= -f1 | tr '\n' ' ')(空=无)"
python3 -c 'import sys; assert sys.version_info >= (3, 11), sys.version' 2>/dev/null || fail "需要 Python >= 3.11(标准库 tomllib)"

WS=$(mktemp -d "${TMPDIR:-/tmp}/cc-selftest.XXXXXX")
SESS=""; WEBPID=""
cleanup(){
  for s in $SESS; do tmux -L cli-council kill-session -t "$s" 2>/dev/null; done
  [ -n "$WEBPID" ] && { kill "$WEBPID" 2>/dev/null; wait "$WEBPID" 2>/dev/null; }
  rm -rf "$WS"
}
trap cleanup EXIT

echo "=== ⓪ 适配器指纹回归(录屏 fixture,不启动任何 CLI) ==="
python3 -m tests.test_adapters || fail "适配器回归测试未通过"
python3 -m tests.test_fixes_20260922 || fail "0.11.0 修复回归测试未通过"
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_file_viewer || fail "0.12.0 产物查看器测试未通过"

echo "=== ① council run(3 个 echo 角色,一轮到收敛) ==="
python3 -m council run templates/selftest.toml --workspace "$WS" --yes >"$WS/run.log" 2>&1; RC=$?
grep -v "ban-safety pause" "$WS/run.log" | tail -14
SESS=$(grep -o "in cc[0-9a-f]*_[a-z]*" "$WS/run.log" | sed 's/^in //' | sort -u | tr '\n' ' ')
[ "$RC" -eq 0 ] || fail "council run 退出码 $RC"
grep -q "^outcome : converged" "$WS/run.log" || fail "未收敛"
[ "$(echo "$SESS" | wc -w)" -eq 3 ] || fail "应有 3 个会话,实得: $SESS"

echo "=== ② runs / manual ==="
python3 -m council runs --workspace "$WS" | tail -4 || fail "council runs"
python3 -m council manual --workspace "$WS" | head -2 || fail "council manual"

echo "=== ③ 产物 ==="
R=$(ls -d "$WS"/.council/runs/*/ | tail -1)
for f in alpha beta gamma; do [ -s "$R/rounds/1/$f.report.md" ] || fail "缺 rounds/1/$f.report.md"; done
N=$(ls "$WS/.council/panes/" | wc -l | tr -d ' '); [ "$N" -ge 3 ] || fail "pane 日志只有 $N 个"
echo "报告 3 份,pane 日志 $N 个"

echo "=== ④ council open(headless → 应打印 attach 命令) ==="
python3 -m council open templates/selftest.toml --workspace "$WS" >"$WS/open.log" 2>&1 || { cat "$WS/open.log"; fail "council open"; }
H=$(grep -c "tmux -L cli-council attach -t" "$WS/open.log"); [ "$H" -ge 3 ] || { cat "$WS/open.log"; fail "attach 提示只有 $H 条"; }
echo "attach 提示 $H 条"

echo "=== ⑤ 网页控制台(端口 $PORT) ==="
python3 -m council web --port "$PORT" >"$WS/web.log" 2>&1 & WEBPID=$!
for i in $(seq 1 30); do python3 -c "import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:$PORT/', timeout=2)" >/dev/null 2>&1 && break; sleep 0.5; done
echo "web 就绪等待 $i 次"
kill -0 "$WEBPID" 2>/dev/null || { echo "--- web.log ---"; cat "$WS/web.log"; fail "council web 进程已退出"; }
req(){ python3 - "$PORT" "$@" <<'PY'
import sys, urllib.request
port, path = sys.argv[1], sys.argv[2]; body = sys.argv[3] if len(sys.argv) > 3 else None
r = urllib.request.Request(f"http://127.0.0.1:{port}" + path, data=body.encode() if body else None,
                           headers={"Content-Type": "application/json"} if body else {})
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 回环地址一律直连,无视代理环境
try:
    with opener.open(r, timeout=20) as f:
        print(path, "->", f.status, f.read().decode()[:150].replace("\n", " "))
except Exception as e:
    print(path, "-> ERROR", e); sys.exit(1)
PY
}
out=$(req /) || fail "GET /"; echo "$out"
out=$(req "/api/state?workspace=$WS") || fail "/api/state"; echo "$out"
out=$(req /api/pickdir '{"title":"t"}') || fail "/api/pickdir"; echo "$out"; echo "$out" | grep -q canceled || fail "/api/pickdir 在 headless 下应返回 canceled"
A=$(echo "$SESS" | tr ' ' '\n' | grep _alpha)
out=$(req /api/open "{\"session\":\"$A\",\"template\":\"selftest.toml\",\"workspace\":\"$WS\"}") || fail "/api/open"; echo "$out"
echo "$out" | grep -q "attach -t $A" || fail "/api/open 在 headless 下应返回 attach 命令"
out=$(req /api/openws "{\"workspace\":\"$WS\"}") || fail "/api/openws"; echo "$out"
echo "hello artifact" > "$WS/artifact-smoke.txt"
out=$(req "/api/file?workspace=$WS&name=artifact-smoke.txt") || fail "/api/file"; echo "$out"
echo "$out" | grep -q "hello artifact" || fail "/api/file 应返回文件正文"
python3 - "$PORT" "$A" <<'PY' || fail "/api/term/stream 首帧应为 meta"
import sys, urllib.request
port, sess = sys.argv[1], sys.argv[2]
req = urllib.request.Request(f"http://127.0.0.1:{port}/api/term/stream?session={sess}")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 回环直连
with opener.open(req, timeout=10) as f:
    head = f.read(64)          # 只读首帧就断开;断开后服务端只清 attach,不动会话
print("stream ->", head[:40])
assert b"event: meta" in head, head
PY
echo "SELFTEST PASS"
