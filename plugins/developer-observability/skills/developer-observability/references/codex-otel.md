# Codex OTEL usage capture

Codex exports `turn.token_usage` over OTLP when `metrics_exporter` is set ([otel README](https://github.com/openai/codex/blob/main/codex-rs/otel/README.md); `exporter` alone is not enough). Install/`ensure-codex-otel` merges `[otel]` into `~/.codex/config.toml` with `log_user_prompt=false` and agent responses off, pointing both log and metrics exporters at the loopback receiver (`127.0.0.1:7438`). The receiver records labeled `task_usage` rows keyed by conversation id and drops prompt/response content attributes.
