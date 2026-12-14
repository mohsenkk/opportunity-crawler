import logging
from uuid import uuid4

from crawler.observability import configure_logging, run_log_context


def test_terminal_levels_and_run_context(tmp_path, monkeypatch, capsys, request):
    logger = logging.getLogger("crawler")
    # Keep the test's console handler and level out of the shared test process.
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "propagate", True)
    previous_level = logger.level
    request.addfinalizer(lambda: logger.setLevel(previous_level))
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    dotenv = tmp_path / ".env"
    dotenv.write_text("LOG_LEVEL=INFO\nLLM_API_KEY=private-test-key\n", encoding="utf-8")
    configure_logging(tmp_path)
    run_id = uuid4()
    with run_log_context(run_id):
        logger.debug("per-listing detail")
        logger.info("run summary")
    logger.info("outside run")
    info = capsys.readouterr().err
    assert f"[run={run_id}] crawler: run summary" in info
    assert "[run=-] crawler: outside run" in info
    assert "per-listing detail" not in info and "private-test-key" not in info

    dotenv.write_text("LOG_LEVEL=DEBUG\n", encoding="utf-8")
    configure_logging(tmp_path)
    with run_log_context(run_id):
        logger.debug("per-listing detail")
    debug = capsys.readouterr().err
    assert debug.count(f"DEBUG [run={run_id}] crawler: per-listing detail") == 1
