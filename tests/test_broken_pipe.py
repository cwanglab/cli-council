# 0.14.1 回归:客户端先断开(刷新/关页/断网)时,服务器写响应不得抛 BrokenPipe traceback。
# 用户实机抓到:刷新页面瞬间,旧页面的流请求 404 写回死 socket,控制台喷完整栈。
# 服务器行为本身没错(连接本来就没了),但喷 traceback = 噪音 + 吓人,必须静默收摊。
import contextlib
import io
import socket
import threading
import time
import unittest

from council import webui


class TestBrokenPipe(unittest.TestCase):
    def test_json_write_into_dead_socket_does_not_raise(self):
        """单元级:_json/_respond 往已断开的连接写字,不许抛出来。"""
        h = object.__new__(webui.Handler)          # 跳过 socket 初始化,只测写路径

        class DeadWfile:
            def write(self, data):
                raise BrokenPipeError(32, "Broken pipe")

        h.wfile = DeadWfile()
        h.send_response = lambda *a, **k: None
        h.send_header = lambda *a, **k: None
        h.end_headers = lambda *a, **k: None
        h._json(404, {"error": "no such session"})   # 不抛即过

    def test_abort_mid_request_no_traceback_and_server_alive(self):
        """端到端:真服务器 + 客户端 RST 强重置(模拟刷新页面中断请求);
        stderr 不得出现 traceback,服务器照常应答。SO_LINGER(0) 让 close 立刻发 RST,
        服务器写响应时撞上死连接——正是用户实机抓到的场景。"""
        import struct
        srv = webui.ThreadingHTTPServer(("127.0.0.1", 0), webui.Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        buf = io.StringIO()
        try:
            with contextlib.redirect_stderr(buf):
                for _ in range(5):   # 时序竞态,多打几枪确保覆盖
                    s = socket.create_connection(("127.0.0.1", port))
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                 struct.pack("ii", 1, 0))
                    s.sendall(b"GET /api/term/stream?session=ccdeadbeef_nope HTTP/1.1\r\n"
                              b"Host: 127.0.0.1\r\n\r\n")
                    s.close()
                    time.sleep(0.2)
                # 服务器必须仍然活着且正常应答
                s2 = socket.create_connection(("127.0.0.1", port))
                s2.sendall(b"GET /vendor/xterm.css HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                head = s2.recv(200)
                s2.close()
                self.assertIn(b"200", head)
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertNotIn("BrokenPipe", buf.getvalue())
        self.assertNotIn("Traceback", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
