"""뜻 색인에 쓰는 임베딩. 내 컴퓨터에서 llama.cpp 의 llama-server 로 만든다.

임베딩은 "글의 뜻을 숫자 목록(벡터)으로 바꾼 것"이다. 뜻이 비슷한 글은 숫자 목록도 비슷하다.
그래서 "길드장"으로 물어도 "길드 마스터"를 적은 문서를 찾는다.

- 모델 파일(GGUF)은 `models/` 에 둔다. git 에 올리지 않는다. 받는 법은 README "뜻 색인".
- 서버는 TCP 포트가 아니라 유닉스 소켓으로 듣는다. 소켓은 나만 들어갈 수 있는 임시 폴더(권한 700)에 둔다.
  그래서 다른 프로그램이 그 자리를 먼저 차지해 문서를 받아 가지 못한다. 문서는 밖으로 나가지 않는다.
- 모델 파일이 없거나 서버가 뜨지 않으면 낱말 색인만 쓴다. 오류로 멈추지 않는다.
"""

from __future__ import annotations

import array
import atexit
import json
import math
import operator
import os
import http.client
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

__all__ = ["Embedder", "EmbedError", "from_config", "normalize", "to_blob", "from_blob", "dot", "stop_on_signal"]

DEFAULT_MODEL = "models/bge-m3-q8_0.gguf"


def normalize(v) -> array.array:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return array.array("f", (x / n for x in v))


def to_blob(v: array.array) -> bytes:
    return v.tobytes()


def from_blob(b: bytes) -> array.array:
    a = array.array("f")
    a.frombytes(b)
    return a


def dot(a, b) -> float:
    return sum(map(operator.mul, a, b))


class EmbedError(RuntimeError):
    pass


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


# 이 도구가 강제로 끝나도(SIGKILL) llama-server 가 남지 않게 지켜보는 작은 프로세스.
# 2초마다 부모(이 도구)와 llama-server 를 보고, 부모가 없어지면 llama-server 를 끈다.
_WATCHDOG = """
import os, signal, sys, time
parent, child = int(sys.argv[1]), int(sys.argv[2])
def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
while alive(child):
    if not alive(parent):
        os.kill(child, signal.SIGTERM)
        break
    time.sleep(2)
"""


class Embedder:
    """llama-server 하나를 띄워 두고 글을 임베딩으로 바꾼다."""

    def __init__(self, model_path: str, *, server_bin: str = "llama-server", log_path: str = "", url: str = ""):
        self.model_path = model_path
        self.server_bin = server_bin
        self.log_path = log_path
        self.url = url.rstrip("/")  # 이미 떠 있는 서버를 쓸 때
        self.proc: Optional[subprocess.Popen] = None
        self.watchdog: Optional[subprocess.Popen] = None
        self.sock_dir = ""
        self.sock_path = ""
        st = os.stat(model_path) if os.path.exists(model_path) else None
        # 캐시 열쇠에 들어가는 모델 이름. 파일이 바뀌면 임베딩을 다시 만든다
        self.model_id = f"{os.path.basename(model_path)}:{st.st_size if st else 0}"

    # ---- 서버
    def start(self, timeout: float = 90.0) -> None:
        if self.url:
            return
        if self.proc and self.proc.poll() is None:
            return
        if not os.path.exists(self.model_path):
            raise EmbedError(f"모델 파일이 없다: {self.model_path}")
        binary = shutil.which(self.server_bin) or self.server_bin
        self.sock_dir = tempfile.mkdtemp(prefix="lutrag-")  # 권한 700
        self.sock_path = os.path.join(self.sock_dir, "embed.sock")
        log = open(self.log_path or os.devnull, "ab")
        args = [binary, "-m", self.model_path, "--embeddings", "--pooling", "cls", "--host", self.sock_path,
                "-c", "8192", "-b", "8192", "-ub", "8192", "-np", "1", "-ngl", "99"]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        except OSError as e:
            self._remove_sock_dir()
            raise EmbedError(f"llama-server 를 실행하지 못했다: {e}")
        finally:
            log.close()
        self.watchdog = subprocess.Popen([sys.executable, "-c", _WATCHDOG, str(os.getpid()), str(self.proc.pid)],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         start_new_session=True)
        atexit.register(self.close)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                code = self.proc.returncode
                self.close()
                raise EmbedError(f"llama-server 가 바로 끝났다 (종료 코드 {code}). 로그: {self.log_path or '없음'}")
            if os.path.exists(self.sock_path):
                try:
                    status, _ = self._request("GET", "/health", None, 2)
                    if status == 200 and self.proc.poll() is None:
                        return
                except OSError:
                    pass
            time.sleep(0.3)
        self.close()
        raise EmbedError("llama-server 가 제때 뜨지 않았다")

    def _request(self, method: str, path: str, body: Optional[bytes], timeout: float) -> tuple[int, bytes]:
        if self.url:  # 설정에 적은, 이미 떠 있는 서버
            req = urllib.request.Request(self.url + path, data=body, method=method,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        conn = _UnixConnection(self.sock_path, timeout)
        try:
            conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def _remove_sock_dir(self) -> None:
        if self.sock_dir:
            shutil.rmtree(self.sock_dir, ignore_errors=True)
        self.sock_dir = self.sock_path = ""

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self.watchdog and self.watchdog.poll() is None:
            self.watchdog.terminate()
        self.watchdog = None
        self._remove_sock_dir()

    # ---- 임베딩
    def embed(self, texts: list[str]) -> list[array.array]:
        if not texts:
            return []
        self.start()
        body = json.dumps({"input": texts, "model": "embed"}).encode("utf-8")
        try:
            status, raw = self._request("POST", "/v1/embeddings", body, 300)
            if status != 200:
                raise EmbedError(f"임베딩 서버가 {status} 로 답했다")
            data = json.loads(raw)["data"]
        except (urllib.error.URLError, OSError, ValueError, KeyError, http.client.HTTPException) as e:
            raise EmbedError(f"임베딩을 받지 못했다: {e}")
        data.sort(key=lambda d: d.get("index", 0))
        vecs = [normalize(d["embedding"]) for d in data]
        if len(vecs) != len(texts):
            raise EmbedError("임베딩 수가 글 수와 다르다")
        return vecs


def from_config(config: dict, config_dir: str, data_dir: str) -> Optional[Embedder]:
    """설정의 search.embedding 으로 Embedder 를 만든다. 모델 파일이 없으면 None (낱말 색인만 쓴다)."""
    e = ((config.get("search") or {}).get("embedding")) or {}
    if e.get("enabled") is False:
        return None
    model = str(e.get("model") or DEFAULT_MODEL)
    model = model if os.path.isabs(model) else os.path.normpath(os.path.join(config_dir, model))
    url = str(e.get("url") or "")
    if not url and not os.path.exists(model):
        return None
    if not url and not shutil.which(str(e.get("server") or "llama-server")):
        print("뜻 색인을 쓰지 않는다: llama-server 를 찾지 못했다 (brew install llama.cpp)", file=sys.stderr)
        return None
    return Embedder(model, server_bin=str(e.get("server") or "llama-server"),
                    log_path=os.path.join(data_dir, "embed-server.log"), url=url)


def stop_on_signal(embedder: Embedder) -> None:
    """SIGTERM 으로 끝날 때도 llama-server 를 함께 끈다."""
    def handler(signum, frame):
        embedder.close()
        raise SystemExit(0)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):  # 주 스레드가 아니면 걸 수 없다
            pass
