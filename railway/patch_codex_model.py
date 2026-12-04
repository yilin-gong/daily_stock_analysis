"""Pin the model requested by every Codex CLI generation preset."""

import argparse
from pathlib import Path


def replace_checked(source: str, original: str, replacement: str) -> str:
    if source.count(original) != 1:
        raise ValueError(f"The pinned Codex model integration changed near {original.splitlines()[0]!r}")
    return source.replace(original, replacement, 1)


def patch(source: str) -> str:
    source = replace_checked(
        source,
        "DEFAULT_LOCAL_CLI_TIMEOUT_SECONDS = 300\n",
        'DEFAULT_DSA_CODEX_MODEL = "gpt-6.2-sol"\n'
        "DEFAULT_LOCAL_CLI_TIMEOUT_SECONDS = 300\n",
    )
    source = replace_checked(
        source,
        "        executable, argv, executable_summary = self._resolve_command()\n",
        """\
        executable, argv, executable_summary = self._resolve_command()
        requested_model = (
            argv[argv.index("--model") + 1]
            if self._preset.preset_id == CODEX_CLI_BACKEND_ID
            else None
        )
""",
    )
    source = replace_checked(
        source,
        '            "concurrency_limit": concurrency_limit,\n        }\n',
        """\
            "concurrency_limit": concurrency_limit,
        }
        if requested_model is not None:
            diagnostics["requested_model"] = requested_model
""",
    )
    source = replace_checked(
        source,
        "            model=self._preset.preset_id,\n",
        "            model=requested_model or self._preset.preset_id,\n",
    )
    source = replace_checked(
        source,
        "        tokens = [self._preset.executable, *self._preset.argv]\n",
        """\
        argv = list(self._preset.argv)
        if self._preset.preset_id == CODEX_CLI_BACKEND_ID:
            model = os.getenv("DSA_CODEX_MODEL", "").strip() or DEFAULT_DSA_CODEX_MODEL
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model):
                raise self._error(
                    GenerationErrorCode.UNSAFE_CONFIG,
                    stage="configuration",
                    retryable=False,
                    fallbackable=False,
                    details={"reason": "unsafe_codex_model", "field": "DSA_CODEX_MODEL"},
                )
            insert_at = len(argv) - 1 if argv and argv[-1] == "-" else len(argv)
            argv[insert_at:insert_at] = ["--model", model]
        tokens = [self._preset.executable, *argv]
""",
    )
    return replace_checked(
        source,
        "        return resolved, list(self._preset.argv), _executable_summary(resolved)\n",
        "        return resolved, argv, _executable_summary(resolved)\n",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    patched = patch(args.source.read_text(encoding="utf-8"))
    compile(patched, str(args.output), "exec")
    args.output.write_text(patched, encoding="utf-8")


if __name__ == "__main__":
    main()
