"""Owner CLI dispatch and serve entrypoint."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from typing import Any

from context_ledger.contracts import LedgerError, canonical_json, fail_dict, ok
from context_ledger.store import (
    Store,
    bind_ledger,
    load_binding,
    cli_quote,
    doctor_command,
    init_ledger,
    restore_backup_remediation,
    write_location,
)


def _print(payload: dict[str, Any], *, stream=None) -> int:
    target = stream or sys.stderr
    if payload.get("ok") is False:
        target.write(canonical_json(payload) + "\n")
        return 2
    target.write(canonical_json(payload) + "\n")
    return 0


def _flag(args: list[str], name: str) -> bool:
    return name in args


def _opt(args: list[str], name: str) -> str | None:
    if name not in args:
        return None
    i = args.index(name)
    if i + 1 >= len(args):
        raise LedgerError("INVALID_ARGUMENT", message=f"{name} requires a value")
    return args[i + 1]


def _req(args: list[str], name: str) -> str:
    value = _opt(args, name)
    if value is None:
        raise LedgerError("INVALID_ARGUMENT", message=f"missing {name}")
    return value


def _bound_repair(message: str | None, plugin_data: Path) -> str:
    doctor = doctor_command(plugin_data)
    text = message or ""
    if text.endswith(" must be owner-only mode 0600"):
        path = text.removesuffix(" must be owner-only mode 0600")
        return f"chmod 600 {cli_quote(path)} && {doctor}"
    if text.endswith(" must be owner-only mode 0700"):
        path = text.removesuffix(" must be owner-only mode 0700")
        return f"chmod 700 {cli_quote(path)} && {doctor}"
    if text.endswith(" must not be a symlink"):
        path = Path(text.removesuffix(" must not be a symlink"))
        link = cli_quote(path)
        try:
            target = path.resolve(strict=True)
        except (OSError, RuntimeError):
            target = None
        if target is not None and target.is_file():
            source = cli_quote(target)
            return (
                f"test -L {link} && test -f {source} && rm {link} && cp {source} {link} "
                f"&& chmod 600 {link} && {doctor}"
            )
        backup = cli_quote(str(path) + ".bak")
        return (
            f"test -L {link} && test -f {backup} && test ! -L {backup} && rm {link} "
            f"&& {restore_backup_remediation(path, plugin_data)}"
        )
    if text.endswith(" is missing"):
        return restore_backup_remediation(text.removesuffix(" is missing"), plugin_data, directory=True)
    if text.startswith("ledger unreachable at "):
        return restore_backup_remediation(text.split("ledger unreachable at ", 1)[1], plugin_data)
    return f"repair the ledger files named in the error, then {doctor}"


def _doctor_unavailable(exc: LedgerError, plugin_data: Path) -> LedgerError:
    if exc.code == "CORRUPT_LEDGER":
        details = dict(exc.details)
        details.setdefault("reason", "ledger_corrupt")
        details.setdefault("check", "ledger.open")
        details.setdefault("runtime", {"python": sys.executable, "python_version": ".".join(map(str, sys.version_info[:3]))})
        db = plugin_data / "ledger" / "ledger.sqlite3"
        try:
            db = Path(load_binding(plugin_data)["ledger_dir"]) / "ledger.sqlite3"
        except (OSError, RuntimeError, UnicodeError, ValueError, LedgerError):
            pass
        details.setdefault("remediation", restore_backup_remediation(db, plugin_data))
        return LedgerError(exc.code, retryable=False, message=exc.message, details=details)
    if exc.code != "UNAVAILABLE":
        return exc
    details = dict(exc.details)
    details.setdefault("reason", "ledger_unopenable")
    details.setdefault("check", "ledger.open")
    details.setdefault("runtime", {"python": sys.executable, "python_version": ".".join(map(str, sys.version_info[:3]))})
    details.setdefault("remediation", _bound_repair(exc.message, plugin_data))
    return LedgerError(exc.code, retryable=False, message=exc.message, details=details)


_FS_ERRORS = (OSError, RuntimeError, UnicodeError, ValueError, sqlite3.Error)


def _filesystem_unavailable(plugin_data: Path) -> LedgerError:
    return LedgerError(
        "UNAVAILABLE",
        retryable=False,
        message="ledger filesystem state cannot be read",
        details={
            "reason": "filesystem_unreadable",
            "check": "fs.state",
            "runtime": {"python": sys.executable, "python_version": ".".join(map(str, sys.version_info[:3]))},
            "remediation": doctor_command(plugin_data),
        },
    )


def dispatch(plugin_data: Path, command: str, args: list[str]) -> int:
    try:
        return _dispatch_checked(plugin_data, command, args)
    except _FS_ERRORS:
        if command in {"serve", "serve-http"}:
            sys.stderr.write('{"ok":false,"error":{"code":"UNAVAILABLE","retryable":false}}\n')
            return 2
        return _print(fail_dict(_filesystem_unavailable(plugin_data)))


def _dispatch_checked(plugin_data: Path, command: str, args: list[str]) -> int:
    try:
        return _dispatch(plugin_data, command, args)
    except LedgerError as exc:
        if command == "serve":
            sys.stderr.write('{"ok":false,"error":{"code":"UNAVAILABLE","retryable":false}}\n')
            return 2
        if command in {"init", "doctor"}:
            exc = _doctor_unavailable(exc, plugin_data)
        return _print(fail_dict(exc))


def _dispatch(plugin_data: Path, command: str, args: list[str]) -> int:
    if command == "init":
        ledger_dir = _opt(args, "--ledger-dir")
        binding = init_ledger(
            plugin_data,
            Path(ledger_dir) if ledger_dir else None,
            _req(args, "--scope"),
            _req(args, "--actor"),
        )
        return _print(ok(binding))
    if command == "bind":
        binding = bind_ledger(
            plugin_data,
            Path(_req(args, "--ledger-dir")),
            _req(args, "--ledger-id"),
            _req(args, "--scope"),
            _req(args, "--actor"),
            replace=_flag(args, "--replace-binding"),
        )
        return _print(ok(binding))
    if command == "serve":
        from context_ledger.server import serve

        return serve(plugin_data)
    if command == "serve-http":
        from context_ledger.http_server import serve_http

        return serve_http(plugin_data, args)
    store = Store(plugin_data, actor_channel="owner_cli")
    if command == "doctor":
        from context_ledger.cursor_dest import cursor_dest_failure

        failure = cursor_dest_failure()
        if failure is not None:
            return _print(failure)
        result = store.doctor()
        write_location(plugin_data, store.binding)
        return _print(ok(result))
    if command == "scope-add":
        return _print(ok(store.scope_add(_req(args, "--scope"))))
    if command == "export":
        return _print(
            ok(
                store.export(
                    Path(_req(args, "--output")),
                    include_local_only=_flag(args, "--include-local-only"),
                )
            )
        )
    if command == "import":
        return _print(
            ok(
                store.import_file(
                    Path(_req(args, "--input")),
                    _req(args, "--source-ledger"),
                    _req(args, "--source-scope"),
                    include_local_only=_flag(args, "--include-local-only"),
                )
            )
        )
    if command == "attest":
        return _print(
            ok(
                store.attest(
                    _req(args, "--decision"),
                    int(_req(args, "--expected-revision")),
                    _req(args, "--request-id"),
                    _req(args, "--authority-ref"),
                    _req(args, "--reason"),
                )
            )
        )
    if command == "purge":
        return _print(
            ok(
                store.purge(
                    _req(args, "--decision"),
                    int(_req(args, "--expected-revision")),
                    _req(args, "--confirm-ledger"),
                )
            )
        )
    if command == "rebuild":
        return _print(ok(store.rebuild()))
    if command == "migrate":
        return _print(ok(store.migrate()))
    if command == "maintain":
        from context_ledger.maintain import maintain

        return _print(ok(maintain(store, apply=_opt(args, "--apply") is not None, plan=_opt(args, "--apply"))))
    if command == "resume-maintenance":
        return _print(ok(store.resume_maintenance(_req(args, "--confirm-ledger"))))
    raise LedgerError("INVALID_ARGUMENT")


def main() -> int:
    from context_ledger.contracts import LedgerError as Err

    argv = sys.argv[1:]
    if not argv or argv[0] in {"-h", "--help"}:
        sys.stderr.write(
            "usage: python -m context_ledger --data DIR "
            "init|bind|serve|serve-http|doctor|export|import|attest|purge|rebuild|migrate|maintain|"
            "resume-maintenance|scope-add|ensure-global-triggers ...\n"
            "init requires --scope SCOPE --actor ACTOR. doctor reports ledger health.\n"
        )
        return 0
    data = None
    rest = argv
    if rest[0] == "--data":
        if len(rest) < 3:
            return _print(fail_dict(Err("INVALID_ARGUMENT", message="--data requires a directory")))
        data = Path(rest[1])
        rest = rest[2:]
    if data is None or not rest:
        return _print(fail_dict(Err("INVALID_ARGUMENT", message="--data DIR and a command are required")))
    return dispatch(data, rest[0], rest[1:])


if __name__ == "__main__":
    sys.exit(main())
