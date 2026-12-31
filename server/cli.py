"""Interactive interface for the read-only query pipeline."""

import argparse
from collections import deque
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
import json
from pathlib import Path
import re

from pydantic import ValidationError

from server.config.settings import AppSettings, ReaderSettings
from server.core.query_pipeline import PipelineResult, QueryPipeline, create_query_pipeline
from server.database.executor import ExecutionResult


_COMMANDS = "/history | /followup <question> | /cancel | /exit"


def _safe_cell(value: object) -> str:
    if value is None:
        return "NULL"
    text = str(value)
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _sql_summary(execution: ExecutionResult) -> tuple[str, str]:
    parameters = ["<redacted>"] * (len(execution.payload.parameters) - 1)
    parameters.append(str(execution.payload.row_limit))
    return execution.payload.sql, f"Bound values: ({', '.join(parameters)})"


def _usage_summary(result: PipelineResult) -> dict[str, int]:
    totals = []
    for usage in result.usage:
        if usage.total_tokens is not None:
            totals.append(usage.total_tokens)
        elif usage.input_tokens is not None and usage.output_tokens is not None:
            totals.append(usage.input_tokens + usage.output_tokens)
    return {"reported_tokens": sum(totals), "calls_reporting_tokens": len(totals)}


def _audit(path: Path, result: PipelineResult, model: str) -> None:
    execution = result.execution
    record = {
        "at": datetime.now(UTC).isoformat(),
        "status": result.status,
        "code": result.code,
        "model": model if re.fullmatch(r"[A-Za-z0-9_./:-]{1,120}", model) else "redacted",
        "model_calls": result.model_calls,
        "schema_expansions": result.schema_expansions,
        "model_usage": [
            {"stage": stage, **usage.model_dump(exclude_none=True)}
            for stage, usage in zip(result.model_stages, result.usage)
        ],
        "corrections": result.corrections,
        "actions": [event.action for event in result.events],
        "rows": len(execution.rows) if execution else None,
        "elapsed_ms": round(execution.elapsed_ms, 1) if execution else None,
        "stage_ms": dict(result.stage_ms),
        "limit_reached": execution.limit_reached if execution else None,
        **_usage_summary(result),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as logfile:
        logfile.write(json.dumps(record, separators=(",", ":")) + "\n")


def run_cli(
    pipeline: QueryPipeline, *, model: str, audit_path: Path,
    read: Callable[[str], str] = input, write: Callable[[str], None] = print,
) -> None:
    history: deque[tuple[str, str]] = deque(maxlen=20)
    pending = False
    write(f"tts-agent | {_COMMANDS}")
    while True:
        try:
            text = read("Clarification> " if pending else "Ask> ").strip()
            if not text:
                continue
            command, _, argument = text.partition(" ")
            if command == "/exit" and not argument:
                break
            if command == "/cancel" and not argument:
                pipeline.cancel_pending()
                pending = False
                write("Current question cancelled.")
                continue
            if command == "/history" and not argument:
                if not history:
                    write("No queries executed in this session.")
                for index, (sql, bindings) in enumerate(history, 1):
                    write(f"{index}. {sql}\n{bindings}")
                continue
            follow_up = command == "/followup" and bool(argument.strip()) and not pending
            if text.startswith("/") and not follow_up:
                write("Answer the clarification or use /cancel." if pending and command == "/followup" else _COMMANDS)
                continue
            result = pipeline.submit(argument if follow_up else text, follow_up=follow_up)
        except EOFError:
            break
        except KeyboardInterrupt:
            pipeline.cancel_pending()
            pending = False
            write("Current question cancelled. Use /exit to quit.")
            continue
        except ValueError as error:
            write(_safe_cell(error))
            continue

        pending = pipeline.awaiting_clarification
        for event in result.events:
            if event.action == "correct":
                write(f"Correction. {_safe_cell(event.detail)}")
        write(f"{result.status.capitalize()}. {_safe_cell(result.message)}")
        summary = _usage_summary(result)
        tokens = summary["reported_tokens"]
        coverage = summary["calls_reporting_tokens"]
        if result.model_calls:
            token_display = tokens if coverage else "unavailable"
            write(
                f"Model calls: {result.model_calls} | Corrections: {result.corrections} | "
                f"Tokens reported: {token_display} ({coverage}/{result.model_calls} calls)"
            )
        if result.execution:
            execution = result.execution
            sql, bindings = _sql_summary(execution)
            history.append((sql, bindings))
            write(f"Executed SQL:\n{sql}\n{bindings}")
            write(" | ".join(map(_safe_cell, execution.columns)))
            for row in execution.rows:
                write(" | ".join(map(_safe_cell, row)))
            write(f"Rows: {len(execution.rows)} | MySQL: {execution.elapsed_ms:.1f} ms")
            if execution.limit_reached:
                write("Row limit reached. Additional rows may exist.")
        try:
            _audit(audit_path, result, model)
        except OSError:
            write("Could not append the audit record. Check the audit log path.")
    pipeline.cancel_pending()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ask read-only questions about MySQL.")
    parser.add_argument("--audit-log", type=Path, default=Path("logs/query-audit.jsonl"))
    args = parser.parse_args(argv)
    try:
        settings = AppSettings.from_env()
        reader = ReaderSettings.from_env()
    except ValidationError as error:
        print("Check your .env settings:")
        for item in error.errors(include_input=False, include_context=False, include_url=False):
            print(f"- {'.'.join(map(str, item['loc'])) or 'settings'}: {item['msg']}")
        return 1
    run_cli(create_query_pipeline(settings, reader), model=settings.llm_model or settings.llm_provider, audit_path=args.audit_log)
    return 0
