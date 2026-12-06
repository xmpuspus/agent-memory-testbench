"""Tests for memory_arena.cli."""

from __future__ import annotations

import json
import re

from typer.testing import CliRunner

from memory_arena.cli import app

runner = CliRunner()


class TestCLIHelp:
    def test_root_help(self):
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "memory-arena" in result.output

    def test_root_help_uses_public_display_name(self):
        result = runner.invoke(app, ["--help"])

        assert result.exit_code == 0
        assert "Agent Memory Testbench (formerly Memory Arena)" in result.output

    def test_init_corpus_help(self):
        result = runner.invoke(app, ["init-corpus", "--help"])
        assert result.exit_code == 0
        assert "corpus" in result.output.lower()

    def test_benchmark_help(self):
        result = runner.invoke(app, ["benchmark", "--help"])
        assert result.exit_code == 0
        assert "preflight" in result.output

    def test_recall_lab_help(self):
        result = runner.invoke(app, ["recall-lab", "--help"])
        assert result.exit_code == 0

    def test_health_help(self):
        result = runner.invoke(app, ["health", "--help"])
        assert result.exit_code == 0


class TestRegisteredCommands:
    """A helper placed between a decorator and its function steals the command.

    That happened to `demo`, and the whole suite stayed green while the one
    command the README tells a reader to run was gone.
    """

    EXPECTED = {
        "arena",
        "benchmark",
        "build-memory",
        "demo",
        "download-longmemeval",
        "health",
        "ingest-sessions",
        "init-corpus",
        "recall-lab",
        "replay",
        "report",
        "serve",
    }

    def test_every_documented_command_is_registered(self):
        registered = {
            (c.name or c.callback.__name__).replace("_", "-") for c in app.registered_commands
        }

        assert self.EXPECTED <= registered

    def test_no_private_helper_is_registered_as_a_command(self):
        registered = {
            (c.name or c.callback.__name__).replace("_", "-") for c in app.registered_commands
        }

        assert [n for n in registered if n.startswith("_")] == []

    def test_demo_runs_and_reports_its_own_help(self):
        result = CliRunner().invoke(app, ["demo", "--help"])
        # Rich colours each option on a CI terminal and not on a plain one, so
        # `--port` arrives split by escape codes. Strip them before matching.
        plain = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)

        assert result.exit_code == 0
        assert "--port" in plain


class TestDemoBanner:
    def test_the_banner_names_the_snapshot_and_the_keyless_promise(self):
        """The demo start line is the recording's first and last beat."""
        from memory_arena.cli import _demo_banner_lines

        joined = " ".join(_demo_banner_lines(8000))

        assert "http://127.0.0.1:8000/" in joined
        assert "v0.1.8-bundled-historical" in joined
        assert "Inspect the evidence locally. No API key. No Docker." in joined


class TestInitCorpus:
    def test_creates_directory(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(app, ["init-corpus", "test-corpus"])
        assert result.exit_code == 0
        assert (tmp_path / "datasets" / "test-corpus" / "raw").exists()
        assert (tmp_path / "datasets" / "test-corpus" / "processed").exists()
        assert (tmp_path / "datasets" / "test-corpus" / "questions").exists()
        assert (tmp_path / "datasets" / "test-corpus" / "questions" / "smoke").exists()

    def test_idempotent(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        runner.invoke(app, ["init-corpus", "test-corpus"])
        result = runner.invoke(app, ["init-corpus", "test-corpus"])
        assert result.exit_code == 0
        assert "already exists" in result.output


class TestHealth:
    def test_health_runs(self):
        result = runner.invoke(app, ["health"])
        assert result.exit_code == 0
        assert "Agent Memory Testbench" in result.output

    def test_health_json_format(self):
        result = runner.invoke(app, ["health", "--format", "json"])
        assert result.exit_code == 0
        import json

        body = json.loads(result.output)
        assert "api_keys" in body
        assert "strategies_registered" in body


class TestBenchmarkDryRun:
    def test_dry_run_no_keys_required(self, monkeypatch):
        # Provide a fake key so the preflight passes
        from memory_arena.settings import settings

        old = settings.anthropic_api_key
        settings.anthropic_api_key = "fake-key-for-dry-run"
        try:
            result = runner.invoke(app, ["benchmark", "--dry-run"])
            assert result.exit_code == 0
            assert "Dry run" in result.output
        finally:
            settings.anthropic_api_key = old


class TestIngestSessionsErrors:
    def test_missing_raw_file(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(app, ["ingest-sessions", "--corpus", "longmemeval-s"])
        assert result.exit_code == 1
        assert "Raw file not found" in result.output


class TestReportErrors:
    def test_no_results(self, tmp_path, monkeypatch):
        # RESULTS_PATH override so the bundled-fallback resolver doesn't pick
        # up memory_arena/data/results_snapshot/ that ships in the wheel.
        # MEM_ARENA_RESULTS_PATH still works as a legacy alias.
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("MEM_ARENA_RESULTS_PATH", str(tmp_path / "nope"))
        result = runner.invoke(app, ["report", "--corpus", "longmemeval-s"])
        assert result.exit_code == 1

    def test_report_uses_public_display_name(self, tmp_path, monkeypatch):
        result_dir = tmp_path / "results"
        result_dir.mkdir()
        (result_dir / "test-corpus_bm25_summary.json").write_text(
            json.dumps(
                {
                    "strategy": "bm25",
                    "accuracy": 0.25,
                    "abstention_f1": None,
                    "total_cost_usd": 0.01,
                }
            )
        )
        monkeypatch.setenv("MEM_ARENA_RESULTS_PATH", str(result_dir))

        result = runner.invoke(app, ["report", "--corpus", "test-corpus"])

        assert result.exit_code == 0
        assert "Agent Memory Testbench Report" in result.output


class TestCorpusSlugValidation:
    """Path-traversal protection — corpus name flows into Path("datasets") / X."""

    def test_path_traversal_corpus_rejected_ingest(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(app, ["ingest-sessions", "--corpus", "../../etc/passwd"])
        assert result.exit_code != 0
        assert "invalid corpus name" in result.output.lower()

    def test_path_traversal_corpus_rejected_init(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(app, ["init-corpus", "../escape"])
        assert result.exit_code != 0
        assert "invalid corpus name" in result.output.lower()

    def test_uppercase_corpus_rejected(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(app, ["report", "--corpus", "LongMemEval"])
        assert result.exit_code != 0
        assert "invalid corpus name" in result.output.lower()

    def test_slash_in_corpus_rejected(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(app, ["benchmark", "--corpus", "foo/bar", "--dry-run"])
        assert result.exit_code != 0
        assert "invalid corpus name" in result.output.lower()

    def test_valid_corpus_accepted(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        # init-corpus with a valid slug should succeed (creates dirs).
        result = runner.invoke(app, ["init-corpus", "longmemeval-s"])
        assert result.exit_code == 0
