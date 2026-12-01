#!/usr/bin/env python3
"""Build the original native and Java components without a package registry."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"


def run(arguments):
    print("+ " + " ".join(map(str, arguments)), flush=True)
    subprocess.run(list(map(str, arguments)), cwd=ROOT, check=True)


def version(arguments):
    result = subprocess.run(arguments, cwd=ROOT, capture_output=True, text=True, check=True)
    return (result.stdout + result.stderr).strip()


def java_compiler():
    javac = shutil.which("javac")
    if javac:
        return [javac]
    java = shutil.which("java")
    if not java:
        raise RuntimeError("Java 21 JDK is required; neither javac nor java was found.")
    fallback = [java, "-XX:-UsePerfData", "com.sun.tools.javac.Main"]
    version([*fallback, "-version"])
    return fallback


def build_cpp(sanitizers=False):
    compiler = os.environ.get("MATCHLEDGER_CXX", "g++")
    if not shutil.which(compiler):
        raise RuntimeError(f"C++ compiler {compiler!r} was not found. Install GCC or set MATCHLEDGER_CXX.")
    libraries = sorted((ROOT / "cpp/src").glob("*.cpp"))
    libraries = [p for p in libraries if p.name != "main.cpp"]
    if not libraries or not (ROOT / "cpp/src/main.cpp").is_file():
        raise RuntimeError("C++ source files are missing from this checkout.")
    common = [compiler, "-std=c++20", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-I", str(ROOT / "cpp/include")]
    release = [*common, "-O2"]
    targets = [
        ("matchledger-core", ROOT / "cpp/src/main.cpp", []),
        ("matchledger-test-core", ROOT / "cpp/src/main.cpp", ["-DMATCHLEDGER_TESTING"]),
        ("matchledger-cpp-tests", ROOT / "cpp/tests/test_main.cpp", []),
        ("matchledger-native-bench", ROOT / "cpp/tests/benchmark_main.cpp", []),
    ]
    for name, entry, defines in targets:
        if not entry.is_file():
            raise RuntimeError(f"Missing native entry point: {entry.relative_to(ROOT)}")
        run([*release, *defines, *libraries, entry, "-o", BUILD / name])
    if sanitizers:
        sanitizer_flags = [*common, "-O1", "-g", "-fno-omit-frame-pointer", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
        for name, entry in [("matchledger-core-sanitized", ROOT / "cpp/src/main.cpp"), ("matchledger-cpp-tests-sanitized", ROOT / "cpp/tests/test_main.cpp")]:
            run([*sanitizer_flags, *libraries, entry, "-o", BUILD / name])
    return {"compiler": version([compiler, "--version"]).splitlines()[0], "release_flags": release[1:], "sanitizers_built": sanitizers}


def build_java():
    compiler = java_compiler()
    sources = sorted((ROOT / "java/src").rglob("*.java")) + sorted((ROOT / "java/test").rglob("*.java"))
    if not sources:
        raise RuntimeError("Java source files are missing from this checkout.")
    classes = BUILD / "java"
    classes.mkdir(parents=True, exist_ok=True)
    # Argument-file support avoids shell quoting and platform command-size limits.
    version_flags = ["--release", "21"]
    common = ["--add-modules", "jdk.httpserver", "-encoding", "UTF-8", "-Xlint:all", "-d", str(classes), *map(str, sources)]
    argument_file = BUILD / "javac.args"
    compiler_version = version([*compiler, "-version"])
    fallback_reason = None
    for attempt in range(2):
        args = [*version_flags, *common]
        argument_file.write_text("\n".join('"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"' for arg in args) + "\n", encoding="utf-8")
        command = [*compiler, "@" + str(argument_file)]
        print("+ " + " ".join(command), flush=True)
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        if (result.returncode and attempt == 0 and "release version 21 not supported" in result.stderr
                and compiler_version.startswith("javac 21.")):
            # Some Java 21 runtime images retain jdk.compiler but omit lib/ct.sym.
            # Using that same Java 21 image's platform API is an explicit fallback.
            version_flags = ["--source", "21", "--target", "21"]
            fallback_reason = "Java 21 compiler image lacks --release metadata; using its Java 21 platform API."
            print(fallback_reason, flush=True)
            continue
        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        result.check_returncode()
        break
    return {"compiler": compiler_version, "runtime": version(["java", "-XX:-UsePerfData", "-version"]),
            "version_flags": version_flags, "fallback_reason": fallback_reason}


def source_hash():
    digest = hashlib.sha256()
    for folder in ("cpp", "java", "python", "scripts"):
        for path in sorted((ROOT / folder).rglob("*")):
            if path.is_file() and path.suffix in {".cpp", ".hpp", ".h", ".java", ".py"} and "__pycache__" not in path.parts:
                digest.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--cpp-only", action="store_true")
    only.add_argument("--java-only", action="store_true")
    parser.add_argument("--sanitizers", action="store_true", help="Also compile AddressSanitizer/UndefinedBehaviorSanitizer native targets")
    args = parser.parse_args()
    BUILD.mkdir(exist_ok=True)
    information = {"python": platform.python_version(), "platform": platform.platform(), "source_sha256": source_hash()}
    try:
        if not args.java_only:
            information["cpp"] = build_cpp(args.sanitizers)
        if not args.cpp_only:
            information["java"] = build_java()
        (BUILD / "build-info.json").write_text(json.dumps(information, indent=2) + "\n", encoding="utf-8")
        print("Build complete.", flush=True)
        return 0
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Build failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
