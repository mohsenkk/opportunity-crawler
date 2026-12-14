import asyncio
from enum import Enum
from pathlib import Path
from typing import Annotated, cast
from uuid import uuid4

import typer
import yaml
from pydantic import ValidationError

from crawler.adapters.registry import REGISTRY
from crawler.config import load_preferences
from crawler.models.opportunity import Kind
from crawler.observability import configure_logging, run_log_context
from crawler.pipeline import run
from crawler.profile.builder import build_profile
from crawler.profile.parser import find_resume

app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False,
                  help="Discover and score official academic and work opportunities locally.")


class OpportunityType(str, Enum):
    academic = "academic"
    work = "work"


def abort(error: Exception) -> None:
    if isinstance(error, ValidationError):
        errors = error.errors(include_url=False, include_context=False, include_input=False)
        for item in errors:
            typer.echo(f"Invalid {'.'.join(map(str, item['loc']))}: {item['type']}", err=True)
    elif isinstance(error, yaml.YAMLError):
        typer.echo("Invalid YAML; check syntax in config files.", err=True)
    elif isinstance(error, (FileNotFoundError, PermissionError)):
        typer.echo(f"{type(error).__name__}: {error.filename}", err=True)
    else:
        typer.echo(str(error), err=True)
    raise typer.Exit(2)


@app.command("profile")
def profile_command(
    root: Annotated[Path, typer.Option(help="Project directory containing config and data")] = Path("."),
    resume: Annotated[Path | None, typer.Option(help="Resume path relative to --root, or absolute")] = None,
) -> None:
    """Parse the resume locally and cache only a redacted profile."""
    try:
        build_profile(find_resume(root, resume), load_preferences(root), root / "data/cache/profile.json")
    except (ValueError, OSError, yaml.YAMLError) as error:
        abort(error)
    typer.echo("Wrote data/cache/profile.json")


@app.command("portals")
def portals_command() -> None:
    """List supported portal IDs for --portal."""
    for name, adapter in REGISTRY.items():
        typer.echo(f"{name:24s}  {adapter.kind:8s}  {adapter.country}")


@app.command("run")
def run_command(
    root: Annotated[Path, typer.Option(help="Project directory containing config and data")] = Path("."),
    resume: Annotated[Path | None, typer.Option(help="Resume path relative to --root, or absolute")] = None,
    portal: Annotated[list[str] | None, typer.Option("--portal", help="Portal ID; repeat to select multiple")] = None,
    kind: Annotated[OpportunityType | None, typer.Option(help="Limit to one opportunity type")] = None,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Use native facts and local scoring only")] = False,
) -> None:
    """Crawl selected portals and export one unified CSV plus a coverage report."""
    try:
        configure_logging(root)
        category = cast(Kind, kind.value) if kind is not None else None
        with run_log_context(uuid4()):
            report, count = asyncio.run(run(root, find_resume(root, resume), set(portal or []), category, no_llm))
    except (ValueError, OSError, yaml.YAMLError) as error:
        abort(error)
    typer.echo(f"Wrote {count} rows to data/output/opportunities.csv ({report['status']}).")
    typer.echo("Coverage: data/output/run_report.json")
    if report["status"] != "ok":
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
