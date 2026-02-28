#!/usr/bin/env python3

import argparse
import difflib
import re
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError as exc:
    raise SystemExit("Python 3.11+ is required (missing stdlib tomllib)") from exc


def load_config(path: Path) -> dict:
    """Load grader configuration from a TOML file into a dict."""
    with path.open("rb") as f:
        return tomllib.load(f)


class ParseSuccessError(Exception):
    pass


class RunnerTimeoutError(Exception):
    """Raised when a single test run exceeds the timeout."""


def parse_success(stdout: str) -> tuple[bool, str]:
    """Parse compiler status from stdout and return (succeeded, body_without_last_line)."""
    parts = stdout.strip().rsplit("\n", 1)
    if len(parts) > 1:
        main_body, last_line = parts
    else:
        main_body, last_line = "", parts[0]
    last_line = last_line.casefold()
    has_success = last_line.count("compilation succeeded")
    has_failure = last_line.count("compilation failed")
    if has_success and has_failure:
        raise ParseSuccessError("Found both success and failure marker on last line")
    if has_success > 1 or has_failure > 1:
        raise ParseSuccessError("Found repeated success/failure markers on last line")
    if has_success == 0 and has_failure == 0:
        raise ParseSuccessError(
            "Could not find 'Compilation succeeded' or 'Compilation failed' on last line"
        )
    return has_success > has_failure, main_body


def run_student(
    student_dir: Path, flags: str, test_file: Path, timeout: int = 60
) -> tuple[bool, str, str]:
    """Run student compiler for one test and return (succeeded, stdout_body, stderr)."""
    try:
        result = subprocess.run(
            [
                "make",
                "--silent",
                "--no-print-directory",
                "-C",
                str(student_dir),
                "run",
                f"FLAGS={flags}",
                f"TEST={test_file.resolve()}",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        parts = [f"Timed out after {timeout}s"]
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        parts.append("-- stdout --")
        parts.append(stdout.strip() if stdout.strip() else "<empty>")
        if stderr.strip():
            parts.append("-- stderr --")
            parts.append(stderr)
        raise RunnerTimeoutError("\n".join(parts)) from exc
    try:
        success, body = parse_success(result.stdout)
    except ParseSuccessError as exc:
        parts = [str(exc)]
        parts.append("-- stdout --")
        if result.stdout.strip():
            parts.append(result.stdout)
        else:
            parts.append("<empty>")
        if result.stderr.strip():
            parts.append("-- stderr --")
            parts.append(result.stderr)
        raise RuntimeError("\n".join(parts)) from exc
    return success, body, result.stderr


def get_homework(config: dict, hw: str | None) -> tuple[str, dict]:
    """Resolve homework key (explicit or current) and return (key, homework_config)."""
    hw_name = hw or config["current"]
    if hw_name not in config:
        raise KeyError(f"Unknown homework '{hw_name}'")
    return hw_name, config[hw_name]


def resolve_parts(homework: dict, selected_part: int | None) -> list[tuple[int, dict]]:
    """Return selected parts as (1-based index, part_config) pairs."""
    parts = homework.get("parts", [])
    if selected_part is None:
        return list(enumerate(parts, start=1))
    if selected_part < 1 or selected_part > len(parts):
        raise IndexError(f"Part {selected_part} is out of range (1..{len(parts)})")
    return [(selected_part, parts[selected_part - 1])]


def count_parts(config: dict, hw: str | None) -> int:
    """Count configured parts for the selected homework."""
    _, homework = get_homework(config, hw)
    return len(homework.get("parts", []))


def check_diff_output(test_file: Path, actual_body: str) -> tuple[bool, str]:
    """Compare test output against <test>.expected without pretty-print normalization."""
    expected_file = Path(str(test_file) + ".expected")
    return check_expected_output(expected_file, actual_body, pprinted=False)


def unpretty(text: str) -> str:
    """Collapse pretty-printed s-expression indentation into single-line spacing."""
    return re.sub(r"\n\s+", " ", text)


def check_expected_output(
    expected_file: Path, actual_body: str, pprinted: bool = False
) -> tuple[bool, str]:
    """Compare actual output with expected file, optionally un-pretty-printing both."""
    if not expected_file.exists():
        return False, f"Missing expected file: {expected_file}"
    expected_text = expected_file.read_text().strip()
    actual_text = actual_body.strip()
    if pprinted:
        expected_text = unpretty(expected_text)
        actual_text = unpretty(actual_text)
    expected = expected_text.splitlines()
    actual = actual_text.splitlines()
    if expected == actual:
        return True, ""
    delta = "\n".join(
        difflib.unified_diff(
            expected,
            actual,
            fromfile=str(expected_file.name),
            tofile="student-output",
            lineterm="",
            n=3,
        )
    )
    return False, delta


def check_opt_mode(
    student_dir: Path,
    flags: str,
    test_path: Path,
    pprinted: bool = False,
    timeout: int = 60,
) -> tuple[bool, str]:
    """Run and verify optimizer tests against .expected and .expected.opt outputs."""
    expected_o0 = Path(str(test_path) + ".expected")
    expected_opt = Path(str(test_path) + ".expected.opt")

    success_o0, body_o0, _ = run_student(student_dir, "-s", test_path, timeout=timeout)
    if not success_o0:
        return False, "Expected acceptance for opt baseline (-s), got rejection"
    ok_o0, msg_o0 = check_expected_output(expected_o0, body_o0, pprinted=pprinted)
    if not ok_o0:
        return False, f"Baseline (-s) mismatch:\n{msg_o0}"

    opt_flags = f"-s {flags}".strip()
    success_opt, body_opt, _ = run_student(student_dir, opt_flags, test_path, timeout=timeout)
    if not success_opt:
        return (
            False,
            f"Expected acceptance for optimized run ({opt_flags}), got rejection",
        )
    ok_opt, msg_opt = check_expected_output(expected_opt, body_opt, pprinted=pprinted)
    if not ok_opt:
        return False, f"Optimized ({opt_flags}) mismatch:\n{msg_opt}"

    return True, ""


def run_accept(student_dir: Path, flags: str, test_path: Path, timeout: int) -> tuple[bool, str, str]:
    """Evaluate one accept-mode test and return (failed, details, stderr)."""
    success, _, stderr = run_student(student_dir, flags, test_path, timeout=timeout)
    if not success:
        return True, "Expected acceptance, got rejection", stderr
    return False, "", stderr


def run_reject(student_dir: Path, flags: str, test_path: Path, timeout: int) -> tuple[bool, str, str]:
    """Evaluate one reject-mode test and return (failed, details, stderr)."""
    success, _, stderr = run_student(student_dir, flags, test_path, timeout=timeout)
    if success:
        return True, "Expected rejection, got acceptance", stderr
    return False, "", stderr


def run_diff(
    student_dir: Path, flags: str, test_path: Path, pprinted: bool, timeout: int
) -> tuple[bool, str, str]:
    """Evaluate one diff-mode test and return (failed, details, stderr)."""
    success, body, stderr = run_student(student_dir, flags, test_path, timeout=timeout)
    if not success:
        return True, "Expected acceptance for diff test, got rejection", stderr
    expected_file = Path(str(test_path) + ".expected")
    ok, diff_msg = check_expected_output(expected_file, body, pprinted=pprinted)
    if not ok:
        return True, diff_msg, stderr
    return False, "", stderr


def run_opt(
    student_dir: Path, flags: str, test_path: Path, pprinted: bool, timeout: int
) -> tuple[bool, str, str]:
    """Evaluate one opt-mode test and return (failed, details, stderr)."""
    ok, details = check_opt_mode(student_dir, flags, test_path, pprinted=pprinted, timeout=timeout)
    if not ok:
        return True, details, ""
    return False, "", ""


def evaluate_test(
    mode: str, student_dir: Path, flags: str, test_path: Path, pprinted: bool, timeout: int
) -> tuple[bool, str, str]:
    """Dispatch one test to the mode-specific evaluator."""
    if mode == "accept":
        return run_accept(student_dir, flags, test_path, timeout)
    if mode == "reject":
        return run_reject(student_dir, flags, test_path, timeout)
    if mode == "diff":
        return run_diff(student_dir, flags, test_path, pprinted, timeout)
    if mode == "opt":
        return run_opt(student_dir, flags, test_path, pprinted, timeout)
    return True, f"Unknown mode '{mode}'", ""


def run_tests(
    config: dict,
    tests_root: Path,
    student_dir: Path,
    hw: str | None,
    selected_part: int | None,
    log_path: Path | None,
    timeout: int,
) -> int:
    """Run tests for selected homework/parts and return shell-style exit code."""
    hw_name, homework = get_homework(config, hw)
    hw_flags = homework.get("flags", "")
    part_entries = resolve_parts(homework, selected_part)

    total = 0
    failures = 0
    buffered_logs: list[str] = []
    log_file = None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = log_path.open("w", encoding="utf-8")

    def write_log(text: str) -> None:
        """Record diagnostic text in memory and optionally write it to the log file."""
        buffered_logs.append(text if text.endswith("\n") else text + "\n")
        if log_file is not None:
            log_file.write(text)
            if not text.endswith("\n"):
                log_file.write("\n")

    def log_test_failure(
        part_idx: int, test_name: str, details: str, stderr: str
    ) -> None:
        """Write a single failed test block to the log sink."""
        if "\n" in details:
            write_log(f"[part {part_idx}] {test_name}:")
            write_log(details)
        else:
            write_log(f"[part {part_idx}] {test_name}: {details}")
        if stderr.strip():
            write_log("-- stderr --")
            write_log(stderr)
        write_log("")

    for idx, part in part_entries:
        part_dir = tests_root / part["path"]
        mode = part["mode"]
        flags = part.get("flags", hw_flags)
        pprinted = bool(part.get("pprinted", False))

        print(f"Homework {hw_name} part {idx} ", end="", flush=True)
        if not part_dir.exists():
            print("X")
            write_log(f"[part {idx}] Missing directory: {part_dir}")
            failures += 1
            continue

        tests = sorted(part_dir.glob("*.jpl"))
        if not tests:
            print("X")
            write_log(f"[part {idx}] No .jpl tests found in: {part_dir}")
            failures += 1
            continue

        for test_path in tests:
            total += 1
            try:
                test_failed, details, stderr = evaluate_test(
                    mode=mode,
                    student_dir=student_dir,
                    flags=flags,
                    test_path=test_path,
                    pprinted=pprinted,
                    timeout=timeout,
                )
            except RunnerTimeoutError as exc:
                print("T", end="", flush=True)
                failures += 1
                write_log(f"[part {idx}] {test_path.name}: timeout")
                write_log(str(exc))
                write_log("")
                continue
            except Exception as exc:
                print("X", end="", flush=True)
                failures += 1
                write_log(f"[part {idx}] {test_path.name}: runner error")
                write_log(str(exc))
                write_log("")
                continue

            if test_failed:
                failures += 1
                print("F", end="", flush=True)
                log_test_failure(idx, test_path.name, details, stderr)
            else:
                print(".", end="", flush=True)

        print()

    passed = total - failures
    if log_file is None and buffered_logs:
        print("=== Detailed Failures ===")
        for entry in buffered_logs:
            print(entry, end="")
    print(f"Passed {passed}/{total} tests")
    if log_file is not None:
        log_file.close()
    return 0 if failures == 0 else 1


def main() -> int:
    """Parse CLI arguments and execute the selected grader subcommand."""
    default_config = Path(__file__).resolve().parent / "homeworks.toml"
    default_tests_root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Load grader TOML config")
    sub = parser.add_subparsers(dest="command", required=True)

    count_cmd = sub.add_parser("count", help="Print number of parts in a homework")
    count_cmd.add_argument("--hw", default=None, help="Homework key (default: current)")

    test_cmd = sub.add_parser("test", help="Run tests for a homework/part")
    test_cmd.add_argument(
        "--dir",
        required=True,
        help="Student compiler directory (contains Makefile run target)",
    )
    test_cmd.add_argument("--hw", default=None, help="Homework key (default: current)")
    test_cmd.add_argument(
        "--part", type=int, default=None, help="Part number (1-based)"
    )
    test_cmd.add_argument(
        "--tests-root",
        default=str(default_tests_root),
        help="Root containing homework test folders",
    )
    test_cmd.add_argument(
        "--log",
        default=None,
        help="Write detailed test failure logs to a file",
    )
    test_cmd.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="Per-test timeout in seconds (default: 60)",
    )

    parser.add_argument(
        "--config",
        default=str(default_config),
        help="Path to TOML config (default: homeworks.toml next to grader.py)",
    )
    args = parser.parse_args()

    config = load_config(Path(args.config))
    if args.command == "count":
        print(count_parts(config, args.hw))
        return 0
    if args.command == "test":
        return run_tests(
            config=config,
            tests_root=Path(args.tests_root),
            student_dir=Path(args.dir),
            hw=args.hw,
            selected_part=args.part,
            log_path=Path(args.log) if args.log else None,
            timeout=args.timeout,
        )
    print(f"Unknown command: {args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
