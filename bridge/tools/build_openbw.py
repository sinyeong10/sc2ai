"""OpenBW(엔진 + BWAPI 포크)와 빌드 실행기를 Windows GCC 로 빌드한다.

    python -X utf8 bridge/tools/build_openbw.py              # 전체 (처음 약 80초, 다음부터는 바뀐 것만)
    python -X utf8 bridge/tools/build_openbw.py --jobs 4     # 메모리가 적을 때

준비물:
  git submodule update --init third_party/openbw third_party/openbw-bwapi
  winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e --scope user      (g++, cmake, ninja 포함)

결과: build-openbw/bwapi/bin/ 의 BWAPILauncher.exe, BuildExecutor.dll 과 GCC 런타임 DLL. 이 폴더는 git 제외다.
서브모듈 소스는 고치지 않는다. 최신 GCC 에서 빠진 표준 헤더와 localtime_r 은 컴파일 옵션으로 채운다.
단 하나, 게임 시드를 밖에서 정할 수 있게 sync.h 의 사본을 build-openbw/overlay/ 에 만들어 한 줄을 더해 쓴다(SEED_PATCH).
엔진은 시계로 시드를 정해 시작 자리와 시작 일꾼의 방향이 판마다 달라진다. 게임 규칙은 건드리지 않는다.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
ENGINE = ROOT / "third_party" / "openbw"
FORK = ROOT / "third_party" / "openbw-bwapi"
OUT = ROOT / "build-openbw"
BIN = OUT / "bwapi" / "bin"
FORK_FLAGS = "-w -include cstdint -include locale -include codecvt -D_POSIX_THREAD_SAFE_FUNCTIONS"
SEED_LINE = "\t\t\tst.lcg_rand_state = rand_state;\n"
SEED_PATCH = ('\t\t\tif (const char* s = std::getenv("OPENBW_GAME_SEED")) if (*s) rand_state = (uint32_t)std::strtoul(s, nullptr, 10);\n'
              + SEED_LINE)
RUNTIME_DLLS = ("libstdc++-6.dll", "libgcc_s_seh-1.dll", "libwinpthread-1.dll")


def find_toolchain():
    """g++, cmake, ninja 가 함께 있는 폴더. PATH 를 먼저 보고, 없으면 winget 의 WinLibs 설치 폴더를 본다."""
    dirs = [Path(d) for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    dirs += sorted(packages.glob("BrechtSanders.WinLibs*/mingw64/bin"))
    for d in dirs:
        if all((d / f"{t}.exe").exists() for t in ("g++", "cmake", "ninja")) and (d / RUNTIME_DLLS[0]).exists():
            return d
    raise SystemExit("g++, cmake, ninja 를 찾지 못했다. 설치: "
                     "winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e --scope user")


def make_overlay():
    """시드 한 줄을 더한 sync.h 사본. 원문이 예상과 다르면(서브모듈을 올렸을 때) 조용히 넘어가지 않고 멈춘다."""
    text = (ENGINE / "sync.h").read_text(encoding="utf-8")
    if text.count(SEED_LINE) != 1:
        raise SystemExit("third_party/openbw/sync.h 의 start_game 이 바뀌었다. build_openbw.py 의 SEED_LINE 을 맞춰야 한다")
    text = "#include <cstdlib>\n" + text.replace(SEED_LINE, SEED_PATCH)
    dst = OUT / "overlay" / "sync.h"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() or dst.read_text(encoding="utf-8") != text:  # 안 바뀌었으면 다시 컴파일하지 않게
        dst.write_text(text, encoding="utf-8", newline="\n")
    return dst.parent


def run(cmd, env, log):
    print("$", " ".join(str(c) for c in cmd[:6]), "...", flush=True)
    with open(log, "w", encoding="utf-8") as f:
        code = subprocess.run([str(c) for c in cmd], env=env, stdout=f, stderr=subprocess.STDOUT).returncode
    if code:
        lines = Path(log).read_text(encoding="utf-8", errors="replace").splitlines()
        errors = [x for x in lines if "error" in x.lower() or "undefined reference" in x]
        print("\n".join((errors or lines)[:20]))
        raise SystemExit(f"실패(코드 {code}). 전체 기록: {log}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    ap.add_argument("--executor-src", type=Path, default=ROOT / "bridge" / "cpp", help="실행기 CMake 폴더")
    ap.add_argument("--executor-name", default="BuildExecutor", help="bin 에 놓을 DLL 이름(다른 버전을 나란히 둘 때)")
    args = ap.parse_args()

    for path in (ENGINE / "bwgame.h", FORK / "CMakeLists.txt"):
        if not path.exists():
            raise SystemExit(f"{path} 가 없다. git submodule update --init third_party/openbw third_party/openbw-bwapi")
    tc = find_toolchain()
    print("도구:", tc)
    env = dict(os.environ, PATH=str(tc) + os.pathsep + os.environ.get("PATH", ""))
    OUT.mkdir(exist_ok=True)
    overlay = make_overlay()
    common = ["-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_CXX_COMPILER={(tc / 'g++.exe').as_posix()}"]

    run([tc / "cmake.exe", "-S", FORK, "-B", OUT / "bwapi", *common, f"-DCMAKE_C_COMPILER={(tc / 'gcc.exe').as_posix()}",
         "-DCMAKE_POLICY_VERSION_MINIMUM=3.5", f"-DOPENBW_DIR={ENGINE.as_posix()}", f"-DCMAKE_CXX_FLAGS={FORK_FLAGS} -iquote {overlay.as_posix()}"],
        env, OUT / "configure.log")
    run([tc / "ninja.exe", "-C", OUT / "bwapi", "-j", args.jobs, "BWAPILauncher"], env, OUT / "build.log")

    ex = OUT / f"executor-{args.executor_name}"
    run([tc / "cmake.exe", "-S", args.executor_src, "-B", ex, *common, "-DOPENBW=ON", "-DCMAKE_CXX_FLAGS=-w -include cstdint",
         f"-DBWAPI_INCLUDE_DIR={(FORK / 'bwapi' / 'include').as_posix()}", f"-DBWAPI_LIB_DIR={(OUT / 'bwapi' / 'lib').as_posix()}"],
        env, OUT / "executor-configure.log")
    run([tc / "ninja.exe", "-C", ex, "-j", args.jobs], env, OUT / "executor-build.log")

    shutil.copy2(ex / "BuildExecutor.dll", BIN / f"{args.executor_name}.dll")
    for name in RUNTIME_DLLS:
        shutil.copy2(tc / name, BIN / name)
    print("완료:", BIN)


if __name__ == "__main__":
    sys.exit(main())
