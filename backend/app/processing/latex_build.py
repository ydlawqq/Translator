"""LaTeX compilation in an isolated temp copy of the source tree.

Primary driver is latexmk; when latexmk is missing or non-functional (some
minimal TeX/perl installs), falls back to direct pdflatex passes with the
same security flags.

Security (instruction.md section 13): -no-shell-escape is mandatory, the
document is never compiled in its original location, timeouts kill the whole
process group, and output size is capped.
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_OUTPUT_PDF = 200 * 1024 * 1024  # 200 MB
LOG_EXCERPT_LINES = 40
PDFLATEX_PASSES = 2  # second pass resolves cross-references


class LatexBuildError(Exception):
    """LaTeX compilation failed; carries a log excerpt for diagnostics."""

    def __init__(self, message: str, log_excerpt: str = "") -> None:
        super().__init__(message)
        self.log_excerpt = log_excerpt


def compile_pdf(tex_dir: Path, main_tex: Path, timeout: int = 180) -> bytes:
    """Compile `main_tex` (inside `tex_dir`) into PDF bytes.

    Works on an isolated copy of `tex_dir` in a temp directory; the original
    tree is never modified. `timeout` applies per compiler invocation.
    Raises LatexBuildError on failure or timeout.
    """
    with tempfile.TemporaryDirectory(prefix="transtalor-build-") as tmp:
        work = Path(tmp) / "src"
        shutil.copytree(tex_dir, work, symlinks=False)
        build_main = work / main_tex.relative_to(tex_dir)
        if not build_main.exists():
            raise LatexBuildError(f"Main TeX file not found in build copy: {build_main.name}")

        # TeX engines use the basename as jobname and write outputs to the
        # process CWD (= work), regardless of the input file's subdirectory.
        jobname = build_main.stem
        pdf_path = work / f"{jobname}.pdf"
        log_path = work / f"{jobname}.log"
        attempts: list[tuple[str, tuple[int, str]]] = []
        build_relative = build_main.relative_to(work).as_posix()

        latexmk = shutil.which("latexmk")
        if latexmk:
            pdf_path.unlink(missing_ok=True)
            result = _run_compiler(
                [
                    latexmk, "-pdf",
                    "-interaction=nonstopmode",
                    "-halt-on-error",
                    "-no-shell-escape",
                    build_relative,
                ],
                work,
                timeout,
                log_path,
            )
            if result[0] and pdf_path.exists():
                return _validated_pdf(pdf_path)
            attempts.append(("latexmk", result[1]))

        pdflatex = shutil.which("pdflatex")
        if pdflatex:
            for pass_index in range(PDFLATEX_PASSES):
                pdf_path.unlink(missing_ok=True)
                result = _run_compiler(
                    [
                        pdflatex,
                        "-interaction=nonstopmode",
                        "-halt-on-error",
                        "-no-shell-escape",
                        build_relative,
                    ],
                    work,
                    timeout,
                    log_path,
                )
                if not result[0]:
                    attempts.append((f"pdflatex pass {pass_index + 1}", result[1]))
                    break
                if pass_index == PDFLATEX_PASSES - 1:
                    if pdf_path.exists():
                        return _validated_pdf(pdf_path)
                    attempts.append(("pdflatex", (0, "No PDF produced")))

        if not attempts:
            raise LatexBuildError("No LaTeX compiler available (latexmk/pdflatex)")
        detail = "; ".join(f"{name} exit {code}" for name, (code, _) in attempts)
        raise LatexBuildError(
            f"LaTeX compilation failed ({detail})", attempts[-1][1][1]
        )


def _validated_pdf(pdf_path: Path) -> bytes:
    size = pdf_path.stat().st_size
    if size > MAX_OUTPUT_PDF:
        raise LatexBuildError(
            f"Compiled PDF exceeds the {MAX_OUTPUT_PDF // (1024 * 1024)} MB limit"
        )
    pdf = pdf_path.read_bytes()
    logger.info("Compiled %s -> %d bytes PDF", pdf_path.name, len(pdf))
    return pdf


def _run_compiler(
    cmd: list[str], work: Path, timeout: int, log_path: Path
) -> tuple[bool, tuple[int, str]]:
    """Run one compiler invocation; returns (success, (exit_code, log_excerpt)).

    Timeout kills the whole process group (TeX engines spawn helpers).
    """
    try:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            cmd,
            cwd=work,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # own process group for a clean kill
        )
    except OSError as exc:
        return False, (-1, f"Failed to start {cmd[0]}: {exc}")

    timed_out = False
    try:
        proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_group(proc)

    log_excerpt = _read_log(log_path)
    if timed_out:
        return False, (-1, f"Compilation timed out after {timeout}s\n{log_excerpt}")
    return proc.returncode == 0, (proc.returncode, log_excerpt)


def _kill_process_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # pragma: no cover
        proc.kill()
    try:
        proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover
        logger.error("Compiler process %s refused to die", proc.pid)


def _read_log(log_path: Path) -> str:
    """Last ~40 lines of the .log, with overfull-box noise dropped."""
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    interesting = [
        line for line in lines
        if not line.startswith(("Overfull", "Underfull", "Package Info"))
    ]
    excerpt = interesting if len(interesting) >= 10 else lines
    return "\n".join(excerpt[-LOG_EXCERPT_LINES:])
