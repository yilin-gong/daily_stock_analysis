"""Enable Codex CLI usage telemetry in the pinned DSA runtime."""

import sys
from pathlib import Path


EXTRACT_TURN_USAGE = '''\
def _extract_codex_turn_usage(stdout: str) -> Dict[str, Any]:
    """Read one completed, ephemeral Codex turn's aggregate counters."""
    completed_usage = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type") != "turn.completed":
            continue
        if completed_usage is not None or not isinstance(event.get("usage"), dict):
            return {}
        completed_usage = event["usage"]

    if completed_usage is None:
        return {}

    input_tokens = completed_usage.get("input_tokens")
    output_tokens = completed_usage.get("output_tokens")
    if type(input_tokens) is not int or type(output_tokens) is not int:
        return {}
    # Codex emits four zero counters when the provider supplies no usage.
    if input_tokens < 0 or output_tokens < 0 or input_tokens + output_tokens == 0:
        return {}

    return {
        "usage_available": True,
        "usage_source": "codex_cli_json",
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


'''


def replace_checked(source: str, original: str, replacement: str, count: int = 1) -> str:
    if source.count(original) != count:
        raise ValueError(f"The pinned DSA Codex CLI backend has changed near {original.splitlines()[0]!r}")
    return source.replace(original, replacement, count)


def patch(source: str) -> str:
    source = replace_checked(source, "import json\n", "import json\nimport math\n")
    source = replace_checked(
        source,
        '        "--ephemeral",\n        "-",',
        '        "--ephemeral",\n        "--json",\n        "-",',
    )
    source = replace_checked(
        source,
        '        "--ephemeral",\n        "--output-last-message",',
        '        "--ephemeral",\n        "--json",\n        "--output-last-message",',
    )
    backend_class = "class LocalCliGenerationBackend(GenerationBackend):\n"
    source = replace_checked(source, backend_class, EXTRACT_TURN_USAGE + backend_class)
    initialize_output = '        stdout = ""\n        stderr = ""\n'
    source = replace_checked(
        source,
        initialize_output,
        '''\
        capture_codex_usage = self._preset.preset_id == CODEX_CLI_BACKEND_ID and "--json" in argv
        codex_json_stdout = ""
''' + initialize_output,
    )
    stdout_path = '                    stdout_path = cwd_path / "stdout.txt"\n'
    source = replace_checked(
        source,
        stdout_path,
        stdout_path + '''\
                    # Codex's event stream may include report content or reasoning summaries.
                    stdout_preview_path = None if capture_codex_usage else stdout_path
''',
    )
    source = replace_checked(
        source,
        "_preview_diagnostics_from_files(stdout_path, stderr_path)",
        "_preview_diagnostics_from_files(stdout_preview_path, stderr_path)",
        count=6,
    )
    source = replace_checked(
        source,
        '''\
def _preview_diagnostics_from_files(stdout_path: Path, stderr_path: Path) -> Dict[str, str]:
    return _preview_diagnostics(
        _read_text_file(stdout_path, limit_bytes=_PREVIEW_LIMIT * 4),
''',
        '''\
def _preview_diagnostics_from_files(stdout_path: Optional[Path], stderr_path: Path) -> Dict[str, str]:
    return _preview_diagnostics(
        _read_text_file(stdout_path, limit_bytes=_PREVIEW_LIMIT * 4) if stdout_path is not None else "",
''',
    )
    before_last_message = '''\
                    if last_message_path is not None:
                        diagnostics["output_source"] = "output_last_message"
'''
    source = replace_checked(
        source,
        before_last_message,
        '''\
                    if capture_codex_usage:
                        codex_json_stdout, stdout = stdout, ""
''' + before_last_message,
    )
    source = replace_checked(
        source,
        '''\
                            raise self._non_zero_exit_error(
                                process.returncode,
                                stdout,
                                stderr,
                                diagnostics,
                            )

                        try:
                            final_output_bytes''',
        '''\
                            raise self._non_zero_exit_error(
                                process.returncode,
                                codex_json_stdout if capture_codex_usage else stdout,
                                stderr,
                                diagnostics,
                            )

                        try:
                            final_output_bytes''',
    )
    source = replace_checked(
        source,
        '''\
                        stdio_output_bytes = _text_size_bytes(diagnostic_stdout) + _text_size_bytes(
                            stderr
                        )
''',
        '''\
                        # Keep the hidden JSONL bytes in the combined output budget.
                        if not capture_codex_usage:
                            stdio_output_bytes = _text_size_bytes(diagnostic_stdout) + _text_size_bytes(
                                stderr
                            )
''',
    )
    source = replace_checked(
        source,
        "        with _local_cli_concurrency_slot(concurrency_limit):\n",
        '''\
        request_deadline = (audit_context or {}).get("local_cli_deadline_monotonic")
        if not isinstance(request_deadline, (int, float)) or not math.isfinite(request_deadline):
            request_deadline = None

        def deadline_error(reason: str) -> GenerationError:
            return self._error(
                GenerationErrorCode.TIMEOUT,
                stage="execution",
                retryable=True,
                fallbackable=True,
                details={**diagnostics, "reason": reason},
            )

        with ExitStack() as slot:
            try:
                slot.enter_context(_local_cli_concurrency_slot(concurrency_limit, deadline=request_deadline))
            except TimeoutError as exc:
                raise deadline_error("concurrency_slot_deadline") from exc
''',
    )
    source = replace_checked(
        source,
        "                        process = subprocess.Popen(\n",
        '''\
                        if request_deadline is not None and time.monotonic() >= request_deadline:
                            raise deadline_error("deadline_before_launch")
                        process = subprocess.Popen(
''',
    )
    source = replace_checked(
        source,
        '''\
                        deadline = time.monotonic() + timeout_seconds
                        while True:
''',
        '''\
                        deadline = time.monotonic() + timeout_seconds
                        if request_deadline is not None:
                            deadline = min(deadline, request_deadline)
                        while True:
''',
    )
    source = replace_checked(
        source,
        '''\
                            if process.poll() is not None:
                                break
                            if time.monotonic() >= deadline:
''',
        '''\
                            if process.poll() is not None and (
                                request_deadline is None or time.monotonic() < request_deadline
                            ):
                                break
                            if time.monotonic() >= deadline:
''',
    )
    source = replace_checked(
        source,
        '''\
def _local_cli_concurrency_slot(limit: int):
    global _CONCURRENCY_ACTIVE
    normalized_limit = max(1, int(limit or 1))
    with _CONCURRENCY_CONDITION:
        _CONCURRENCY_CONDITION.wait_for(lambda: _CONCURRENCY_ACTIVE < normalized_limit)
''',
        '''\
def _local_cli_concurrency_slot(limit: int, *, deadline: Optional[float] = None):
    global _CONCURRENCY_ACTIVE
    normalized_limit = max(1, int(limit or 1))
    with _CONCURRENCY_CONDITION:
        wait_timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
        available = _CONCURRENCY_CONDITION.wait_for(
            lambda: _CONCURRENCY_ACTIVE < normalized_limit, timeout=wait_timeout,
        )
        if not available or (deadline is not None and time.monotonic() >= deadline):
            raise TimeoutError("Local CLI slot deadline expired")
''',
    )
    source = replace_checked(
        source,
        '''\
                "usage_source": "unavailable",
                "backend": self._preset.preset_id,
            },
            raw=None,
''',
        '''\
                "usage_source": "unavailable",
                "backend": self._preset.preset_id,
                **_extract_codex_turn_usage(codex_json_stdout),
            },
            raw=None,
''',
    )
    return source


if __name__ == "__main__":
    source_path, target_path = map(Path, sys.argv[1:])
    patched = patch(source_path.read_text(encoding="utf-8"))
    compile(patched, str(target_path), "exec")
    target_path.write_text(patched, encoding="utf-8")
