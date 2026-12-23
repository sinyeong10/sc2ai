"""OpenBW 를 직접 띄우고 조종하는 백엔드 (make_env("sc1-openbw")).

게임 하나 = BWAPILauncher 프로세스 하나 = 이 객체 하나. 포트는 빈 것을 골라 쓰므로 여러 개를 동시에 만들 수 있다.
게임 안에서는 bridge/cpp 의 실행기가 protocol.md 를 처리한다. 빌드: bridge/tools/build_openbw.py
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import tempfile
import time
from pathlib import Path

import sc1_config as cfg
from env import RemoteBackend

BIN = cfg.ROOT / "build-openbw" / "bwapi" / "bin"
MPQS = ("StarDat.mpq", "BrooDat.mpq", "Patch_rt.mpq")
HOST = "127.0.0.1"


class OpenBWNotReady(RuntimeError):
    """OpenBW 를 돌리는 데 필요한 파일이 없다."""


def check_ready(module="BuildExecutor", bin_dir=BIN):
    missing = [f"{bin_dir / f} (빌드: python -X utf8 bridge/tools/build_openbw.py)"
               for f in ("BWAPILauncher.exe", f"{module}.dll") if not (bin_dir / f).is_file()]
    missing += [f"{cfg.starcraft_dir() / f} (스타크래프트 1.16.1 에서 복사)"
                for f in MPQS if not (cfg.starcraft_dir() / f).is_file()]
    if missing:
        raise OpenBWNotReady("sc1-openbw 를 실행할 수 없다. 없는 파일:\n  " + "\n  ".join(missing))


def _kill_with_parent(proc):
    """파이썬이 강제 종료돼도 게임이 남지 않게 Windows Job Object 에 넣는다. 돌려준 핸들이 닫히면 게임도 끝난다."""
    if os.name != "nt":
        return None
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = k.CreateJobObjectW(None, None)
    info = (ctypes.c_byte * (144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112))()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    ctypes.c_uint32.from_buffer(info, 16).value = 0x2000                              # KILL_ON_JOB_CLOSE
    ok = k.SetInformationJobObject(ctypes.c_void_p(job), 9, info, len(info))
    ok = ok and k.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(proc._handle)))
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return lambda: k.CloseHandle(ctypes.c_void_p(job))


class OpenBWBackend(RemoteBackend):
    """map/seed/start_player 를 주지 않으면 sc1_config 의 기본값. trace 는 보정용 기록 파일 경로.
    no_change_frames: 명령을 기다리며 아무 변화가 없을 때 끝내는 한계. 안 주면 실행기가 가장 긴 생산·건설 시간의 1.5배로 정한다.
    logic=False: 검증 모드. 논리 규칙은 관측의 extra 에 적기만 하고 명령을 게임에 계속 시도한다 (tools/verify_logic.py).
    rules: 일꾼·건물 자리 규칙. "all" 기본, "old" 는 예전 규칙 (tools/compare_rules.py)."""

    def __init__(self, map=None, seed=None, start_player=None, timeout=60.0, module="BuildExecutor", trace=None,
                 no_change_frames=None, logic=True, rules="all", site_bias=None):
        self.proc = self._close_job = self._log = self._port_file = None
        check_ready(module)
        self.map_path = cfg.resolve_map(map)
        self.seed = cfg.DEFAULT_SEED if seed is None else int(seed)
        self.start_player = cfg.DEFAULT_START_PLAYER if start_player is None else int(start_player)
        base = cfg.starcraft_dir().resolve()
        try:
            rel = self.map_path.relative_to(base).as_posix()
        except ValueError:
            raise OpenBWNotReady(f"맵은 {base} 안에 있어야 한다: {self.map_path}") from None
        # 포트는 실행기가 직접 골라 이 파일에 적는다. 여기서 미리 고르면 동시에 띄운 두 게임이 같은 포트를 열 수 있다
        fd, name = tempfile.mkstemp(prefix="build-exec-port-")
        os.close(fd)
        self._port_file = Path(name)
        env = dict(os.environ)
        env.update({
            "BWAPI_CONFIG_AI__AI": str(BIN / f"{module}.dll"),
            "BWAPI_CONFIG_AUTO_MENU__AUTO_MENU": "SINGLE_PLAYER", "BWAPI_CONFIG_AUTO_MENU__AUTO_RESTART": "ON",
            "BWAPI_CONFIG_AUTO_MENU__MAP": rel, "BWAPI_CONFIG_AUTO_MENU__RACE": "Protoss",
            "BWAPI_CONFIG_AUTO_MENU__ENEMY_COUNT": "1", "BWAPI_CONFIG_AUTO_MENU__ENEMY_RACE": "Terran",
            "BWAPI_CONFIG_AUTO_MENU__GAME_TYPE": "USE_MAP_SETTINGS" if "UMS" in self.map_path.stem.split() else "MELEE",
            "OPENBW_ENABLE_UI": "0", "BUILD_EXEC_HOST": HOST, "BUILD_EXEC_PORT_FILE": name, "BUILD_EXEC_LOG": os.devnull,
            "OPENBW_GAME_SEED": str(self.seed),  # reset 마다 실행기가 다시 정한다. 이건 첫 게임용
            "BUILD_EXEC_START_PLAYER": str(self.start_player), "BUILD_EXEC_TRACE": str(trace or ""),
            "BUILD_EXEC_NO_CHANGE_FRAMES": str(-1 if no_change_frames is None else int(no_change_frames)),
            "BUILD_EXEC_LOGIC": "1" if logic else "0", "BUILD_EXEC_RULES": rules})
        if site_bias is not None:
            env["BUILD_EXEC_SITE_BIAS"] = str(site_bias)
        self._log = tempfile.TemporaryFile()
        try:
            self.proc = subprocess.Popen([str(BIN / "BWAPILauncher.exe")], cwd=base, env=env, stdin=subprocess.DEVNULL,
                                         stdout=self._log, stderr=subprocess.STDOUT,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self._close_job = _kill_with_parent(self.proc)
            self.host, self.port, self.timeout = HOST, None, timeout
            self.connect_timeout, self.on_wait = 2.0, (lambda m: None)
            self.next_id, self.inbox, self.sock = 0, [], None
            self._reconnect(time.time() + timeout)
        except BaseException:
            self.close()
            raise
        self.info.update({"backend": "openbw", "map": self.map_path.name, "seed": self.seed, "start_player": self.start_player})

    def output(self):
        """게임 프로세스가 찍은 글의 끝부분 (오류 설명용)."""
        if not self._log or self._log.closed:
            return ""
        self._log.seek(0)
        return self._log.read().decode("utf-8", "replace")[-1500:]

    def _reconnect(self, deadline):
        while True:
            if self.proc.poll() is not None:
                raise RuntimeError(f"OpenBW 가 끝났다(코드 {self.proc.returncode}).\n{self.output()}")
            try:
                if self.sock:
                    self.sock.close()
                if self.port is None:
                    text = self._port_file.read_text()
                    if not text.endswith("\n"):
                        raise OSError("아직 포트를 열지 않았다")
                    self.port = int(text)
                self._connect()
                return
            except OSError as e:
                if time.time() > deadline:
                    raise ConnectionError(f"OpenBW 실행기에 붙지 못했다: {e}\n{self.output()}") from e
                time.sleep(0.05)

    def reset(self, target, **kw):
        kw.setdefault("seed", self.seed)
        obs = super().reset(target, **kw)
        got = (obs.extra.get("start_player"), obs.extra.get("map"))
        if got[0] is not None and got != (self.start_player, self.map_path.name):
            raise RuntimeError(f"요청한 시작 자리·맵과 다르다: {got}, 요청 {(self.start_player, self.map_path.name)}")
        return obs

    def close(self):
        if getattr(self, "sock", None):
            super().close()
        if self._port_file:
            self._port_file.unlink(missing_ok=True)
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)
        if self._close_job:
            self._close_job()
            self._close_job = None
        if self._log:
            self._log.close()
